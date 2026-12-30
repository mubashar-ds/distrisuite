"""Signed demonstration requests using only disposable PostgreSQL."""

import asyncio
from contextlib import AsyncExitStack
from decimal import Decimal
from secrets import token_hex
from urllib.parse import quote

import httpx

from demo.server import ORIGIN, create_demo
from demo.setup import prepare
from integration.test_postgres import DisposablePostgres
from integration.test_purchasing_api import purchase
from integration.test_receiving_api import goods
from integration.test_sales_api import inspection, sale


class DemoClient(DisposablePostgres):
    populated = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.business = prepare(cls.cluster, populated=cls.populated)

    def login(self, viewer=False):
        code = token_hex(16)
        app = create_demo(self.business, code, viewer, populated=self.populated)
        self.run_async = self.enterContext(asyncio.Runner()).run
        stack = AsyncExitStack()
        self.addCleanup(lambda: self.run_async(stack.aclose()))
        self.run_async(stack.enter_async_context(app.router.lifespan_context(app)))
        client = self.run_async(
            stack.enter_async_context(
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url=ORIGIN,
                    trust_env=False,
                )
            )
        )
        response = self.run_async(
            client.post("/session", json={"code": code}, headers={"Origin": ORIGIN})
        )
        self.assertEqual(response.status_code, 200)
        client.headers["Authorization"] = "Bearer " + response.json()["token"]
        self.path = f"/api/v1/businesses/{self.business.business_id}"
        return client


class OperationalDemo(DemoClient):
    def test_overview_and_full_journey(self):
        client = self.login()

        def get(path):
            response = self.run_async(client.get(self.path + path))
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        def post(path, body):
            headers = {"Idempotency-Key": token_hex(16)}
            a = self.run_async(
                client.post(self.path + path, json=body, headers=headers)
            )
            self.assertEqual(a.status_code, 201, a.text)
            b = self.run_async(
                client.post(self.path + path, json=body, headers=headers)
            )
            self.assertEqual(b.status_code, 200, b.text)
            self.assertEqual(a.json(), b.json())
            return a.json()

        invoices = "/purchase-invoices"
        ref = invoices + "/INV-PK-001"
        empty = get("/overview")
        self.assertEqual(empty["exposure"], {})
        self.assertEqual(
            empty["held_by_source"], {"supplier": "0", "customer": "0", "other": "0"}
        )
        self.assertEqual(post(invoices, purchase())["total"], "600000.0000")
        self.assertEqual(get("/inventory/balances")["items"], [])
        self.assertEqual(get("/inventory/movements")["items"], [])
        post(ref + "/receipts", goods())
        first = get("/overview")
        self.assertEqual(first["on_site"], "720")
        self.assertEqual(
            first["held_by_source"], {"supplier": "12", "customer": "0", "other": "0"}
        )
        self.assertEqual(first["exposure"], {"PKR": "6000.0000"})
        self.assertEqual(
            (first["sellable"], first["outstanding"], first["missing"]),
            ("708", "480", "0"),
        )
        post(ref + "/receipts", goods("GR-2", 38, "4"))
        second = get("/overview")
        self.assertEqual(
            [
                second[k]
                for k in ("on_site", "sellable", "held", "outstanding", "missing")
            ],
            ["1176", "1160", "16", "24", "0"],
        )
        self.assertEqual(second["exposure"], {"PKR": "8000.0000"})
        before = get("/inventory/movements")
        post(ref + "/closure", {})
        self.assertEqual(get("/inventory/movements"), before)
        closed = get("/overview")
        self.assertEqual(
            (closed["sellable"], closed["held"], closed["missing"]),
            ("1160", "16", "24"),
        )
        dispatch = sale(packs=20, price="600")
        dispatch["currency"] = "PKR"
        dispatch["lines"][0].update(sku="00001", pack="carton", factor=12)
        self.assertEqual(post("/sales", dispatch)["total"], "144000.0000")
        self.assertEqual(get("/overview")["sellable"], "920")
        self.assertEqual(
            post("/sales/SO-1/returns", inspection(units=10, damaged=2))[
                "good_returned_units"
            ],
            "8",
        )
        final = get("/overview")
        self.assertEqual(
            final,
            {
                "sellable": "928",
                "held": "18",
                "held_by_source": {"supplier": "16", "customer": "2", "other": "0"},
                "on_site": "946",
                "outstanding": "0",
                "missing": "24",
                "damaged": "16",
                "exposure": {"PKR": "20000.0000"},
                "damage_value": {"PKR": "8000.0000"},
                "shortage_value": {"PKR": "12000.0000"},
            },
        )
        self.assertEqual(closed["exposure"], final["exposure"])
        self.assertEqual(
            get("/sales/SO-1/returnable-lines")["lines"][0][
                "remaining_returnable_units"
            ],
            "230",
        )
        ledger = get("/inventory/movements")["items"]
        self.assertEqual(
            [(m["source_ref"], m["sellable_delta"], m["held_delta"]) for m in ledger],
            [
                ("GR-1", "708", "12"),
                ("GR-2", "452", "4"),
                ("SO-1", "-240", "0"),
                ("RT-1", "8", "2"),
            ],
        )
        # Cross the maximum 200-row report page without charging PKR twice.
        other = purchase()
        other["lines"][0]["packs"] = 1
        other["lines"] *= 200
        post(invoices, other | {"currency": "USD", "invoice_ref": "USD-2"})
        post(invoices + "/USD-2/closure", {})
        self.assertIsNotNone(get("/supplier-discrepancies?limit=200")["next_cursor"])
        self.assertEqual(
            get("/overview")["shortage_value"],
            {"PKR": "12000.0000", "USD": "1200000.0000"},
        )
        self.assertEqual(
            get("/overview")["damage_value"], {"PKR": "8000.0000", "USD": "0.0000"}
        )
        self.assertEqual(
            get("/overview")["exposure"], {"PKR": "20000.0000", "USD": "1200000.0000"}
        )

    def test_viewer_scope(self):
        client = self.login(True)
        for path in ("/purchase-invoices", "/supplier-discrepancies", "/sales"):
            self.assertEqual(
                self.run_async(client.get(self.path + path)).status_code, 403
            )
        self.assertEqual(
            self.run_async(
                client.get(self.path + "/inventory/balances?warehouse=B")
            ).status_code,
            404,
        )
        self.assertEqual(
            set(self.run_async(client.get(self.path + "/overview")).json()),
            {"sellable", "held", "on_site", "held_by_source"},
        )


class PopulatedDemo(DemoClient):
    populated = True

    def get(self, path, status=200):
        response = self.run_async(self.client.get(self.path + path))
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_two_warehouses_and_paginated_ledger(self):
        self.client = self.login()
        for path, count in [
            ("/skus", 12),
            ("/suppliers", 3),
            ("/purchase-invoices", 6),
            ("/sales", 16),
        ]:
            self.assertEqual(len(self.get(path)["items"]), count)
        overview = self.get("/overview")
        self.assertEqual(
            [
                overview[k]
                for k in (
                    "sellable",
                    "held",
                    "on_site",
                    "damaged",
                    "missing",
                    "outstanding",
                )
            ],
            ["9124", "15", "9139", "12", "48", "240"],
        )
        self.assertEqual(
            overview["held_by_source"],
            {"supplier": "12", "customer": "3", "other": "0"},
        )
        self.assertEqual(overview["damage_value"], {"PKR": "762.0000"})
        self.assertEqual(overview["shortage_value"], {"PKR": "3366.0000"})
        self.assertEqual(overview["exposure"], {"PKR": "4128.0000"})
        report = self.get("/supplier-discrepancies")["items"]
        self.assertEqual(len(report), 24)
        self.assertEqual(sum(Decimal(x["potential_exposure"]) for x in report), 4128)
        for ref, closed, missing, pending, amount in [
            ("A-S1", True, "24", "0", "1457.2500"),
            ("A-S2", False, "0", "240", "0.0000"),
            ("B-S1", True, "0", "0", "150.7500"),
            ("B-S2", True, "24", "0", "2520.0000"),
            ("A-S3", True, "0", "0", "0.0000"),
            ("B-S3", True, "0", "0", "0.0000"),
        ]:
            doc = self.get(f"/purchase-invoices/PO-{ref}/reconciliation")
            self.assertEqual(
                (
                    doc["closed"],
                    doc["confirmed_shortage"],
                    doc["outstanding"],
                    doc["potential_exposure"],
                ),
                (closed, missing, pending, amount),
            )
        ledger = "/inventory/movements?limit=200"
        first = self.get(ledger)
        second = self.get(ledger + "&after=" + quote(first["next_cursor"]))
        self.assertIsNone(second["next_cursor"])
        rows = first["items"] + second["items"]
        self.assertEqual(len(rows), 219)
        recent = self.get("/recent-movements")
        self.assertEqual(recent, rows[-5:][::-1])
        self.assertEqual(
            len({(r["kind"], r["source_ref"], r["line_no"]) for r in rows}), 219
        )
        self.assertEqual(
            sum(int(r["sellable_delta"]) for r in rows if r["kind"] == "sale"), -4032
        )
        balances = self.get("/inventory/balances")["items"]
        self.assertEqual(len(balances), 24)
        for b in balances:
            moves = [
                r
                for r in rows
                if (r["sku"], r["warehouse"]) == (b["sku"], b["warehouse"])
            ]
            for field in ("sellable", "held"):
                self.assertEqual(
                    sum(int(r[field + "_delta"]) for r in moves), int(b[field])
                )
        water = self.get("/overview?warehouse=A&sku=00001")
        self.assertEqual((water["on_site"], water["held"]), ("322", "7"))
        juice = self.get("/overview?warehouse=B&sku=J03")
        self.assertEqual(
            juice["held_by_source"], {"supplier": "0", "customer": "1", "other": "0"}
        )
        for warehouse, line, remaining in [("A", 0, "2"), ("B", 2, "6")]:
            sale = self.get(f"/sales/SO-{warehouse}-01/returnable-lines")
            self.assertEqual(
                sale["lines"][line]["remaining_returnable_units"], remaining
            )

    def test_populated_observer_projection_and_denials(self):
        self.client = self.login(True)
        recent = self.get("/recent-movements")
        self.assertEqual(len(recent), 5)
        self.assertTrue(all(r["warehouse"] == "A" and "actor" not in r for r in recent))
        self.assertEqual(
            self.get("/overview"),
            {
                "sellable": "4446",
                "held": "7",
                "on_site": "4453",
                "held_by_source": {"supplier": "5", "customer": "2", "other": "0"},
            },
        )
        for path in ("/overview?warehouse=B", "/inventory/movements?warehouse=B"):
            self.get(path, 404)
        for path in (
            "/receipts/GR-A-S1",
            "/sales",
            "/supplier-discrepancies",
            "/purchase-invoices",
        ):
            self.get(path, 403)
        for path, count in [
            ("/inventory/balances", 12),
            ("/inventory/movements?limit=200", 110),
        ]:
            rows = self.get(path)["items"]
            self.assertEqual(len(rows), count)
            self.assertEqual({r["warehouse"] for r in rows}, {"A"})
            self.assertTrue(
                all("unit_price" not in r and "currency" not in r for r in rows)
            )
