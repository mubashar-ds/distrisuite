"""Exercise the real revision only on a fresh, identity-checked temporary cluster."""

import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from distri.db import models as m
from distri.db.config import DatabaseSettings, MigrationDatabaseSettings
from distri.db.session import create_app_engine, create_session_factory
from distri.receiving import replay
from distri.scenarios import INV_104, INV_PK_001
from integration.onboarding import close_setup, grant_setup, initial, provision_setup
from integration.test_postgres import DisposablePostgres
from scripts.onboard_business import apply

ROOT = Path(__file__).resolve().parents[1]
SKU = "0000123"


def audit(ref):
    return {"actor": "tester", "request_key": ref, "payload_hash": "a" * 64}


class BusinessTests(DisposablePostgres):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.enterClassContext(patch.object(sys, "path", sys.path.copy()))
        cls.config = Config(ROOT / "alembic.ini")
        with cls.cluster.admin() as conn:
            if conn.execute(
                "SELECT to_regclass('distri_meta.alembic_version')"
            ).fetchone()[0]:
                raise RuntimeError("Expected an empty test baseline")
        command.upgrade(cls.config, "head")
        command.upgrade(cls.config, "head")

        cls.setup_login = provision_setup(cls.cluster)
        cls.addClassCleanup(close_setup, cls.cluster)

    def setUp(self):
        self.engine = create_app_engine(DatabaseSettings())
        self.addCleanup(self.engine.dispose)
        self.migration = create_engine(
            MigrationDatabaseSettings().build_url(), hide_parameters=True
        )
        self.addCleanup(self.migration.dispose)
        self.business = uuid4()
        self.seed(self.business)

    def seed(self, business):
        self.assertTrue(apply(initial(business), *self.setup_login))

    @contextmanager
    def owner(self):
        # Only migration-level integrity probes need to bypass the new insert denials.
        with self.migration.begin() as conn:
            conn.exec_driver_sql("SET LOCAL ROLE distrisuite_owner")
            yield conn

    def add(self, conn, model, **fields):
        conn.execute(
            model.__table__.insert(), dict(business_id=self.business, **fields)
        )

    def rows(self, conn, model):
        return conn.execute(
            select(model).where(model.business_id == self.business)
        ).all()

    def invoice(self, conn, case=INV_104, **overrides):
        self.add(
            conn,
            m.PurchaseInvoice,
            invoice_ref=case.ref,
            supplier="S",
            currency=case.currency,
            line_count=1,
            **audit(case.ref),
        )
        fields = {
            "invoice_ref": case.ref,
            "line_no": 1,
            "sku": SKU,
            "pack": "each" if case.units_per_pack == 1 else "carton",
            "factor": case.units_per_pack,
            "packs": case.packs,
            "unit_price": case.unit_price,
        }
        self.add(conn, m.InvoiceLine, **(fields | overrides))

    def receipt(self, conn, ref, packs, damaged=0, case=INV_104, **overrides):
        self.add(
            conn,
            m.Receipt,
            invoice_ref=case.ref,
            receipt_ref=ref,
            warehouse="W",
            line_count=1,
            **audit(ref),
        )
        fields = {
            "receipt_ref": ref,
            "invoice_ref": case.ref,
            "invoice_line_no": 1,
            "line_no": 1,
            "sku": SKU,
            "pack": "each" if case.units_per_pack == 1 else "carton",
            "factor": case.units_per_pack,
            "packs": packs,
            "damaged": damaged,
            "batch": "L1",
            "expires_on": date(2030, 8, 1),
        }
        self.add(conn, m.ReceiptLine, **(fields | overrides))

    def sale(self, conn, ref, units, warehouse="W"):
        self.add(
            conn,
            m.Sale,
            sale_ref=ref,
            warehouse=warehouse,
            currency="USD",
            line_count=1,
            **audit(ref),
        )
        self.add(
            conn,
            m.SaleLine,
            sale_ref=ref,
            line_no=1,
            sku=SKU,
            pack="each",
            factor=1,
            packs=units,
            unit_price=Decimal("3.2501"),
        )

    def inspect_return(self, conn, ref, units, damaged=0):
        self.add(
            conn,
            m.CustomerReturn,
            return_ref=ref,
            sale_ref="SO-1",
            line_no=1,
            units=units,
            damaged=damaged,
            **audit(ref),
        )

    def opening(self, conn, units=40, ref="O", **overrides):
        fields = dict(
            opening_ref=ref, warehouse="W", sku=SKU, units=units, **audit(ref)
        )
        self.add(conn, m.OpeningStock, **(fields | overrides))

    @contextmanager
    def rejected(self, state):
        with self.assertRaises(DBAPIError) as error, self.engine.begin() as conn:
            yield conn
        self.assertEqual(error.exception.orig.sqlstate, state)

    def test_history_ownership_and_model_parity(self):
        with self.cluster.admin() as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT version_num FROM distri_meta.alembic_version"
                ).fetchall(),
                [("b002",)],
            )
            objects = conn.execute(
                "SELECT relname, pg_get_userbyid(relowner) FROM pg_class "
                "WHERE relnamespace = 'distri'::regnamespace AND relkind IN ('r','v')"
            ).fetchall()
            expected = {
                t.name
                for md in (m.Base.metadata, m.Projection.metadata)
                for t in md.tables.values()
            }
            self.assertEqual({name for name, _ in objects}, expected)
            self.assertEqual({owner for _, owner in objects}, {"distrisuite_owner"})
            constraints = conn.execute(
                "SELECT conname FROM pg_constraint WHERE connamespace = 'distri'::regnamespace "
                "AND contype IN ('p','f','c','u')"
            ).fetchall()
            self.assertCountEqual(
                [name for (name,) in constraints],
                [
                    c.name
                    for table in m.Base.metadata.tables.values()
                    for c in table.constraints
                ],
            )
        command.check(self.config)

    def check_case(self, case):
        events = []
        if case.opening:
            with self.owner() as conn:
                self.opening(conn, case.opening)
        with self.engine.begin() as conn:
            self.invoice(conn, case)
            self.assertEqual(
                len(self.rows(conn, m.InventoryMovement)), int(bool(case.opening))
            )
            self.assertEqual(self.rows(conn, m.SupplierDiscrepancy)[0].shortage, 0)
        for event in case.events:
            with self.engine.begin() as conn:
                match event.kind:
                    case "receipt":
                        self.receipt(
                            conn,
                            event.ref,
                            event.units // case.units_per_pack,
                            event.damaged,
                            case,
                        )
                    case "close":
                        self.add(
                            conn,
                            m.DeliveryClosure,
                            invoice_ref=case.ref,
                            **audit(event.ref),
                        )
                    case "sale":
                        self.sale(conn, event.ref, event.units)
                    case "return":
                        self.inspect_return(conn, event.ref, event.units, event.damaged)
            events.append(event)
            expected = replay(events, billed=case.billed, opening=case.opening)
            with self.engine.connect() as conn:
                (balance,) = self.rows(conn, m.StockBalance)
                (line,) = self.rows(conn, m.SupplierDiscrepancy)
                self.assertEqual(
                    (balance.sellable, balance.held, balance.on_site),
                    (
                        expected.sellable,
                        expected.held,
                        expected.sellable + expected.held,
                    ),
                )
                self.assertEqual(
                    (
                        line.sku,
                        line.billed,
                        line.received,
                        line.damaged,
                        line.closed,
                        line.shortage,
                    ),
                    (
                        SKU,
                        case.billed,
                        expected.received,
                        expected.inbound_damage,
                        expected.closed,
                        expected.short,
                    ),
                )
                self.assertEqual(
                    (line.currency, line.amount),
                    (
                        case.currency,
                        (expected.inbound_damage + expected.short) * case.unit_price,
                    ),
                )
                movements = self.rows(conn, m.InventoryMovement)
                self.assertEqual(
                    len(movements),
                    int(bool(case.opening)) + len(events) - int(expected.closed),
                )
                for row in movements:
                    self.assertEqual(
                        (row.actor, row.request_key), ("tester", row.source_ref)
                    )
                    self.assertIsNotNone(row.posted_at.tzinfo)
                    if row.kind == "receipt":
                        self.assertEqual(
                            (row.batch, row.expires_on), ("L1", date(2030, 8, 1))
                        )

    def test_inv_104(self):
        self.check_case(INV_104)

    def test_inv_pk_001(self):
        self.check_case(INV_PK_001)

    def test_reversal_to_empty_baseline_then_repeat_upgrade(self):
        # This class owns its cluster. No shared state across tests is assumed.
        self.engine.dispose()
        try:
            command.downgrade(self.config, "base")
            with self.cluster.admin() as conn:
                self.assertEqual(
                    conn.execute(
                        "SELECT * FROM distri_meta.alembic_version"
                    ).fetchall(),
                    [],
                )
                for catalog, namespace in (
                    ("pg_class", "relnamespace"),
                    ("pg_proc", "pronamespace"),
                ):
                    self.assertEqual(
                        conn.execute(
                            f"SELECT count(*) FROM {catalog} WHERE {namespace} = 'distri'::regnamespace"
                        ).fetchone(),
                        (0,),
                    )
        finally:
            command.upgrade(self.config, "head")
        command.upgrade(self.config, "head")
        grant_setup(self.cluster)
        command.check(self.config)

    def test_grants_are_explicit_and_application_cannot_rewrite_history(self):
        with self.cluster.admin() as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT DISTINCT pg_get_userbyid(proowner), prosecdef FROM pg_proc "
                    "WHERE pronamespace = 'distri'::regnamespace AND proname <> 'onboard'"
                ).fetchall(),
                [("distrisuite_owner", False)],
            )
            self.assertEqual(
                conn.execute(
                    "SELECT count(*) FROM pg_default_acl WHERE defaclnamespace = 'distri'::regnamespace"
                ).fetchone(),
                (0,),
            )
            self.assertEqual(
                conn.execute(
                    "SELECT table_name FROM information_schema.table_privileges "
                    "WHERE table_schema = 'distri' AND (grantee = 'PUBLIC' OR "
                    "(grantee = 'distrisuite_app' AND privilege_type NOT IN ('SELECT','INSERT')))"
                ).fetchall(),
                [],
            )
        for sql in (
            "SELECT * FROM distri_meta.alembic_version",
            "UPDATE distri.invoice_line SET packs = 1",
            "DELETE FROM distri.receipt_line",
            "TRUNCATE distri.customer_return",
            "INSERT INTO distri.business DEFAULT VALUES",
            "INSERT INTO distri.opening_stock (posted_at) VALUES (now())",
            "CREATE TABLE distri.bypass (id int)",
            "SET ROLE distrisuite_owner",
        ):
            with self.subTest(sql=sql), self.rejected("42501") as conn:
                conn.exec_driver_sql(sql)
        with self.engine.connect() as conn:
            for table in m.Projection.metadata.tables.values():
                self.assertFalse(
                    conn.scalar(
                        text(
                            "SELECT has_table_privilege(current_user, :relation, 'INSERT,UPDATE,DELETE')"
                        ),
                        {"relation": table.fullname},
                    )
                )

    def test_tenant_foreign_keys_and_scoped_references(self):
        other = uuid4()
        self.seed(other)
        with self.owner() as conn:
            self.add(conn, m.Supplier, supplier="private", name="Private")
            self.opening(conn)
        with self.engine.begin() as conn:
            self.invoice(conn)
            self.sale(conn, "SO-1", 1)
        self.business = other
        with self.rejected("23503") as conn:
            self.add(
                conn,
                m.PurchaseInvoice,
                invoice_ref="X",
                supplier="private",
                line_count=1,
                currency="USD",
                **audit("X"),
            )
        with self.rejected("23503") as conn:
            self.receipt(conn, "R", 1)
        with self.rejected("23503") as conn:
            self.inspect_return(conn, "RT", 1)
        with self.engine.begin() as conn:
            self.invoice(conn)
            self.assertEqual(self.rows(conn, m.InventoryMovement), [])
            self.assertEqual(
                conn.scalar(
                    select(m.Business.name).where(m.Business.business_id == other)
                ),
                "تجارت",
            )
        with self.rejected("23505") as conn:
            self.invoice(conn)

    def test_price_scale_currency_and_quantity_validation(self):
        for price in ("-0.01", "NaN", "Infinity", "1.00001", "1000000000000"):
            with self.subTest(price=price), self.rejected("23514") as conn:
                self.invoice(conn, unit_price=Decimal(price))
        for count in (0, -1):
            with self.rejected("23514") as conn:
                self.invoice(conn, packs=count)
        with self.rejected("23514") as conn:
            self.add(
                conn,
                m.Sale,
                sale_ref="A",
                warehouse="W",
                currency="usd",
                line_count=1,
                **audit("A"),
            )
        with self.engine.begin() as conn:
            self.assertEqual(self.rows(conn, m.PurchaseInvoice), [])
            self.invoice(conn, unit_price=Decimal("0.0001"))
        for damage in (-1, 6):
            with self.rejected("23514") as conn:
                self.receipt(conn, "R", 5, damage)

    def test_conversion_versions_and_billed_sku_are_immutable(self):
        with self.assertRaises(IntegrityError) as error, self.owner() as conn:
            self.add(conn, m.Packaging, sku=SKU, pack="each", factor=2)
        self.assertEqual(error.exception.orig.sqlstate, "23514")
        with self.rejected("23503") as conn:
            self.invoice(conn, INV_PK_001, factor=24)
        with self.engine.begin() as conn:
            self.invoice(conn, INV_PK_001)
        with self.owner() as conn:
            self.add(conn, m.Packaging, sku=SKU, pack="carton", factor=24)
            self.add(conn, m.SKU, sku="123", product_name="Juice", base_unit="bottle")
            self.add(conn, m.Packaging, sku="123", pack="carton", factor=12)
        with self.engine.begin() as conn:
            self.receipt(conn, "R", 2, case=INV_PK_001, factor=24)
            (line,) = self.rows(conn, m.SupplierDiscrepancy)
            self.assertEqual(
                (line.billed, line.received, line.unit_price),
                (1200, 48, Decimal(500)),
            )
        with self.rejected("23503") as conn:
            self.receipt(conn, "BAD", 1, case=INV_PK_001, sku="123")

    def test_document_must_be_complete_and_cannot_grow_after_commit(self):
        with self.rejected("23514") as conn:
            self.add(
                conn,
                m.Sale,
                sale_ref="A",
                warehouse="W",
                currency="USD",
                line_count=1,
                **audit("A"),
            )
        with self.engine.begin() as conn:
            self.assertEqual(self.rows(conn, m.Sale), [])
            self.invoice(conn)
            self.receipt(conn, "R", 1)
        with self.rejected("23514") as conn:
            self.add(
                conn,
                m.ReceiptLine,
                receipt_ref="R",
                invoice_ref="INV-104",
                invoice_line_no=1,
                line_no=2,
                sku=SKU,
                pack="each",
                factor=1,
                packs=1,
                damaged=0,
            )

    def test_idempotency_scope_conflict_and_atomic_rollback(self):
        with self.owner() as conn:
            self.opening(conn)
        with self.engine.begin() as conn:
            self.sale(conn, "O", 1)  # same key in a different operation
        for fields in ({}, {"payload_hash": "b" * 64, "units": 2}):
            with self.assertRaises(IntegrityError) as error, self.owner() as conn:
                self.opening(conn, ref="different", request_key="O", **fields)
            self.assertEqual(error.exception.orig.sqlstate, "23505")
        with self.assertRaises(IntegrityError) as error, self.owner() as conn:
            self.opening(conn, ref="extra")
            self.opening(conn, request_key="new")
        self.assertEqual(error.exception.orig.sqlstate, "23505")
        with self.engine.connect() as conn:
            self.assertEqual(len(self.rows(conn, m.InventoryMovement)), 2)
            self.assertEqual(self.rows(conn, m.StockBalance)[0].sellable, 39)

    def test_over_receipt_late_delivery_and_duplicate_closure(self):
        with self.engine.begin() as conn:
            self.invoice(conn)
            self.receipt(conn, "R", 119)
        with self.rejected("23514") as conn:
            self.receipt(conn, "R2", 2)
        with self.engine.begin() as conn:
            self.add(conn, m.DeliveryClosure, invoice_ref="INV-104", **audit("CL"))
        with self.rejected("23514") as conn:
            self.receipt(conn, "R2", 1)
        with self.rejected("23505") as conn:
            self.add(conn, m.DeliveryClosure, invoice_ref="INV-104", **audit("CL2"))
        with self.engine.connect() as conn:
            self.assertEqual(self.rows(conn, m.SupplierDiscrepancy)[0].shortage, 1)

    def test_sales_cannot_use_held_or_other_warehouse_stock_and_returns_are_bounded(
        self,
    ):
        with self.engine.begin() as conn:
            self.invoice(conn)
            self.receipt(conn, "R", 10, 4)
        with self.owner() as conn:
            self.add(conn, m.Warehouse, warehouse="W2", name="Other")
        with self.rejected("23514") as conn:
            self.sale(conn, "SO-1", 1, "W2")
        with self.rejected("23514") as conn:
            self.sale(conn, "SO-1", 7)
        with self.engine.begin() as conn:
            self.sale(conn, "SO-1", 6)
            self.inspect_return(conn, "RT", 5, 2)
        with self.rejected("23514") as conn:
            self.inspect_return(conn, "RT2", 2)
        with self.rejected("23514") as conn:
            self.inspect_return(conn, "RT3", 1, 2)
        with self.engine.connect() as conn:
            self.assertEqual(self.rows(conn, m.StockBalance)[0].sellable, 3)

    def test_multiple_lines_reconcile_independently(self):
        with self.engine.begin() as conn:
            self.add(
                conn,
                m.PurchaseInvoice,
                invoice_ref="INV-104",
                supplier="S",
                currency="USD",
                line_count=2,
                **audit("INV-104"),
            )
            for line_no in (1, 2):
                self.add(
                    conn,
                    m.InvoiceLine,
                    invoice_ref="INV-104",
                    line_no=line_no,
                    sku=SKU,
                    pack="each",
                    factor=1,
                    packs=10,
                    unit_price=Decimal(line_no),
                )
            self.receipt(conn, "R", 7, 1, invoice_line_no=2)
            self.add(conn, m.DeliveryClosure, invoice_ref="INV-104", **audit("CL"))
        with create_session_factory(self.engine)() as session:
            first, second = session.scalars(
                select(m.SupplierDiscrepancy)
                .where(m.SupplierDiscrepancy.business_id == self.business)
                .order_by(m.SupplierDiscrepancy.line_no)
            )
            self.assertEqual((first.shortage, first.amount), (10, 10))
            self.assertEqual((second.shortage, second.amount), (3, 8))

    def test_concurrent_withdrawals_wait_then_recheck(self):
        with self.owner() as conn:
            self.opening(conn, 10)
        self.assert_second_rejected(
            lambda conn: self.sale(conn, "FIRST", 6),
            lambda conn: self.sale(conn, "SECOND", 6),
        )
        with self.engine.connect() as conn:
            self.assertEqual(self.rows(conn, m.StockBalance)[0].sellable, 4)
            self.assertEqual(len(self.rows(conn, m.Sale)), 1)

    def test_concurrent_receipt_respects_closure(self):
        with self.engine.begin() as conn:
            self.invoice(conn)
        self.assert_second_rejected(
            lambda conn: self.add(
                conn, m.DeliveryClosure, invoice_ref="INV-104", **audit("CL")
            ),
            lambda conn: self.receipt(conn, "R", 2),
        )
        with self.engine.connect() as conn:
            self.assertEqual(self.rows(conn, m.SupplierDiscrepancy)[0].shortage, 120)
            self.assertEqual(self.rows(conn, m.InventoryMovement), [])

    def test_concurrent_returns_respect_sold_quantity(self):
        with self.owner() as conn:
            self.opening(conn, 10)
        with self.engine.begin() as conn:
            self.sale(conn, "SO-1", 10)
        self.assert_second_rejected(
            lambda conn: self.inspect_return(conn, "R1", 6),
            lambda conn: self.inspect_return(conn, "R2", 6),
        )
        with self.engine.connect() as conn:
            self.assertEqual(self.rows(conn, m.StockBalance)[0].sellable, 6)

    def assert_second_rejected(self, winner, contender):

        def compete():
            with self.engine.begin() as second:
                second.exec_driver_sql("SET LOCAL statement_timeout = '10s'")
                contender(second)

        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.engine.begin() as first:
                winner(first)
                pending = pool.submit(compete)
                # Observe real contention before releasing the winning transaction.
                with self.cluster.admin() as observer:
                    deadline = monotonic() + 5
                    while not observer.execute(
                        "SELECT EXISTS (SELECT FROM pg_locks WHERE locktype = 'advisory' AND NOT granted)"
                    ).fetchone()[0]:
                        if pending.done() or monotonic() > deadline:
                            self.fail("No competing advisory lock observed")
                        sleep(0.02)
            with self.assertRaises(IntegrityError) as error:
                pending.result(timeout=12)
            self.assertEqual(error.exception.orig.sqlstate, "23514")

    def test_fixed_snapshot_is_rejected(self):
        with self.rejected("25000") as conn:
            conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            self.invoice(conn)

    def test_persisted_facts_rebuild_after_restart(self):
        with self.engine.begin() as conn:
            self.invoice(conn)
            self.receipt(conn, "R", 12, 2)
        self.engine.dispose()
        self.cluster.stop()
        self.cluster.start()
        with self.cluster.admin():
            pass  # reverify the temporary data directory
        with self.engine.connect() as conn:
            (balance,) = self.rows(conn, m.StockBalance)
            self.assertEqual((balance.sellable, balance.held), (10, 2))
            self.assertEqual(
                self.rows(conn, m.SupplierDiscrepancy)[0].amount, Decimal(5)
            )
