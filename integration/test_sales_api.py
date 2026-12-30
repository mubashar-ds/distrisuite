"""Signed HTTP sales and inspections against an isolated PostgreSQL cluster."""

import asyncio
import os
import subprocess
from threading import Barrier
from unittest.mock import patch
from urllib.parse import urlencode

import psycopg
from sqlalchemy import event

from distri.main import app
from distri.receiving import replay
from distri.scenarios import INV_104, INV_PK_001
from integration.test_purchasing_api import BusinessAPI, purchase
from integration.test_receiving_api import REF, goods

SALES = "/sales"
RETURNS = "/sales/SO-1/returns"
ELIGIBLE = "/sales/SO-1/returnable-lines"


def sale(ref="SO-1", packs=40, warehouse="A", price="3.75"):
    return {
        "sale_ref": ref,
        "warehouse": warehouse,
        "currency": "USD",
        "lines": [
            {
                "sku": "S12",
                "pack": "each",
                "factor": 1,
                "packs": packs,
                "unit_price": price,
            }
        ],
    }


def inspection(ref="RT-1", units=3, damaged=1, line=1):
    return {
        "return_ref": ref,
        "line_no": line,
        "returned_units": str(units),
        "damaged_units": str(damaged),
    }


class SalesAPI(BusinessAPI):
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
                "sales:post",
                "sales:read",
                "returns:post",
                "returns:read",
                "receipts:post",
                "inventory:read",
                "movements:read",
                "deliveries:close",
                "reconciliation:read",
            ]
        )
        self.enterContext(patch.dict(os.environ, self.accounts.environment))

    def read(self, path, status=200, headers=None):
        response = self.get(self.prefix + path, headers)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def submit(self, body, key="k", path=SALES, status=201, headers=None):
        response = self.post(body, key, headers, self.prefix + path)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def stock(self, sellable, held, sku="S12", warehouse="A"):
        (row,) = self.read(f"/inventory/balances?sku={sku}&warehouse={warehouse}")[
            "items"
        ]
        self.assertEqual(
            (row["sellable"], row["held"], row["on_site"]),
            tuple(map(str, (sellable, held, sellable + held))),
        )

    def facts(self, sales, lines, returns, movements):
        self.assertEqual(
            tuple(
                self.count(t)
                for t in ("sale", "sale_line", "customer_return", "inventory_movement")
            ),
            (sales, lines, returns, movements),
        )

    def race(self, first, second, statuses):
        # Both transactions have completed their initial replay lookup before either inserts.
        app.state.database.sessions()
        engine = app.state.database.engine
        barrier = Barrier(2, timeout=6)
        arrivals = []

        def synchronize(conn, cursor, sql, params, context, many):
            if sql.startswith(
                ("INSERT INTO distri.sale (", "INSERT INTO distri.customer_return (")
            ):
                arrivals.append(barrier.wait())

        async def run():
            async def send(path, body, key, other=False):
                prefix = f"/api/v1/businesses/{self.b}" if other else self.prefix
                return await self.client.post(
                    prefix + path,
                    json=body,
                    headers=(self.other if other else self.buyer)
                    | {"Idempotency-Key": key},
                )

            return await asyncio.wait_for(
                asyncio.gather(send(*first), send(*second)), timeout=18
            )

        event.listen(engine, "before_cursor_execute", synchronize)
        try:
            responses = self.run_async(run())
        finally:
            event.remove(engine, "before_cursor_execute", synchronize)
        self.assertEqual(
            sorted(r.status_code for r in responses),
            statuses,
            [r.text for r in responses],
        )
        self.assertCountEqual(arrivals, [0, 1])
        return sorted(responses, key=lambda r: r.status_code)

    def test_last_sellable_units_and_held_denial(self):
        self.assertEqual(self.post(purchase()).status_code, 201)
        self.submit(goods(packs=1, damaged="2"), path=REF + "/receipts")
        body = sale(packs=10)
        body["lines"][0]["sku"] = "00001"
        _, loser = self.race(
            (SALES, body, "a"), (SALES, body | {"sale_ref": "SO-2"}, "b"), [201, 409]
        )
        self.assertEqual(loser.json()["error"]["code"], "INSUFFICIENT_SELLABLE_STOCK")
        body["lines"][0]["packs"] = 1
        self.assertEqual(
            self.submit(body | {"sale_ref": "SO-3"}, "c", status=409)["error"]["code"],
            "INSUFFICIENT_SELLABLE_STOCK",
        )
        self.facts(1, 1, 0, 3)
        self.stock(0, 2, "00001")

    def test_inspections_follow_original_line_and_lot(self):
        body = sale(packs=5)
        body["lines"].append(
            body["lines"][0]
            | {"batch": "L2", "expires_on": "2028-01-01", "unit_price": "0"}
        )
        original = self.submit(body)
        self.assertEqual(original["total"], "18.7500")
        for key, qty, damaged, left in (("a", 2, 0, 3), ("b", 2, 2, 1), ("c", 1, 0, 0)):
            doc = self.submit(inspection(key, qty, damaged, 2), key, RETURNS)
            self.assertEqual(doc, self.read("/returns/" + key))
            self.assertEqual(
                (
                    doc["sku"],
                    doc["warehouse"],
                    doc["batch"],
                    doc["expires_on"],
                    doc["good_returned_units"],
                ),
                ("S12", "A", "L2", "2028-01-01", str(qty - damaged)),
            )
            first, second = self.read(ELIGIBLE)["lines"]
            self.assertEqual(first["remaining_returnable_units"], "5")
            self.assertEqual(
                (
                    second["sold_units"],
                    second["previously_returned_units"],
                    second["remaining_returnable_units"],
                ),
                ("5", str(5 - left), str(left)),
            )
        self.assertEqual(
            self.submit(inspection("d", 1, 0, 2), "d", RETURNS, 409)["error"]["code"],
            "EXCESS_RETURN",
        )
        self.assertEqual(self.read("/sales/SO-1"), original)
        self.facts(1, 2, 3, 6)
        self.stock(33, 2)

    def lifecycle(
        self, case, sku, checkpoints, units, price, total, qty, damaged, exposure
    ):
        path = "/purchase-invoices/" + case.ref
        report = "/supplier-discrepancies?invoice_ref=" + case.ref
        invoice = self.submit(purchase(case), path="/purchase-invoices")
        self.assertEqual(
            invoice["total"], "300.0000" if case == INV_104 else "600000.0000"
        )
        self.assertEqual(invoice["lines"][0]["units"], str(case.billed))
        if case.opening:
            self.stock(case.opening, 0, sku)
        else:
            self.assertEqual(self.read("/inventory/balances?sku=" + sku)["items"], [])
        for e, counts in zip(case.events[:2], checkpoints, strict=True):
            delivery = goods(e.ref, e.units // case.units_per_pack, str(e.damaged))
            delivery["lines"][0].update(
                sku=sku, pack=invoice["lines"][0]["pack"], factor=case.units_per_pack
            )
            self.submit(delivery, e.ref, path + "/receipts")
            self.stock(*counts, sku)
        before = self.count("inventory_movement")
        self.submit({}, case.events[2].ref, path + "/closure")
        self.assertEqual(before, self.count("inventory_movement"))
        closed = self.read(path + "/reconciliation")
        summary = self.read(report)
        oracle = replay(list(case.events[:3]), billed=case.billed, opening=case.opening)
        for row in (closed, *summary["items"]):
            self.assertEqual(
                (
                    row["received"],
                    row["damaged"],
                    row["confirmed_shortage"],
                    row["potential_exposure"],
                    row["closed"],
                ),
                (
                    str(oracle.received),
                    str(oracle.inbound_damage),
                    str(oracle.short),
                    exposure,
                    True,
                ),
            )
        self.assertEqual(summary["items"][0]["supplier_currency_exposure"], exposure)
        self.stock(oracle.sellable, oracle.held, sku)
        body = sale() | {
            "currency": case.currency,
            "lines": [
                purchase(case)["lines"][0]
                | {"packs": units // case.units_per_pack, "unit_price": price}
            ],
        }
        sold = self.submit(body)
        self.assertEqual(
            (sold["total"], sold["lines"][0]["units"], sold["lines"][0]["unit_price"]),
            (total, str(units), price),
        )
        self.stock(oracle.sellable - units, oracle.held, sku)
        self.assertEqual(
            self.read(ELIGIBLE)["lines"][0]["remaining_returnable_units"], str(units)
        )
        returned = inspection(units=qty, damaged=damaged)
        evidence = self.submit(returned, path=RETURNS)
        self.assertEqual(evidence["good_returned_units"], str(qty - damaged))
        self.assertEqual(self.submit(body, status=200), sold)
        self.assertEqual(self.submit(returned, path=RETURNS, status=200), evidence)
        self.assertEqual(
            self.read(ELIGIBLE)["lines"][0]["remaining_returnable_units"],
            str(units - qty),
        )
        self.assertEqual(self.read(path), invoice)
        self.assertEqual(self.read(path + "/reconciliation"), closed)
        self.assertEqual(self.read(report), summary)
        history = self.read("/inventory/movements?sku=" + sku)["items"]
        expected = [("opening", "INIT", "40", "0")] if case.opening else []
        expected.extend(
            ("receipt", e.ref, str(e.units - e.damaged), str(e.damaged))
            for e in case.events[:2]
        )
        expected.extend(
            [
                ("sale", "SO-1", str(-units), "0"),
                ("return", "RT-1", str(qty - damaged), str(damaged)),
            ]
        )
        self.assertCountEqual(
            [
                (m["kind"], m["source_ref"], m["sellable_delta"], m["held_delta"])
                for m in history
            ],
            expected,
        )
        self.facts(1, 1, 1, before + 2)

    def test_inv_104_full_replay(self):
        self.lifecycle(
            INV_104,
            "S12",
            [(109, 3), (152, 4)],
            70,
            "3.7500",
            "262.5000",
            3,
            1,
            "20.0000",
        )
        final = replay(list(INV_104.events), billed=120, opening=40)
        self.assertEqual(
            (final.sellable, final.held, final.inbound_damage, final.short),
            (84, 5, 4, 4),
        )
        self.stock(final.sellable, final.held)

    def test_inv_pk_001_synthetic_continuation(self):
        self.lifecycle(
            INV_PK_001,
            "00001",
            [(708, 12), (1160, 16)],
            240,
            "600.0000",
            "144000.0000",
            10,
            2,
            "20000.0000",
        )
        self.stock(928, 18, "00001")

    def test_repeated_sku_and_corrected_retry(self):
        self.assertEqual(self.post(purchase()).status_code, 201)
        self.submit(goods(packs=2, damaged="0"), path=REF + "/receipts")
        carton = purchase()["lines"][0] | {"packs": 1, "unit_price": "2.5001"}
        each = sale(packs=13)["lines"][0] | {"sku": "00001"}
        body = sale() | {"lines": [carton, each]}
        self.assertEqual(
            self.submit(body, status=409)["error"]["code"],
            "INSUFFICIENT_SELLABLE_STOCK",
        )
        self.facts(0, 0, 0, 2)
        self.stock(24, 0, "00001")
        for bad in ({"factor": 13}, {"sku": "UNKNOWN"}, {"pack": "crate"}):
            problem = self.submit(sale() | {"lines": [carton, each | bad]}, status=422)
            self.assertEqual(problem["error"]["code"], "INVALID_PACKAGING")
        each["packs"] = 12
        result = self.submit(body)
        self.assertEqual(result["total"], "75.0012")
        self.assertEqual(
            [x["line_value"] for x in result["lines"]], ["30.0012", "45.0000"]
        )
        self.stock(0, 0, "00001")
        self.facts(1, 2, 0, 4)
        self.submit(body | {"lines": [each, carton]}, status=409)

    def test_opposite_order_multi_product_sales(self):
        self.assertEqual(self.post(purchase()).status_code, 201)
        self.submit(goods(packs=1, damaged="0"), path=REF + "/receipts")
        lines = [sale()["lines"][0], purchase()["lines"][0] | {"packs": 1}]
        a, b = sale() | {"lines": lines}, sale("SO-2") | {"lines": lines[::-1]}
        winner, loser = self.race((SALES, a, "x"), (SALES, b, "y"), [201, 409])
        self.assertEqual(loser.json()["error"]["code"], "INSUFFICIENT_SELLABLE_STOCK")
        expected = a if winner.json()["sale_ref"] == "SO-1" else b
        self.assertEqual(
            [(l["line_no"], l["sku"]) for l in winner.json()["lines"]],
            [(i, l["sku"]) for i, l in enumerate(expected["lines"], 1)],
        )
        self.stock(0, 0)
        self.stock(0, 0, "00001")
        self.facts(1, 2, 0, 4)

    def test_concurrent_sale_retry_and_lost_response(self):
        a, b = self.race(
            (SALES, sale(), "k"), (SALES, sale(price="3.7500"), "k"), [200, 201]
        )
        self.assertEqual(a.json(), b.json())
        app.state.database.dispose()
        self.assertEqual(self.submit(sale(), status=200), b.json())
        self.stock(0, 0)
        self.facts(1, 1, 0, 2)

    def test_concurrent_conflicting_sales(self):
        _, err = self.race((SALES, sale(), "k"), (SALES, sale("SO-2"), "k"), [201, 409])
        self.assertEqual(err.json()["error"]["code"], "IDEMPOTENCY_CONFLICT")
        self.stock(0, 0)
        self.facts(1, 1, 0, 2)

    def test_concurrent_final_return(self):
        self.submit(sale())
        self.submit(inspection(units=37, damaged=0), path=RETURNS)
        _, err = self.race(
            (RETURNS, inspection("a"), "a"), (RETURNS, inspection("b"), "b"), [201, 409]
        )
        self.assertEqual(err.json()["error"]["code"], "EXCESS_RETURN")
        self.assertEqual(
            self.read(ELIGIBLE)["lines"][0]["remaining_returnable_units"], "0"
        )
        self.stock(39, 1)
        self.facts(1, 1, 2, 4)

    def test_concurrent_return_retry_after_full_return(self):
        self.submit(sale(packs=3))
        request = (RETURNS, inspection(), "k")
        a, b = self.race(request, request, [200, 201])
        self.assertEqual(a.json(), b.json())
        self.assertEqual(self.submit(inspection(), path=RETURNS, status=200), a.json())
        self.stock(39, 1)
        self.facts(1, 1, 1, 3)

    def test_concurrent_conflicting_returns(self):
        self.submit(sale())
        _, err = self.race(
            (RETURNS, inspection(), "k"), (RETURNS, inspection("b"), "k"), [201, 409]
        )
        self.assertEqual(err.json()["error"]["code"], "IDEMPOTENCY_CONFLICT")
        self.stock(2, 1)
        self.facts(1, 1, 1, 3)

    def test_concurrent_good_return_and_sale(self):
        self.submit(sale(packs=30))
        self.race(
            (RETURNS, inspection(damaged=0), "a"),
            (SALES, sale("SO-2", 10), "b"),
            [201, 201],
        )
        self.stock(3, 0)
        self.facts(2, 2, 1, 4)
        self.assertEqual(
            self.read(ELIGIBLE)["lines"][0]["remaining_returnable_units"], "27"
        )

    def test_concurrent_businesses_same_identifiers(self):
        self.race((SALES, sale(), "k"), (SALES, sale(), "k", True), [201, 201])
        self.stock(0, 0)
        self.facts(1, 1, 0, 2)
        other = f"/api/v1/businesses/{self.b}"
        self.assertEqual(
            self.get(other + "/inventory/balances", self.other).json()["items"][0][
                "sellable"
            ],
            "0",
        )
        self.submit(inspection(), path=RETURNS)
        self.assertEqual(
            self.get(other + ELIGIBLE, self.other).json()["lines"][0][
                "remaining_returnable_units"
            ],
            "40",
        )
        self.assertEqual(self.get(other + "/returns/RT-1", self.other).status_code, 404)
        self.assertEqual(self.get(other + ELIGIBLE).status_code, 404)
        self.assertEqual(
            self.post(sale("over", 1), "over", self.other, other + SALES).status_code,
            409,
        )

    def test_concurrent_warehouses_and_revocation(self):
        self.grant["warehouses"].append("B")
        with patch.dict(os.environ, self.accounts.environment):
            self.submit(sale("empty", 1, "B"), "empty", status=409)
            invoice = purchase(INV_104)
            self.submit(invoice, path="/purchase-invoices")
            delivery = goods(packs=12, damaged="1", warehouse="B")
            delivery["lines"][0].update(sku="S12", factor=1, pack="each")
            self.submit(delivery, path="/purchase-invoices/INV-104/receipts")
            b = sale("hidden", 11, "B")
            self.race((SALES, b, "b"), (SALES, sale(), "a"), [201, 201])
            self.submit(inspection(), "b", "/sales/hidden/returns")
            self.stock(2, 2, "S12", "B")
            self.stock(0, 0)
            self.facts(2, 2, 1, 5)
        for path in (
            "/sales/hidden",
            "/sales/hidden/returnable-lines",
            "/returns/RT-1",
            "/sales?warehouse=B",
        ):
            self.assertEqual(self.read(path, 404)["error"]["code"], "NOT_FOUND")
        self.submit(b, "b", status=404)
        self.submit(inspection(), "b", "/sales/hidden/returns", 404)
        self.submit(inspection(line=999), "b", "/sales/hidden/returns", 404)
        self.submit(inspection("different"), "b", RETURNS, 409)
        self.assertEqual(self.read("/sales?sale_ref=hidden")["items"], [])
        page = self.read("/sales?limit=1")
        self.assertEqual(
            ([s["sale_ref"] for s in page["items"]], page["next_cursor"]),
            (["SO-1"], None),
        )
        self.facts(2, 2, 1, 5)

    def test_price_free_inspection_and_actor_binding(self):
        self.submit(sale())
        self.submit(inspection(), path=RETURNS)
        peer = self.accounts.headers("peer")
        self.submit(sale(), status=403, headers=peer)
        self.submit(inspection(), path=RETURNS, status=403, headers=peer)
        self.grant["operations"] = ["returns:post"]
        with patch.dict(os.environ, self.accounts.environment):
            for path in (
                SALES,
                SALES + "/SO-1",
                "/supplier-discrepancies",
                "/purchase-invoices",
                "/returns/RT-1",
            ):
                self.read(path, 403)
            self.submit(sale(), status=403)
            for doc in (
                self.read(ELIGIBLE),
                self.submit(inspection(), path=RETURNS, status=200),
                self.submit(inspection("new"), "new", RETURNS),
            ):
                for record in [doc, *doc.get("lines", [])]:
                    self.assertTrue(
                        set(record)
                        <= {
                            "sale_ref",
                            "warehouse",
                            "lines",
                            "line_no",
                            "sku",
                            "pack",
                            "factor",
                            "packs",
                            "batch",
                            "expires_on",
                            "sold_units",
                            "previously_returned_units",
                            "remaining_returnable_units",
                            "return_ref",
                            "posted_at",
                            "returned_units",
                            "damaged_units",
                            "good_returned_units",
                        }
                    )
        self.grant["operations"] = ["returns:read"]
        with patch.dict(os.environ, self.accounts.environment):
            self.read(ELIGIBLE, 403)
            self.submit(inspection(), path=RETURNS, status=403)
            self.read("/returns/RT-1")
        self.facts(1, 1, 2, 4)

    def test_invalid_inspection_and_reference_conflicts(self):
        self.submit(sale(packs=10))
        self.submit(sale("second", 10), "second")
        self.submit(sale(packs=10), "another", status=409)
        self.submit(inspection(), path="/sales/absent/returns", status=404)
        for body, status, code in (
            (inspection(line=2), 422, "INVALID_SALE_LINE"),
            (inspection(damaged=4), 422, "EXCESS_DAMAGE"),
            (inspection(units=10**19 - 1), 409, "EXCESS_RETURN"),
        ):
            self.assertEqual(
                self.submit(body, path=RETURNS, status=status)["error"]["code"], code
            )
        self.facts(2, 2, 0, 3)
        self.submit(inspection(), path=RETURNS)
        self.assertEqual(
            self.submit(inspection(), "another", RETURNS, 409)["error"]["code"],
            "DUPLICATE_REFERENCE",
        )
        for path, body in (
            (RETURNS, inspection(damaged=2)),
            (RETURNS, inspection(line=2)),
            ("/sales/second/returns", inspection()),
        ):
            self.assertEqual(
                self.submit(body, path=path, status=409)["error"]["code"],
                "IDEMPOTENCY_CONFLICT",
            )
        self.stock(22, 1)
        self.facts(2, 2, 1, 4)

    def test_scoped_keyset_and_raw_time_filters(self):
        docs = [self.submit(sale(ref, 1), ref) for ref in ("C", "A", "B")]
        rows = []
        after = None
        for _ in docs:
            query = urlencode({"limit": 1, **({"after": after} if after else {})})
            page = self.read("/sales?" + query)
            rows.extend(page["items"])
            after = page["next_cursor"]
        self.assertIsNone(after)
        self.assertEqual([r["sale_ref"] for r in rows], ["C", "A", "B"])
        stamp = rows[1]["posted_at"]
        self.assertEqual(
            self.read("/sales?" + urlencode({"start": stamp, "warehouse": "A"}))[
                "items"
            ],
            rows[1:],
        )
        self.assertEqual(
            self.read("/sales?" + urlencode({"end": stamp}))["items"], rows[:1]
        )
        self.assertEqual(self.read("/sales?sale_ref=A")["items"], rows[1:2])
        for query in (
            "start=1700000000",
            "end=20260101",
            "after=invalid",
            "limit=201",
            urlencode({"start": stamp, "end": stamp}),
        ):
            self.read("/sales?" + query, 422)

    def test_runtime_capability_drift_and_recovery(self):
        self.submit(sale(packs=1))
        changes = (
            [
                (
                    f"REVOKE {right} ON distri.{table} FROM distrisuite_app",
                    f"GRANT {right} ON distri.{table} TO distrisuite_app",
                )
                for table, right in (
                    ("sale", "SELECT"),
                    ("sale_line", "SELECT"),
                    ("customer_return", "SELECT"),
                    ("sale", "INSERT(currency)"),
                    ("sale_line", "INSERT"),
                    ("customer_return", "INSERT(damaged)"),
                )
            ]
            + [
                (
                    f"ALTER TABLE distri.{table} DISABLE TRIGGER {trigger}",
                    f"ALTER TABLE distri.{table} ENABLE TRIGGER {trigger}",
                )
                for table, trigger in (
                    ("sale", "complete_sale"),
                    ("sale_line", "guard_sale_line"),
                    ("customer_return", "guard_customer_return"),
                )
            ]
            + [
                (
                    "ALTER FUNCTION distri.guard_posting() STABLE",
                    "ALTER FUNCTION distri.guard_posting() VOLATILE",
                ),
                (
                    "ALTER TABLE distri.sale_line RENAME COLUMN units TO missing_units",
                    "ALTER TABLE distri.sale_line RENAME COLUMN missing_units TO units",
                ),
                (
                    "ALTER TABLE distri.sale RENAME CONSTRAINT uq_sale_business_id_request_key TO wrong_key",
                    "ALTER TABLE distri.sale RENAME CONSTRAINT wrong_key TO uq_sale_business_id_request_key",
                ),
                (
                    "ALTER TABLE distri.sale ALTER posted_at DROP DEFAULT",
                    "ALTER TABLE distri.sale ALTER posted_at SET DEFAULT now()",
                ),
                (
                    "ALTER TABLE distri.customer_return ALTER posted_at DROP DEFAULT",
                    "ALTER TABLE distri.customer_return ALTER posted_at SET DEFAULT now()",
                ),
            ]
        )
        with self.cluster.admin() as db:
            for change, restore in changes:
                with self.subTest(change=change):
                    db.execute(change)
                    try:
                        for result in (
                            self.read(ELIGIBLE, 503),
                            self.submit(sale("later", 1), "later", status=503),
                            self.submit(inspection(units=1), path=RETURNS, status=503),
                        ):
                            self.assertEqual(
                                result["error"]["code"], "DATABASE_UNAVAILABLE"
                            )
                        self.assertEqual(self.get("/health/ready").status_code, 200)
                    finally:
                        db.execute(restore)
                    self.read(ELIGIBLE)
        self.facts(1, 1, 0, 2)
        self.submit(sale("later", 1), "later")
        self.submit(inspection(units=1), path=RETURNS)
        self.stock(38, 1)

    def test_commit_acknowledgement_lost_after_database_success(self):
        self.read(SALES)
        dialect = app.state.database.engine.dialect
        commit = dialect.do_commit

        def lose_ack(connection):
            commit(connection)
            raise psycopg.OperationalError("synthetic lost reply")

        for path, command, detail in (
            (SALES, sale(), "/sales/SO-1"),
            (RETURNS, inspection(units=40), "/returns/RT-1"),
        ):
            with patch.object(dialect, "do_commit", side_effect=lose_ack) as attempted:
                problem = self.submit(command, path=path, status=503)
                attempted.assert_called_once()
            self.assertEqual(problem["error"]["code"], "COMMIT_UNKNOWN")
            self.assertEqual(
                self.submit(command, path=path, status=200), self.read(detail)
            )
        self.facts(1, 1, 1, 3)
        self.stock(39, 1)

    def test_http_rejects_ambiguous_keys_and_client_controlled_fields(self):
        for path, body, overrides in (
            (SALES, sale(), {"actor": "client", "posted_at": "2026-01-01"}),
            (RETURNS, inspection(), {"sku": "S12", "warehouse": "B", "batch": "lot"}),
        ):
            for keys, status in (([], 422), (["a", "b"], 400), (["invalid key"], 422)):
                result = self.run_async(
                    self.client.post(
                        self.prefix + path,
                        json=body,
                        headers=[
                            *self.buyer.items(),
                            *(("Idempotency-Key", k) for k in keys),
                        ],
                    )
                )
                self.assertEqual(result.status_code, status, result.text)
            self.submit(body | overrides, path=path, status=422)
            self.submit(body | {"extra": "x" * (128 * 1024)}, path=path, status=413)
        self.facts(0, 0, 0, 1)

    def test_unrelated_deferred_failure_and_recovery(self):
        with self.cluster.admin() as db:
            db.execute("""CREATE FUNCTION distri.reject_sale() RETURNS trigger LANGUAGE plpgsql AS $$
              BEGIN RAISE EXCEPTION 'Insufficient sellable stock' USING ERRCODE='23514'; END $$""")
            db.execute("""CREATE CONSTRAINT TRIGGER reject_sale AFTER INSERT ON distri.sale
              DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION distri.reject_sale()""")
            try:
                failure = self.submit(sale(), status=500)
                self.assertEqual(failure["error"]["code"], "PERSISTENCE_FAILURE")
                self.assertNotIn("Insufficient", str(failure))
                self.facts(0, 0, 0, 1)
                self.stock(40, 0)
            finally:
                db.execute("DROP TRIGGER reject_sale ON distri.sale")
                db.execute("DROP FUNCTION distri.reject_sale()")
        self.submit(sale())
        self.stock(0, 0)

    def test_maximum_values_node_and_query_plans(self):
        n = 2147483647
        line = {
            "sku": "00001",
            "pack": "max",
            "factor": n,
            "packs": n,
            "unit_price": "999999999999.9999",
        }
        invoice = purchase() | {"lines": [line] * 200}
        self.submit(invoice, path="/purchase-invoices")
        parcel = {k: v for k, v in line.items() if k != "unit_price"}
        self.submit(
            goods()
            | {
                "lines": [
                    parcel | {"invoice_line_no": i, "damaged": "0"}
                    for i in range(1, 201)
                ]
            },
            path=REF + "/receipts",
        )
        balance = "/inventory/balances?sku=00001"
        bodies = [self.get(self.prefix + balance).content]
        response = self.post(sale() | {"lines": [line] * 200}, path=self.prefix + SALES)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(
            response.json()["total"], "922337202826484029566279717351587.8200"
        )
        bodies.append(response.content)
        self.stock(0, 0, "00001")
        for idx, units in enumerate((2**53 - 1, 2**53, n * n), 1):
            returned = self.post(
                inspection(str(idx), units, units - 1, idx),
                str(idx),
                path=self.prefix + RETURNS,
            )
            self.assertEqual(returned.status_code, 201, returned.text)
            bodies.append(returned.content)
        self.facts(1, 200, 3, 404)
        self.stock(3, 2**54 + n * n - 4, "00001")
        for path, rows in (
            (ELIGIBLE, 200),
            (balance, 1),
            ("/inventory/movements?kind=sale&limit=1", 2),
        ):
            statements = []

            def capture(
                conn, cursor, sql, params, context, many, statements=statements
            ):
                statements.append((sql, params))

            engine = app.state.database.engine
            event.listen(engine, "before_cursor_execute", capture)
            try:
                response = self.get(self.prefix + path)
            finally:
                event.remove(engine, "before_cursor_execute", capture)
            self.assertEqual(response.status_code, 200)
            bodies.append(response.content)
            self.assertEqual(len(statements), 2)  # capability probe plus one data query
            sql, params = statements[-1]
            with self.engine.connect() as connection:
                plan = connection.exec_driver_sql(
                    "EXPLAIN (ANALYZE, FORMAT JSON) " + sql, params
                ).scalar_one()[0]
            self.assertEqual(plan["Plan"]["Actual Rows"], rows)
            print("Synthetic sales", path, "execution ms", plan["Execution Time"])
        # Send raw HTTP bodies straight to JSON.parse without Python numeric conversion.
        subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                """
          import assert from 'node:assert/strict';
          import {readFileSync} from 'node:fs';
          const [opening,sale,a,b,c,eligible,final,movements]=JSON.parse(readFileSync(0,'utf8'));
          const max=2147483647n**2n;
          assert.equal(opening.items[0].sellable,String(max*200n));
          assert.equal(sale.lines.length,200);
          assert.ok(sale.lines.every(l=>l.units===String(max) && l.unit_price==='999999999999.9999'));
          assert.equal(BigInt(sale.total.replace('.','')),max*200n*9999999999999999n);
          for (const [i,units] of [2n**53n-1n,2n**53n,max].entries()) {
            const returned=[a,b,c][i];
            assert.equal(returned.returned_units,String(units));
            assert.equal(returned.good_returned_units,'1');
            assert.equal(returned.damaged_units,String(units-1n));
            assert.equal(eligible.lines[i].previously_returned_units,String(units));
            assert.equal(eligible.lines[i].remaining_returnable_units,String(max-units));
          }
          assert.equal(final.items[0].on_site,String(2n**54n+max-1n));
          assert.equal(movements.items[0].sellable_delta,String(-max));
        """,
            ],
            input=b"[" + b",".join(bodies) + b"]",
            timeout=15,
            check=True,
        )
