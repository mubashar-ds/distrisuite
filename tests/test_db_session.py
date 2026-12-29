import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import psycopg
from sqlalchemy import (
    URL,
    CheckConstraint,
    Column,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    Table,
    UniqueConstraint,
    create_engine,
    text,
)
from sqlalchemy.pool import QueuePool

from distri.db.base import Base
from distri.db.config import DatabaseSettings, MigrationDatabaseSettings
from distri.db.session import create_app_engine, create_session_factory


class MetadataTests(TestCase):
    def test_constraint_and_index_names_on_isolated_metadata(self) -> None:
        before = set(Base.metadata.tables)
        metadata = MetaData(naming_convention=Base.metadata.naming_convention)
        table = Table(
            "sample",
            metadata,
            Column("a", Integer, primary_key=True),
            Column("b", Integer, primary_key=True),
            ForeignKeyConstraint(["a", "b"], ["parent.x", "parent.y"]),
            UniqueConstraint("a", "b"),
            CheckConstraint("b > 0", name="positive_b"),
            Index(None, "a", "b"),
        )
        self.assertEqual(
            {constraint.name for constraint in table.constraints},
            {
                "pk_sample",
                "fk_sample_a_b_parent",
                "uq_sample_a_b",
                "ck_sample_positive_b",
            },
        )
        self.assertEqual({index.name for index in table.indexes}, {"ix_sample_a_b"})
        self.assertEqual(set(Base.metadata.tables), before)


class AppEngineTests(TestCase):
    def setUp(self) -> None:
        self.path = Path(self.enterContext(TemporaryDirectory())) / "synthetic.txt"
        self.enterContext(patch.object(os, "environ", {}))
        self.connect = self.enterContext(
            patch.object(
                psycopg, "connect", side_effect=AssertionError("Unexpected connection")
            )
        )

    def test_engine_and_independent_sessions_are_lazy(self) -> None:
        self.path.write_bytes(b"synthetic-@:/?#")
        settings = DatabaseSettings(
            user="distrisuite_app", password_file=self.path, connect_timeout=8
        )
        with patch("distri.db.session.create_engine", wraps=create_engine) as create:
            engine = create_app_engine(settings)
        self.addCleanup(engine.dispose)

        self.assertIsInstance(create.call_args.args[0], URL)
        self.assertEqual((engine.name, engine.driver), ("postgresql", "psycopg"))
        self.assertEqual(engine.url, settings.build_url())
        self.assertEqual(engine.url.query["connect_timeout"], "8")
        self.assertNotIn("synthetic-", str(engine.url))
        self.assertNotIn("synthetic-", repr(engine.url))
        self.assertTrue(engine.hide_parameters)
        self.assertFalse(engine.echo)
        self.assertIsInstance(engine.pool, QueuePool)
        self.assertEqual(engine.pool.size(), 5)
        self.assertEqual(engine.pool.timeout(), 10)
        self.assertEqual(create.call_args.kwargs["max_overflow"], 5)
        self.assertIs(create.call_args.kwargs["pool_pre_ping"], True)

        factory = create_session_factory(engine)
        with factory() as first, factory() as second:
            self.assertIsNot(first, second)
            self.assertIs(first.get_bind(), engine)
            self.assertIs(second.get_bind(), engine)
        self.connect.assert_not_called()

    def test_both_roles_require_scram_in_driver_arguments(self) -> None:
        self.path.write_bytes(b"synthetic")
        os.environ["PGREQUIREAUTH"] = "none"
        for model, user in (
            (DatabaseSettings, "distrisuite_app"),
            (MigrationDatabaseSettings, "distrisuite_migrator"),
        ):
            with self.subTest(user=user):
                url = model(user=user, password_file=self.path).build_url()
                engine = create_engine(url)
                self.addCleanup(engine.dispose)
                _, params = engine.dialect.create_connect_args(url)
                self.assertEqual(params.get("require_auth"), "scram-sha-256")
        self.connect.assert_not_called()

    def test_rejects_wrong_settings_before_password_access(self) -> None:
        migration = MigrationDatabaseSettings(
            user="distrisuite_migrator", password_file=self.path
        )
        with (
            patch.object(Path, "read_bytes", side_effect=AssertionError),
            patch("distri.db.session.create_engine", side_effect=AssertionError),
        ):
            for invalid in (migration, None, "synthetic-secret"):
                with (
                    self.subTest(kind=type(invalid)),
                    self.assertRaises(TypeError) as error,
                ):
                    create_app_engine(invalid)
                self.assertNotIn("synthetic-secret", str(error.exception))

            settings = DatabaseSettings(user="distrisuite_app", password_file=self.path)
            # Pydantic's model_copy updates bypass validation, even on frozen settings.
            with self.assertRaises(ValueError):
                create_app_engine(settings.model_copy(update={"user": "postgres"}))


class TransactionTests(TestCase):
    def setUp(self) -> None:
        engine = create_engine("sqlite:///:memory:")
        self.addCleanup(engine.dispose)
        self.factory = create_session_factory(engine)
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE sample (id INTEGER PRIMARY KEY)"))

    def test_commit_then_rollback_releases_connections(self) -> None:
        insert = text("INSERT INTO sample (id) VALUES (:id)")
        select = text("SELECT id FROM sample ORDER BY id")
        with self.factory.begin() as writer:
            writer.execute(insert, {"id": 1})
            committed = writer.connection()
        self.assertTrue(committed.closed)
        with self.factory() as reader:
            self.assertEqual(reader.scalars(select).all(), [1])

        failure = RuntimeError("Synthetic transaction failure")
        with self.assertRaises(RuntimeError) as error, self.factory.begin() as writer:
            writer.execute(insert, {"id": 2})
            rolled_back = writer.connection()
            raise failure
        self.assertIs(error.exception, failure)
        self.assertTrue(rolled_back.closed)
        with self.factory() as reader:
            self.assertEqual(reader.scalars(select).all(), [1])
