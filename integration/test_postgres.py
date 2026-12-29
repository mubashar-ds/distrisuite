"""Opt-in tests. Only a new, test-owned PostgreSQL cluster is supported."""

import asyncio
import os
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from secrets import token_hex
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import httpx
import psycopg
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError, ProgrammingError

from distri.db.config import DatabaseSettings, MigrationDatabaseSettings
from distri.db.readiness import database_ready
from distri.db.session import create_app_engine, create_session_factory
from distri.main import app
from scripts import provision_local_db as db

BIN = os.getenv("DISTRI_TEST_PG_BIN")
HOST = "127.0.0.1"


class Cluster:
    def __init__(self, root: Path):
        self.root = root
        self.data = root / "data"
        self.admin_file = root / "postgres_password.txt"
        self.admin_file.write_text(token_hex(32), encoding="ascii")
        self.admin_file.chmod(0o600)
        with socket.socket() as sock:
            sock.bind((HOST, 0))
            self.port = sock.getsockname()[1]
        if self.port in (5432, 5433):
            raise RuntimeError("Refusing a development port")

    def run(self, tool: str, *args: str):
        executable = Path(BIN).resolve(strict=True) / tool
        subprocess.run(
            [str(executable), "-D", str(self.data), *args],
            cwd=self.root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            check=True,
            timeout=45,
        )

    def start(self):
        self.run(
            "pg_ctl",
            "-w",
            "-t",
            "30",
            "-l",
            str(self.root / "server.log"),
            "-o",
            f"-h {HOST} -p {self.port}" + (" -k ''" if os.name != "nt" else ""),
            "start",
        )

    def stop(self):
        self.run("pg_ctl", "-w", "-t", "30", "-m", "fast", "stop")

    @contextmanager
    def admin(self, database="distrisuite"):
        with psycopg.connect(
            host=HOST,
            hostaddr=HOST,
            port=self.port,
            user="postgres",
            dbname=database,
            password=self.admin_file.read_text(encoding="ascii"),
            require_auth="scram-sha-256",
            connect_timeout=3,
            autocommit=True,
        ) as conn:
            actual = conn.execute("SHOW data_directory").fetchone()[0]
            if not self.data.samefile(actual):
                raise RuntimeError("Refusing an unrelated database cluster")
            yield conn

    def initialize(self):
        self.run(
            "initdb",
            "-U",
            "postgres",
            "-A",
            "scram-sha-256",
            "--no-locale",
            "-E",
            "UTF8",
            f"--pwfile={self.admin_file}",
        )
        self.start()
        with self.admin("postgres") as conn:
            conn.execute("CREATE DATABASE distrisuite")
        with self.admin() as conn:
            cluster = conn.execute(db.CLUSTER_SQL).fetchone()[0]
            for apply, expected in [
                (False, "ABSENT"),
                (True, "ROLES_DISABLED"),
                (True, "ROLES_DISABLED"),
            ]:
                conn.execute(db.bootstrap_sql(expected_cluster=cluster, apply=apply))
                if conn.execute(db.STATE_SQL).fetchone() != (expected,):
                    raise RuntimeError("Unexpected bootstrap state")
            for apply in (False, True):
                with conn.transaction(force_rollback=not apply):
                    passwords = db.ensure_passwords(self.root, rehearse=not apply)
                    db.assign_logins(conn, passwords)
                state = "ROLES_ENABLED" if apply else "ROLES_DISABLED"
                if conn.execute(db.STATE_SQL).fetchone() != (state,):
                    raise RuntimeError("Unexpected activation state")
        for prefix, role in zip(
            ("DISTRI_DB_", "DISTRI_MIGRATION_DB_"), db.ROLES, strict=True
        ):
            os.environ.update(
                {
                    prefix + "HOST": HOST,
                    prefix + "PORT": str(self.port),
                    prefix + "NAME": "distrisuite",
                    prefix + "USER": role,
                    prefix + "PASSWORD_FILE": str(self.root / f"{role}_password.txt"),
                }
            )


@skipUnless(BIN, "Set DISTRI_TEST_PG_BIN to a trusted PostgreSQL 18 bin directory")
class DisposablePostgres(TestCase):
    @classmethod
    def setUpClass(cls):
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(("PG", "DISTRI_"))
        }
        cls.enterClassContext(patch.dict(os.environ, env, clear=True))
        # If shutdown fails, retain the directory rather than deleting live data.
        cls.temp = TemporaryDirectory(delete=False)
        cls.addClassCleanup(cls.clean_directory)
        root = Path(cls.temp.name).resolve()
        cls.cluster = Cluster(root)
        cls.cluster.initialize()

    @classmethod
    def clean_directory(cls):
        if (Path(cls.temp.name) / "data/postmaster.pid").exists():
            cls.cluster.stop()
        cls.temp.cleanup()


class PostgreSQLTests(DisposablePostgres):
    def test_restricted_scram_authentication(self):
        for settings in (DatabaseSettings(), MigrationDatabaseSettings()):
            with self.subTest(user=settings.user):
                engine = create_engine(settings.build_url())
                self.addCleanup(engine.dispose)
                with engine.connect() as conn:
                    self.assertEqual(
                        conn.exec_driver_sql("SELECT session_user, current_user").one(),
                        (settings.user, settings.user),
                    )
                with self.assertRaises(psycopg.OperationalError):
                    psycopg.connect(
                        host=HOST,
                        port=self.cluster.port,
                        dbname=settings.name,
                        user=settings.user,
                        password=token_hex(32),
                        require_auth="scram-sha-256",
                        connect_timeout=3,
                    )

    def test_application_commit_and_rollback(self):
        with self.cluster.admin() as conn:
            conn.execute("SET ROLE distrisuite_owner")
            conn.execute("CREATE TABLE distri.tx_probe (id integer PRIMARY KEY)")
            conn.execute("GRANT INSERT, SELECT ON distri.tx_probe TO distrisuite_app")
        engine = create_app_engine(DatabaseSettings())
        self.addCleanup(engine.dispose)
        factory = create_session_factory(engine)
        with factory.begin() as session:
            session.execute(text("INSERT INTO distri.tx_probe VALUES (1)"))
        with self.assertRaisesRegex(RuntimeError, "abort"), factory.begin() as session:
            session.execute(text("INSERT INTO distri.tx_probe VALUES (2)"))
            raise RuntimeError("abort")
        with factory() as session:
            self.assertEqual(
                session.scalars(text("SELECT id FROM distri.tx_probe")).all(), [1]
            )

    def test_application_cannot_elevate_or_create(self):
        engine = create_app_engine(DatabaseSettings())
        self.addCleanup(engine.dispose)
        for sql in (
            "SET ROLE distrisuite_owner",
            "CREATE TABLE distri.blocked (id int)",
            "CREATE TEMP TABLE blocked (id int)",
            "CREATE SCHEMA blocked",
        ):
            with (
                self.subTest(statement=sql),
                self.assertRaises(ProgrammingError) as error,
                engine.begin() as conn,
            ):
                conn.exec_driver_sql(sql)
            self.assertEqual(error.exception.orig.sqlstate, "42501")

    def test_migrator_switch_is_transaction_local(self):
        engine = create_engine(MigrationDatabaseSettings().build_url())
        self.addCleanup(engine.dispose)
        with engine.connect() as conn:
            with self.assertRaises(ProgrammingError) as error, conn.begin():
                conn.exec_driver_sql("CREATE TABLE distri.blocked (id int)")
            self.assertEqual(error.exception.orig.sqlstate, "42501")
            with conn.begin():
                conn.exec_driver_sql("SET LOCAL ROLE distrisuite_owner")
                self.assertEqual(
                    conn.exec_driver_sql("SELECT current_user").scalar_one(),
                    "distrisuite_owner",
                )
            self.assertEqual(
                conn.exec_driver_sql("SELECT current_user").scalar_one(),
                "distrisuite_migrator",
            )

    def test_alembic_isolates_metadata_and_creates_as_owner(self):
        self.enterContext(patch.object(sys, "path", sys.path.copy()))
        root = self.cluster.root
        (root / "migrations/versions").mkdir(parents=True)
        for name in ("alembic.ini", "migrations/env.py", "migrations/script.py.mako"):
            copyfile(db.ROOT / name, root / name)
        config = Config(root / "alembic.ini")
        ScriptDirectory.from_config(config).generate_revision(
            "a001",
            "Synthetic probe",
            upgrades='op.create_table("migration_probe", sa.Column("id", sa.Integer()))',
        )
        command.upgrade(config, "head")
        command.upgrade(config, "head")
        with self.cluster.admin() as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT schemaname, tablename, tableowner FROM pg_tables "
                    "WHERE tablename IN ('migration_probe','alembic_version') ORDER BY schemaname"
                ).fetchall(),
                [
                    ("distri", "migration_probe", "distrisuite_owner"),
                    ("distri_meta", "alembic_version", "distrisuite_owner"),
                ],
            )
            self.assertEqual(
                conn.execute(
                    "SELECT version_num FROM distri_meta.alembic_version"
                ).fetchall(),
                [("a001",)],
            )
        engine = create_app_engine(DatabaseSettings())
        self.addCleanup(engine.dispose)
        for table in ("distri_meta.alembic_version", "distri.migration_probe"):
            with self.assertRaises(ProgrammingError) as error, engine.connect() as conn:
                conn.exec_driver_sql(f"SELECT * FROM {table}")
            self.assertEqual(error.exception.orig.sqlstate, "42501")

    def test_default_grant_drift_is_rejected(self):
        with self.cluster.admin() as conn, conn.transaction(force_rollback=True):
            conn.execute(
                "ALTER DEFAULT PRIVILEGES FOR ROLE distrisuite_owner IN SCHEMA distri "
                "GRANT ALL ON TABLES TO distrisuite_app"
            )
            self.assertEqual(conn.execute(db.STATE_SQL).fetchone(), ("GRANT_DRIFT",))

    def test_state_rejects_role_membership_schema_and_database_drift(self):
        cases = (
            ("ALTER ROLE distrisuite_app CREATEDB", "ROLE_DRIFT"),
            ("GRANT distrisuite_owner TO distrisuite_app", "MEMBERSHIP_DRIFT"),
            ("GRANT USAGE ON SCHEMA distri_meta TO PUBLIC", "SCHEMA_DRIFT"),
            ("GRANT TEMP ON DATABASE distrisuite TO PUBLIC", "GRANT_DRIFT"),
            ("ALTER ROLE distrisuite_app NOLOGIN PASSWORD NULL", "PARTIAL"),
        )
        with self.cluster.admin() as conn:
            for sql, state in cases:
                with self.subTest(state=state), conn.transaction(force_rollback=True):
                    conn.execute(sql)
                    self.assertEqual(conn.execute(db.STATE_SQL).fetchone(), (state,))
                self.assertEqual(
                    conn.execute(db.STATE_SQL).fetchone(), ("ROLES_ENABLED",)
                )

    def test_bootstrap_refuses_a_cluster_mismatch_and_active_roles(self):
        with self.cluster.admin() as conn:
            cluster = conn.execute(db.CLUSTER_SQL).fetchone()[0]
            for identifier, reason in (
                ("0", "Cluster mismatch"),
                (cluster, "Refusing bootstrap"),
            ):
                with (
                    self.subTest(reason=reason),
                    self.assertRaisesRegex(psycopg.errors.RaiseException, reason),
                ):
                    conn.execute(
                        db.bootstrap_sql(expected_cluster=identifier, apply=True)
                    )
                conn.execute("ROLLBACK")
                self.assertEqual(
                    conn.execute(db.STATE_SQL).fetchone(), ("ROLES_ENABLED",)
                )

    def test_probe_statement_timeout_and_recovery(self):
        # Substitute only the statement. PostgreSQL must cancel the real query.
        slow = text("SELECT pg_catalog.pg_sleep(5)")
        with (
            patch("distri.db.readiness._PROBE", slow),
            self.assertRaises(OperationalError) as error,
        ):
            database_ready()
        self.assertEqual(error.exception.orig.sqlstate, "57014")
        self.assertTrue(database_ready())

    def test_readiness_outage_and_recovery(self):
        async def check(expected):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                trust_env=False,
            ) as client:
                self.assertEqual((await client.get("/health/live")).status_code, 200)
                self.assertEqual(
                    (await client.get("/health/ready")).status_code, expected
                )

        with patch.dict(
            os.environ,
            {
                "DISTRI_DB_PASSWORD_FILE": os.environ[
                    "DISTRI_MIGRATION_DB_PASSWORD_FILE"
                ]
            },
        ):
            asyncio.run(check(503))
        asyncio.run(check(200))
        self.cluster.stop()
        try:
            asyncio.run(check(503))
        finally:
            self.cluster.start()
        asyncio.run(check(200))
