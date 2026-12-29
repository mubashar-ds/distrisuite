import os
import sys
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from runpy import run_path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import URL
from sqlalchemy.pool import NullPool

from distri.db.base import Base
from distri.db.config import MigrationDatabaseSettings

ROOT = Path(__file__).resolve().parents[1]


class MigrationScriptTests(TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(sys, "path", sys.path.copy()))
        self.enterContext(
            patch.object(os, "environ", {"DISTRI_MIGRATION_DB_PORT": "invalid"})
        )
        self.enterContext(
            patch("distri.db.config.DatabaseSettings", side_effect=AssertionError)
        )
        self.enterContext(
            patch(
                "distri.db.config.MigrationDatabaseSettings", side_effect=AssertionError
            )
        )
        self.enterContext(patch("sqlalchemy.create_engine", side_effect=AssertionError))
        self.enterContext(patch("psycopg.connect", side_effect=AssertionError))

    def test_project_configuration_and_history_from_another_directory(self) -> None:
        with chdir(self.root):
            config = Config(ROOT / "alembic.ini")
            self.assertIsNone(config.get_main_option("sqlalchemy.url"))
            scripts = ScriptDirectory.from_config(config)
            self.assertEqual(Path(scripts.dir).resolve(), ROOT / "migrations")
            self.assertEqual(Path(sys.path[0]).resolve(), ROOT)
            self.assertLessEqual(len(scripts.get_heads()), 1)

    def temporary_config(self) -> Config:
        (self.root / "migrations/versions").mkdir(parents=True)
        for name in ("alembic.ini", "migrations/env.py", "migrations/script.py.mako"):
            copyfile(ROOT / name, self.root / name)
        self.enterContext(redirect_stdout(StringIO()))
        config = Config(self.root / "alembic.ini", output_buffer=StringIO())
        scripts = ScriptDirectory.from_config(config)
        self.assertEqual(
            Path(scripts.versions).resolve(), self.root / "migrations/versions"
        )
        return config

    def test_two_generated_revisions_form_one_chain(self) -> None:
        config = self.temporary_config()
        scripts = ScriptDirectory.from_config(config)
        self.assertEqual(scripts.get_heads(), [])
        first = command.revision(config, message="Initial sample", rev_id="a001")
        self.assertEqual(first.revision, "a001")
        self.assertIsNone(first.down_revision)
        self.assertTrue(callable(first.module.upgrade))
        self.assertTrue(callable(first.module.downgrade))

        second = command.revision(config, message="Next sample", rev_id="a002")
        self.assertEqual(second.down_revision, first.revision)
        self.assertEqual(ScriptDirectory.from_config(config).get_heads(), ["a002"])

    def test_offline_sql_uses_postgresql_without_settings_or_passwords(self) -> None:
        config = self.temporary_config()
        ScriptDirectory.from_config(config).generate_revision(
            "b001",
            "Create sample",
            imports="from sqlalchemy import Integer",
            upgrades='op.create_table("sample", sa.Column("id", Integer(), primary_key=True))',
            downgrades='op.drop_table("sample")',
        )
        with patch.object(Path, "read_bytes", side_effect=AssertionError):
            command.upgrade(config, "head", sql=True)
        sql = " ".join(config.output_buffer.getvalue().upper().split())
        self.assertIn("CREATE TABLE SAMPLE", sql)
        self.assertIn("ID SERIAL", sql)
        self.assertIn("PK_SAMPLE", sql)
        self.assertLess(
            sql.index("BEGIN;"), sql.index("SET LOCAL ROLE DISTRISUITE_OWNER")
        )
        self.assertLess(
            sql.index("SET LOCAL SEARCH_PATH = DISTRI;"),
            sql.index("CREATE TABLE SAMPLE"),
        )
        self.assertIn("CREATE TABLE DISTRI_META.ALEMBIC_VERSION", sql)
        self.assertIn("INSERT INTO DISTRI_META.ALEMBIC_VERSION", sql)


class OnlineMigrationTests(TestCase):
    def setUp(self) -> None:
        path = Path(self.enterContext(TemporaryDirectory())) / "synthetic.txt"
        path.write_bytes(b"synthetic-%@:/")
        env = {
            "DISTRI_MIGRATION_DB_USER": "distrisuite_migrator",
            "DISTRI_MIGRATION_DB_PASSWORD_FILE": str(path),
        }
        self.enterContext(patch.object(os, "environ", env))
        self.enterContext(patch("psycopg.connect", side_effect=AssertionError))
        self.enterContext(
            patch("distri.db.config.DatabaseSettings", side_effect=AssertionError)
        )
        self.settings = self.enterContext(
            patch(
                "distri.db.config.MigrationDatabaseSettings",
                wraps=MigrationDatabaseSettings,
            )
        )
        self.context = self.enterContext(patch("alembic.context"))
        self.context.is_offline_mode.return_value = False
        self.create = self.enterContext(patch("sqlalchemy.create_engine"))
        self.engine = self.create.return_value

    def test_online_migration_uses_dedicated_engine_and_transaction(self) -> None:
        include_name = run_path(ROOT / "migrations/env.py")["include_name"]
        self.assertTrue(include_name("distri", "schema", {}))
        self.assertTrue(include_name("sku", "table", {"schema_name": "distri"}))
        for schema in (None, "public", "distri_meta", "unrelated"):
            self.assertFalse(include_name(schema, "schema", {}))
        self.settings.assert_called_once_with()
        url = self.create.call_args.args[0]
        self.assertIsInstance(url, URL)
        self.assertEqual(url.username, "distrisuite_migrator")
        self.create.assert_called_once_with(
            url, poolclass=NullPool, hide_parameters=True, echo=False
        )
        connection = self.engine.connect.return_value
        connection.__enter__.assert_called_once_with()
        self.context.assert_has_calls(
            [
                call.configure(
                    connection=connection.__enter__.return_value,
                    target_metadata=Base.metadata,
                    include_schemas=True,
                    include_name=include_name,
                    version_table_schema="distri_meta",
                ),
                call.begin_transaction(),
                call.begin_transaction().__enter__(),
                call.execute("SET LOCAL ROLE distrisuite_owner"),
                call.execute("SET LOCAL search_path = distri"),
                call.run_migrations(),
                call.begin_transaction().__exit__(None, None, None),
            ]
        )
        connection.__exit__.assert_called_once_with(None, None, None)
        self.engine.dispose.assert_called_once_with()

    def test_owner_switch_failure_prevents_migration_and_disposes_engine(self) -> None:
        self.context.execute.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            run_path(ROOT / "migrations/env.py")
        self.context.run_migrations.assert_not_called()
        self.context.begin_transaction.return_value.__exit__.assert_called_once()
        self.engine.connect.return_value.__exit__.assert_called_once()
        self.engine.dispose.assert_called_once_with()

    def test_connection_failure_propagates_and_disposes_engine(self) -> None:
        failure = RuntimeError("Synthetic connection failure")
        self.engine.connect.side_effect = failure
        with self.assertRaises(RuntimeError) as error:
            run_path(ROOT / "migrations/env.py")
        self.assertIs(error.exception, failure)
        self.context.run_migrations.assert_not_called()
        self.engine.dispose.assert_called_once_with()

    def test_migration_failure_propagates_and_disposes_engine(self) -> None:
        failure = RuntimeError("Synthetic migration failure")
        self.context.run_migrations.side_effect = failure
        with self.assertRaises(RuntimeError) as error:
            run_path(ROOT / "migrations/env.py")
        self.assertIs(error.exception, failure)
        self.context.begin_transaction.return_value.__exit__.assert_called_once()
        self.engine.connect.return_value.__exit__.assert_called_once()
        self.engine.dispose.assert_called_once_with()
