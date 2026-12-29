"""Receiving through authenticated HTTP on disposable PostgreSQL."""

import asyncio
import os
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest.mock import patch
from urllib.parse import urlencode

from distri.main import app
from distri.scenarios import INV_104, INV_PK_001
from distri.services import receiving
from integration.test_purchasing_api import BusinessAPI, purchase

REF = "/purchase-invoices/INV-PK-001"


def goods(ref="GR-1", packs=60, damaged="12", warehouse="A"):
    return {
        "receipt_ref": ref,
        "warehouse": warehouse,
        "lines": [
            {
                "invoice_line_no": 1,
                "sku": "00001",
                "pack": "carton",
                "factor": 12,
                "packs": packs,
                "damaged": damaged,
            }
        ],
    }


class ReceivingAPI(BusinessAPI):
    extra_packs = (
        {"sku": "00001", "pack": "each", "factor": 1},
        {"sku": "00001", "pack": "max", "factor": 2147483647},
    )

    def setUp(self):
        super().setUp()
        self.grant = self.accounts.policy["subjects"]["buyer"]["businesses"][
            str(self.a)
        ]
        self.grant["operations"].extend(
            [
                "receipts:post",
                "receipts:read",
                "deliveries:close",
                "inventory:read",
                "movements:read",
                "reconciliation:read",
            ]
        )

        self.enterContext(patch.dict(os.environ, self.accounts.environment))

    def read(self, path):
        r = self.get(self.prefix + path)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def submit(self, payload, key="r1", path=REF + "/receipts", status=201):
        r = self.post(payload, key, path=self.prefix + path)
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def test_partial_to_closed_pkr(self):
        self.assertEqual(self.post(purchase()).json()["total"], "600000.0000")
        self.assertEqual(self.read("/inventory/balances?sku=00001")["items"], [])
        first = self.submit(goods())
        self.assertEqual(first["lines"][0]["units"], "720")
        self.assertEqual(
            self.read(REF + "/reconciliation")["potential_exposure"], "6000.0000"
        )

        self.check_stock(708, 12)
        self.check_invoice(720, 12, 480, 0, "6000.0000")
        self.assertEqual(self.submit(goods(), status=200), first)
        second = self.submit(goods("GR-2", 38, "4"), "r2")
        self.assertEqual(second["lines"][0]["units"], "456")
        self.check_invoice(1176, 16, 24, 0, "8000.0000")
        self.check_stock(1160, 16)
        history = self.read("/inventory/movements?sku=00001")["items"]
        self.assertEqual(
            [(r["source_ref"], r["sellable_delta"], r["held_delta"]) for r in history],
            [("GR-1", "708", "12"), ("GR-2", "452", "4")],
        )
        closure = self.submit({}, "r1", REF + "/closure")
        self.assertEqual(self.submit({}, "r1", REF + "/closure", 200), closure)
        self.assertEqual(
            self.submit({}, "different", REF + "/closure", 409)["error"]["code"],
            "DELIVERY_CLOSED",
        )
        self.check_invoice(1176, 16, 0, 24, "20000.0000", True)
        self.assertEqual(self.read("/receipts/GR-1"), first)
        self.assertEqual(self.submit(goods(), status=200), first)
        self.assertEqual(
            self.submit(goods("late", 1, "0"), "late", status=409)["error"]["code"],
            "DELIVERY_CLOSED",
        )
        self.assertEqual(self.read("/inventory/movements?sku=00001")["items"], history)
        self.check_stock(1160, 16)
        self.assertEqual(self.read(REF)["lines"][0]["unit_price"], "500.0000")
        (row,) = self.read(
            "/supplier-discrepancies?positive=true&closed=true&supplier=S1&currency=PKR"
        )["items"]
        self.assertEqual(
            (row["damage_value"], row["shortage_value"], row["potential_exposure"]),
            ("8000.0000", "12000.0000", "20000.0000"),
        )

    def check_stock(self, sellable, held, sku="00001"):
        (row,) = self.read("/inventory/balances?sku=" + sku)["items"]
        self.assertEqual(
            (row["sku"], row["sellable"], row["held"], row["on_site"]),
            (sku, str(sellable), str(held), str(sellable + held)),
        )

    def check_invoice(
        self, received, damaged, outstanding, shortage, amount, closed=False
    ):
        result = self.read(REF + "/reconciliation")
        for row in [result, *result["lines"]]:
            self.assertEqual(
                [
                    row[k]
                    for k in (
                        "received",
                        "damaged",
                        "outstanding",
                        "confirmed_shortage",
                        "potential_exposure",
                        "closed",
                    )
                ],
                [
                    str(received),
                    str(damaged),
                    str(outstanding),
                    str(shortage),
                    amount,
                    closed,
                ],
            )

    def test_opening_and_separate_currency_windows(self):
        self.assertEqual(self.post(purchase(INV_104)).status_code, 201)
        path = "/purchase-invoices/INV-104"
        self.check_stock(40, 0, "S12")
        for event in INV_104.events[:2]:
            data = goods(event.ref, event.units, str(event.damaged))
            data["lines"][0].update(sku="S12", pack="each", factor=1)
            self.submit(data, event.ref, path + "/receipts")
        self.submit({}, "finish", path + "/closure")
        rec = self.read(path + "/reconciliation")
        self.assertEqual(
            (
                rec["received"],
                rec["confirmed_shortage"],
                rec["damaged"],
                rec["potential_exposure"],
            ),
            ("116", "4", "4", "20.0000"),
        )
        self.check_stock(152, 4, "S12")
        self.assertEqual(self.post(purchase(), "PK").status_code, 201)
        self.submit(goods("PK"))
        self.assertEqual(
            self.post(purchase() | {"invoice_ref": "Z"}, "Z").status_code, 201
        )
        self.submit(goods("Z", 1, "1"), "Z", "/purchase-invoices/Z/receipts")
        rows = self.pages("/supplier-discrepancies", positive="true")
        self.assertEqual(
            [(x["currency"], x["supplier_currency_exposure"]) for x in rows],
            [("USD", "20.0000"), ("PKR", "6500.0000"), ("PKR", "6500.0000")],
        )
        self.assertEqual(
            self.read("/supplier-discrepancies?invoice_ref=Z")["items"][0][
                "supplier_currency_exposure"
            ],
            "500.0000",
        )

    def pages(self, path, **filters):
        items = []
        for _ in range(10):
            result = self.read(path + "?" + urlencode(filters | {"limit": 1}))
            items.extend(result["items"])
            if not result["next_cursor"]:
                return items
            filters["after"] = result["next_cursor"]
        self.fail("Cursor did not advance")

    def test_lots_versions_and_multiple_products(self):
        data = purchase()
        data["lines"] += [
            data["lines"][0] | {"factor": 24, "packs": 1, "unit_price": "2.2500"},
            purchase(INV_104)["lines"][0] | {"unit_price": "0"},
        ]
        self.assertEqual(self.post(data).status_code, 201)
        doc = goods()
        line = doc["lines"][0]
        doc["lines"] = [
            line
            | {
                "pack": "each",
                "factor": 1,
                "packs": 600,
                "batch": "L1",
                "expires_on": "2028-01-01",
            },
            line | {"packs": 50, "batch": "L2", "damaged": "0"},
            line | {"invoice_line_no": 2, "packs": 2, "damaged": "1"},
            line
            | {
                "invoice_line_no": 3,
                "sku": "S12",
                "pack": "each",
                "factor": 1,
                "packs": 120,
                "damaged": "3",
            },
        ]
        self.submit(doc)
        rec = self.read(REF + "/reconciliation")
        self.assertEqual(
            [r["potential_exposure"] for r in rec["lines"]],
            ["6000.0000", "2.2500", "0.0000"],
        )
        self.assertEqual(
            (rec["closed"], rec["outstanding"], rec["potential_exposure"]),
            (False, "0", "6002.2500"),
        )
        self.assertEqual(
            len(self.read("/supplier-discrepancies?sku=00001")["items"]), 2
        )
        self.assertEqual(
            self.read("/supplier-discrepancies?sku=S12&positive=false")["items"][0][
                "supplier_currency_exposure"
            ],
            "0.0000",
        )
        history = self.pages("/inventory/movements", kind="receipt")
        self.assertEqual([m["line_no"] for m in history], [1, 2, 3, 4])
        self.assertEqual(
            (history[0]["batch"], history[0]["expires_on"]), ("L1", "2028-01-01")
        )
        self.assertNotIn("request_key", history[0])
        self.assertEqual(
            self.pages(
                "/inventory/movements", end=history[0]["posted_at"], kind="receipt"
            ),
            [],
        )
        self.assertEqual(
            self.pages(
                "/inventory/movements", start=history[0]["posted_at"], kind="receipt"
            ),
            history,
        )
        self.assertEqual(
            [r["sku"] for r in self.pages("/inventory/balances")], ["00001", "S12"]
        )

    def test_movement_timestamp_boundaries(self):
        self.assertEqual(self.post(purchase()).status_code, 201)
        receipt = self.submit(goods())
        path = "/inventory/movements"
        history = self.pages(path, kind="receipt")
        self.assertEqual(len(history), 1)
        instant = datetime.fromisoformat(receipt["posted_at"])
        before = (instant - timedelta(microseconds=1)).isoformat()
        after = (instant + timedelta(microseconds=1)).isoformat()
        for stamp in (
            receipt["posted_at"],
            instant.astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat(),
            instant.astimezone(timezone(timedelta(hours=-4))).isoformat(),
        ):
            with self.subTest(stamp=stamp):
                self.assertEqual(
                    self.pages(path, kind="receipt", start=stamp, end=after), history
                )
                self.assertEqual(
                    self.pages(path, kind="receipt", start=before, end=stamp), []
                )
                for end in (before, receipt["posted_at"]):
                    query = urlencode({"start": stamp, "end": end})
                    response = self.get(self.prefix + path + "?" + query)
                    self.assertEqual(response.status_code, 422)
                    self.assertEqual(
                        response.json()["error"]["code"], "INVALID_INTERVAL"
                    )
        self.check_receipts(1)

    def test_closure_without_delivery_and_target_binding(self):
        self.assertEqual(self.post(purchase()).status_code, 201)
        self.submit({}, "close", REF + "/closure")
        self.check_invoice(0, 0, 0, 1200, "600000.0000", True)
        self.assertEqual(self.count("inventory_movement"), 1)
        self.assertEqual(
            self.post(purchase() | {"invoice_ref": "Z"}, "z").status_code, 201
        )
        self.assertEqual(
            self.submit({}, "close", "/purchase-invoices/Z/closure", 409)["error"][
                "code"
            ],
            "IDEMPOTENCY_CONFLICT",
        )
        self.submit(goods(), "r", "/purchase-invoices/Z/receipts")
        self.assertEqual(
            self.submit(goods(), "r", status=409)["error"]["code"],
            "IDEMPOTENCY_CONFLICT",
        )

    def test_failed_document_and_corrected_retry(self):
        self.assertEqual(self.post(purchase()).status_code, 201)
        for changes, code in [
            ({"factor": 13}, "INVALID_PACKAGING"),
            ({"sku": "S12"}, "INVALID_INVOICE_LINE"),
            ({"invoice_line_no": 2}, "INVALID_INVOICE_LINE"),
            ({"damaged": "721"}, "EXCESS_DAMAGE"),
        ]:
            data = goods()
            data["lines"].append(data["lines"][0] | changes)
            self.assertEqual(self.submit(data, status=422)["error"]["code"], code)
        data = goods()
        data["lines"] *= 2
        self.assertEqual(
            self.submit(data, status=409)["error"]["code"], "EXCESS_RECEIPT"
        )
        self.assertEqual(
            [self.count(t) for t in ("receipt", "receipt_line", "inventory_movement")],
            [0, 0, 1],
        )
        self.submit(goods())
        self.assertEqual(
            self.submit(goods(), "new", status=409)["error"]["code"],
            "DUPLICATE_REFERENCE",
        )
        self.assertEqual(
            self.submit(goods("dup", 41), "new", status=409)["error"]["code"],
            "EXCESS_RECEIPT",
        )
        self.check_stock(708, 12)

    def test_maximum_receiving_and_aggregate(self):
        n = 2147483647
        doc = purchase()
        doc["lines"] = [
            doc["lines"][0]
            | {
                "pack": "max",
                "factor": n,
                "packs": n,
                "unit_price": "999999999999.9999",
            }
        ] * 200
        total = self.post(doc).json()["total"]
        batch = goods()
        batch["lines"] = [
            {
                "invoice_line_no": i,
                "pack": "max",
                "sku": "00001",
                "factor": n,
                "packs": n,
                "damaged": str(n * n),
            }
            for i in range(1, 201)
        ]
        self.assertEqual(self.submit(batch)["lines"][0]["held"], "4611686014132420609")
        self.check_stock(0, 200 * n * n)
        large = self.read(REF + "/reconciliation")
        self.assertEqual(large["potential_exposure"], total)
        self.assertEqual(total, "922337202826484029566279717351587.8200")
        self.assertEqual(
            self.read("/supplier-discrepancies?limit=1")["items"][0][
                "supplier_currency_exposure"
            ],
            total,
        )

    def test_warehouse_access_revocation_and_tenant_isolation(self):
        for headers, business in ((self.buyer, self.a), (self.other, self.b)):
            self.assertEqual(
                self.post(
                    purchase(),
                    headers=headers,
                    path=f"/api/v1/businesses/{business}/purchase-invoices",
                ).status_code,
                201,
            )
        self.submit(goods())
        self.assertEqual(
            self.get(self.prefix + "/receipts/GR-1", self.other).status_code, 404
        )
        self.assertEqual(
            self.post(
                goods(),
                headers=self.accounts.headers("peer"),
                key="r1",
                path=self.prefix + REF + "/receipts",
            ).status_code,
            403,
        )
        self.assertEqual(
            self.submit(goods("OTHER", 40, "0", "B"), "r1", status=404)["error"][
                "code"
            ],
            "NOT_FOUND",
        )
        self.assertEqual(
            self.get(self.prefix + REF + "/reconciliation", {}).status_code, 401
        )
        self.assertEqual(
            self.submit(goods("B", 40, "0", "B"), "b", status=404)["error"]["code"],
            "NOT_FOUND",
        )
        self.grant["warehouses"] = ["B"]
        self.grant["operations"] = [
            "receipts:post",
            "receipts:read",
            "inventory:read",
            "movements:read",
        ]
        with patch.dict(os.environ, self.accounts.environment):
            self.submit(goods(), status=404)
            self.assertEqual(self.get(self.prefix + "/receipts/GR-1").status_code, 404)
            for suffix in ("balances", "movements"):
                path = "/inventory/" + suffix
                self.assertEqual(self.read(path)["items"], [])
                self.assertEqual(
                    self.get(self.prefix + path + "?warehouse=A").status_code, 404
                )
            for path in (REF, REF + "/reconciliation", "/supplier-discrepancies"):
                self.assertEqual(self.get(self.prefix + path).status_code, 403)
            self.submit({}, "close", REF + "/closure", 403)
            lookup = self.read(REF + "/receiving-lines")
            self.assertEqual(lookup["lines"][0]["units"], "1200")
            self.assertNotIn("price", str(lookup))
            self.submit(goods("B", 40, "0", "B"), "r1", status=409)
            self.submit(goods("B", 40, "0", "B"), "b")
            self.check_stock(480, 0)
            self.assertEqual(len(self.pages("/inventory/movements")), 1)
        self.check_stock(708, 12)
        self.check_invoice(1200, 12, 0, 0, "6000.0000")
        self.submit({}, "close", REF + "/closure")
        self.check_invoice(1200, 12, 0, 0, "6000.0000", True)
        self.assertEqual(self.get(self.prefix + "/receipts/B").status_code, 404)
        self.assertEqual(
            self.post(
                goods(),
                headers=self.accounts.headers("peer"),
                key="r1",
                path=self.prefix + REF + "/receipts",
            ).status_code,
            403,
        )
        other = f"/api/v1/businesses/{self.b}"
        self.assertEqual(
            self.post(
                goods(packs=100, damaged="0"),
                headers=self.other,
                key="r1",
                path=other + REF + "/receipts",
            ).status_code,
            201,
        )
        self.assertEqual(
            self.get(other + REF + "/reconciliation", self.other).json()[
                "potential_exposure"
            ],
            "0.0000",
        )
        self.check_stock(708, 12)

    def assert_operations_blocked(self):
        error = self.submit(goods(), status=503)["error"]
        self.assertEqual(error["code"], "DATABASE_UNAVAILABLE")
        response = self.get(self.prefix + "/inventory/movements")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(),
            {
                "error": {
                    "code": "DATABASE_UNAVAILABLE",
                    "request_id": response.headers["x-request-id"],
                }
            },
        )

    def test_replication_role_drift_and_recovery(self):
        self.assertEqual(self.post(purchase()).status_code, 201)
        history = self.read("/inventory/movements")
        with self.cluster.admin() as db:
            for role in ("replica", "local"):
                with self.subTest(role=role):
                    db.execute(
                        f"ALTER ROLE distrisuite_app SET session_replication_role = {role}"
                    )
                    try:
                        # Role defaults apply only to fresh application connections.
                        app.state.database.engine.dispose()
                        self.assert_operations_blocked()
                    finally:
                        db.execute(
                            "ALTER ROLE distrisuite_app RESET session_replication_role"
                        )
                        app.state.database.engine.dispose()
                    self.assertEqual(self.count("receipt"), 0)
                    self.assertEqual(self.read("/inventory/movements"), history)
        self.submit(goods())
        self.check_stock(708, 12)

    def test_immutable_fact_privileges_and_recovery(self):
        self.assertEqual(self.post(purchase()).status_code, 201)
        invoice = self.read(REF)
        reconciliation = self.read(REF + "/reconciliation")
        with self.cluster.admin() as db:
            for table, privilege, grantee in [
                ("purchase_invoice", "UPDATE(currency)", "distrisuite_app"),
                ("invoice_line", "UPDATE(unit_price)", "PUBLIC"),
                ("invoice_line", "DELETE", "distrisuite_app"),
                ("purchase_invoice", "TRUNCATE", "distrisuite_app"),
                ("invoice_line", "TRIGGER", "distrisuite_app"),
                ("invoice_line", "REFERENCES(sku)", "distrisuite_app"),
                ("sale", "UPDATE", "distrisuite_app"),
                ("sale_line", "DELETE", "distrisuite_app"),
                ("customer_return", "UPDATE(damaged)", "distrisuite_app"),
                ("purchase_invoice", "INSERT(posted_at)", "distrisuite_app"),
                ("receipt", "INSERT", "PUBLIC"),
                ("delivery_closure", "INSERT(posted_at)", "PUBLIC"),
                ("sale", "INSERT(posted_at)", "distrisuite_app"),
                ("customer_return", "INSERT(posted_at)", "distrisuite_app"),
                ("opening_stock", "INSERT(posted_at)", "distrisuite_app"),
            ]:
                with self.subTest(table=table, privilege=privilege, grantee=grantee):
                    db.execute(f"GRANT {privilege} ON distri.{table} TO {grantee}")
                    try:
                        self.assert_operations_blocked()
                    finally:
                        db.execute(
                            f"REVOKE {privilege} ON distri.{table} FROM {grantee}"
                        )
                    self.check_receipts(0)
                    self.assertEqual(self.read(REF), invoice)
                    self.assertEqual(self.read(REF + "/reconciliation"), reconciliation)
        self.submit(goods())
        self.check_receipts(1)

    def test_runtime_drift_and_recovery(self):
        self.assertEqual(self.post(purchase()).status_code, 201)
        with self.cluster.admin() as db:
            for revoke, restore in [
                (
                    "REVOKE SELECT ON distri.stock_balance FROM distrisuite_app",
                    "GRANT SELECT ON distri.stock_balance TO distrisuite_app",
                ),
                (
                    "REVOKE INSERT(actor) ON distri.receipt FROM distrisuite_app",
                    "GRANT INSERT(actor) ON distri.receipt TO distrisuite_app",
                ),
                (
                    "GRANT UPDATE(damaged) ON distri.receipt_line TO distrisuite_app",
                    "REVOKE UPDATE(damaged) ON distri.receipt_line FROM distrisuite_app",
                ),
                (
                    "ALTER TABLE distri.receipt_line DISABLE TRIGGER guard_receipt_line",
                    "ALTER TABLE distri.receipt_line ENABLE TRIGGER guard_receipt_line",
                ),
            ]:
                db.execute(revoke)
                try:
                    self.assert_operations_blocked()
                    self.assertEqual(self.get("/health/live").status_code, 200)
                    self.assertEqual(self.get("/health/ready").status_code, 200)
                finally:
                    db.execute(restore)
                self.assertEqual(self.count("receipt"), 0)
                self.assertEqual(
                    self.read("/inventory/balances?sku=00001")["items"], []
                )
        self.submit(goods())

    def race(self, requests):
        self.assertEqual(self.post(purchase()).status_code, 201)
        barrier = Barrier(2, timeout=8)

        def at_insert(original):
            def run(*args):
                barrier.wait()
                return original(*args)

            return run

        async def concurrent():
            return await asyncio.gather(
                *(
                    self.client.post(
                        self.prefix + REF + "/" + path,
                        json=data,
                        headers=self.buyer | {"Idempotency-Key": key},
                    )
                    for path, key, data in requests
                )
            )

        with (
            patch.object(
                receiving, "write_receipt", at_insert(receiving.write_receipt)
            ),
            patch.object(
                receiving, "write_closure", at_insert(receiving.write_closure)
            ),
        ):
            responses = self.run_async(concurrent())
        return sorted(responses, key=lambda r: r.status_code)

    def check_receipts(self, n):
        self.assertEqual(
            (
                self.count("receipt"),
                self.count("receipt_line"),
                self.count("inventory_movement"),
            ),
            (n, n, 1 + n),
        )
        if n:
            self.check_stock(708, 12)
        else:
            self.assertEqual(self.read("/inventory/balances?sku=00001")["items"], [])

    def test_simultaneous_retry(self):
        a, b = self.race([("receipts", "k", goods())] * 2)
        self.assertEqual((a.status_code, b.status_code), (200, 201))
        self.assertEqual(a.json(), b.json())
        self.assertEqual(self.submit(goods(), "k", status=200), a.json())
        self.check_receipts(1)

    def test_conflicting_retry(self):
        a, b = self.race([("receipts", "k", goods(ref)) for ref in ("A", "B")])
        self.assertEqual(
            (a.status_code, b.status_code, b.json()["error"]["code"]),
            (201, 409, "IDEMPOTENCY_CONFLICT"),
        )
        self.check_receipts(1)

    def test_competing_over_receipt(self):
        a, b = self.race([("receipts", ref, goods(ref)) for ref in ("A", "B")])
        self.assertEqual(
            (a.status_code, b.status_code, b.json()["error"]["code"]),
            (201, 409, "EXCESS_RECEIPT"),
        )
        self.check_receipts(1)

    def test_competing_closures(self):
        a, b = self.race([("closure", ref, {}) for ref in ("A", "B")])
        self.assertEqual(
            (a.status_code, b.status_code, b.json()["error"]["code"]),
            (201, 409, "DELIVERY_CLOSED"),
        )
        self.assertEqual(self.count("delivery_closure"), 1)
        self.check_receipts(0)

    def test_identical_closures(self):
        a, b = self.race([("closure", "same", {})] * 2)
        self.assertEqual((a.status_code, b.status_code), (200, 201))
        self.assertEqual(a.json(), b.json())
        self.assertEqual(self.count("delivery_closure"), 1)
        self.check_receipts(0)

    def test_receipt_against_closure(self):
        a, b = self.race([("closure", "k", {}), ("receipts", "k", goods())])
        self.assertEqual(self.count("delivery_closure"), 1)
        self.assertEqual(a.status_code, 201)
        if b.status_code == 409:
            self.assertEqual(b.json()["error"]["code"], "DELIVERY_CLOSED")
            self.check_receipts(0)
            self.check_invoice(0, 0, 0, 1200, "600000.0000", True)
        else:
            self.assertEqual(b.status_code, 201)
            self.check_receipts(1)
            self.check_invoice(720, 12, 0, 480, "246000.0000", True)

    def test_multi_invoice_report_cost_and_filtered_totals(self):
        # Exercise the real query shape with two suppliers, multiple lines and deliveries.
        from sqlalchemy import event

        for i in range(24):
            data = purchase(INV_PK_001)
            data["supplier"] = "S1" if i % 2 else "S2"
            ref = f"I{i:03}"
            data["invoice_ref"] = ref
            data["lines"] *= 4
            self.assertEqual(self.post(data, ref).status_code, 201)
            for part in ("a", "b"):
                name = ref + part
                doc = goods(name, 10, "2")
                doc["lines"] = [
                    doc["lines"][0] | {"invoice_line_no": line} for line in range(1, 5)
                ]
                self.submit(doc, name, "/purchase-invoices/" + ref + "/receipts")
        statements = []

        def capture(conn, cursor, statement, parameters, context, many):
            statements.append((statement, parameters))

        engine = app.state.database.engine
        event.listen(engine, "before_cursor_execute", capture)
        try:
            result = self.read(
                "/supplier-discrepancies?limit=5&supplier=S1&positive=true"
            )
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        self.assertEqual(len(statements), 2)  # contract and report
        self.assertEqual(len(result["items"]), 5)
        self.assertTrue(result["next_cursor"])
        self.assertEqual(
            {r["supplier_currency_exposure"] for r in result["items"]}, {"96000.0000"}
        )
        sql, parameters = statements[-1]
        with self.engine.connect() as db:
            plan = db.exec_driver_sql(
                "EXPLAIN (ANALYZE, FORMAT JSON) " + sql, parameters
            ).scalar_one()[0]
        print("Synthetic supplier report execution ms", plan["Execution Time"])
        self.assertEqual(plan["Plan"]["Actual Rows"], 6)  # one lookahead row
