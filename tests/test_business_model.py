"""Offline acceptance against the existing replay rules and PostgreSQL DDL."""

import sys
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import ForeignKeyConstraint

from distri import sample
from distri.db.base import Base
from distri.db.models import InventoryMovement, StockBalance, SupplierDiscrepancy
from distri.receiving import replay
from distri.scenarios import INV_104, INV_PK_001


class ScenarioTests(TestCase):
    def test_existing_invoice_preserves_all_six_states(self):
        case = INV_104
        self.assertEqual((case.ref, case.currency), ("INV-104", "USD"))
        self.assertEqual(len(case.events), 5)
        for step in range(6):
            result = replay(
                list(case.events[:step]), billed=case.billed, opening=case.opening
            )
            self.assertEqual(result, sample.snapshot(step))
        self.assertEqual(
            (result.sellable, result.held, result.sellable + result.held), (84, 5, 89)
        )
        self.assertEqual((result.short, result.inbound_damage), (4, 4))
        self.assertEqual(
            (result.short + result.inbound_damage) * case.unit_price, Decimal("20.00")
        )

    def test_cartons_convert_before_damage_and_shortage_valuation(self):
        case = INV_PK_001
        self.assertEqual(
            (case.ref, case.currency, case.billed), ("INV-PK-001", "PKR", 1200)
        )
        result = replay(list(case.events), billed=case.billed, opening=case.opening)
        self.assertEqual(
            (result.received, result.sellable, result.held), (1176, 1160, 16)
        )
        self.assertEqual((result.short, result.inbound_damage), (24, 16))
        self.assertEqual(
            (result.short + result.inbound_damage) * case.unit_price, Decimal(20000)
        )


class BusinessSchemaTests(TestCase):
    def test_every_table_and_foreign_key_is_scoped(self):
        self.assertEqual(len(Base.metadata.tables), 14)
        for table in Base.metadata.sorted_tables:
            self.assertEqual(table.schema, "distri")
            self.assertEqual(table.primary_key.columns.keys()[0], "business_id")
            for item in [*table.constraints, *table.indexes]:
                self.assertTrue(item.name, table.name)
                self.assertLessEqual(len(item.name), 63, item.name)
                if isinstance(item, ForeignKeyConstraint):
                    self.assertEqual(item.elements[0].parent.name, "business_id")
                    self.assertEqual(item.elements[0].column.name, "business_id")

    def test_revision_and_offline_sql(self):
        self.enterContext(patch.object(sys, "path", sys.path.copy()))
        config = Config(
            Path(__file__).resolve().parents[1] / "alembic.ini",
            output_buffer=StringIO(),
        )
        scripts = ScriptDirectory.from_config(config)
        self.assertEqual(scripts.get_heads(), ["b002"])
        self.assertEqual(scripts.get_revision("b002").down_revision, "b001")
        self.assertIsNone(scripts.get_revision("b001").down_revision)
        with patch("sqlalchemy.create_engine", side_effect=AssertionError):
            command.upgrade(config, "head", sql=True)
        sql = " ".join(config.output_buffer.getvalue().lower().split())
        self.assertIn("create table distri_meta.alembic_version", sql)
        self.assertLess(
            sql.index("set local role distrisuite_owner"),
            sql.index("create table distri."),
        )
        for table in Base.metadata.sorted_tables:
            self.assertIn(f"create table {table.fullname} (", sql)
        for model in (InventoryMovement, StockBalance, SupplierDiscrepancy):
            name = model.__table__.fullname
            self.assertNotIn(name, Base.metadata.tables)
            self.assertIn(f"create view {name} ", sql)
        for forbidden in (
            "alter default privileges",
            "all tables",
            "grant all",
            "create schema",
            "password",
        ):
            self.assertNotIn(forbidden, sql)
