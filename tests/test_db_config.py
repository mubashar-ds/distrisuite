import os
import subprocess
import sys
import traceback
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

import httpx
from pydantic import ValidationError
from sqlalchemy import URL

from distri.db import config
from distri.main import app


class DatabaseSettingsTests(TestCase):
    def setUp(self) -> None:
        self.path = Path(self.enterContext(TemporaryDirectory())) / "synthetic.txt"
        self.enterContext(patch.object(os, "environ", {}))
        self.inputs = {"user": "distrisuite_app", "password_file": self.path}

    def test_application_defaults_and_url(self) -> None:
        self.path.write_bytes(b"synthetic")
        url = config.DatabaseSettings(**self.inputs).build_url()
        self.assertIsInstance(url, URL)
        self.assertEqual(url.drivername, "postgresql+psycopg")
        self.assertEqual(url.username, "distrisuite_app")
        self.assertEqual(
            (url.host, url.port, url.database), ("127.0.0.1", 5433, "distrisuite")
        )
        self.assertEqual(
            url.query, {"connect_timeout": "5", "require_auth": "scram-sha-256"}
        )

    def test_environment_prefixes_are_independent(self) -> None:
        migration_path = self.path.with_name("migration.txt")
        migration_path.write_bytes(b"synthetic")
        os.environ.update(
            DISTRI_DB_USER="distrisuite_app",
            DISTRI_DB_PASSWORD_FILE=str(self.path),
            DISTRI_DB_PORT="5434",
        )
        with self.assertRaises(ValidationError):
            config.MigrationDatabaseSettings()
        os.environ.update(
            DISTRI_MIGRATION_DB_USER="distrisuite_migrator",
            DISTRI_MIGRATION_DB_PASSWORD_FILE=str(migration_path),
            DISTRI_MIGRATION_DB_HOST="localhost",
            DISTRI_MIGRATION_DB_PORT="5435",
            DISTRI_MIGRATION_DB_NAME="migration_test",
            DISTRI_MIGRATION_DB_CONNECT_TIMEOUT="12",
        )
        settings = config.DatabaseSettings()
        self.assertEqual((settings.port, settings.password_file), (5434, self.path))
        url = config.MigrationDatabaseSettings().build_url()
        self.assertEqual(url.username, "distrisuite_migrator")
        self.assertEqual(
            (url.host, url.port, url.database), ("localhost", 5435, "migration_test")
        )
        self.assertEqual(
            url.query, {"connect_timeout": "12", "require_auth": "scram-sha-256"}
        )

    def test_each_role_requires_its_own_user_and_password_file(self) -> None:
        for model, user, other in (
            (config.DatabaseSettings, "distrisuite_app", "distrisuite_migrator"),
            (
                config.MigrationDatabaseSettings,
                "distrisuite_migrator",
                "distrisuite_app",
            ),
        ):
            with self.subTest(model=model), self.assertRaises(ValidationError):
                model(password_file=self.path)
            with self.subTest(model=model), self.assertRaises(ValidationError):
                model(user=user)
            for invalid in ("postgres", other, "unknown"):
                with self.subTest(user=invalid), self.assertRaises(ValidationError):
                    model(user=invalid, password_file=self.path)
            settings = model(user=user, password_file=self.path)
            with self.subTest(model=model), self.assertRaises(ValidationError):
                settings.user = "postgres"

    def test_no_password_or_connection_string_fallback(self) -> None:
        os.environ.update(
            PGPASSWORD="synthetic",
            PGHOST="ignored",
            DATABASE_URL="postgresql://example:synthetic@ignored/test",
            DISTRI_DB_PASSWORD="synthetic",
            DISTRI_DB_USER="distrisuite_app",
        )
        with self.assertRaises(ValidationError):
            config.DatabaseSettings()
        self.assertEqual(
            config.DatabaseSettings(password_file=self.path).host, "127.0.0.1"
        )
        for field in ("password", "database_url"):
            with self.subTest(field=field), self.assertRaises(ValidationError) as error:
                config.DatabaseSettings(**self.inputs, **{field: "synthetic-secret"})
            self.assertNotIn("synthetic-secret", str(error.exception))

    def test_invalid_connection_fields(self) -> None:
        invalid_names = (
            "",
            " ",
            " test",
            "test ",
            "a\nb",
            "a\x00b",
            "a\x7fb",
            "host=x",
            "postgresql://x",
        )
        for field, values in {
            "host": invalid_names,
            "name": invalid_names,
            "port": (0, 65536, True, False, 1.0, "invalid"),
            "connect_timeout": (0, 61, True, False, 1.0, "invalid"),
            "password_file": ("", "  "),
        }.items():
            for value in values:
                with (
                    self.subTest(field=field, value=value),
                    self.assertRaises(ValidationError),
                ):
                    config.DatabaseSettings(**(self.inputs | {field: value}))

    def test_integer_boundaries(self) -> None:
        for port, timeout in ((1, 1), (65535, 60)):
            settings = config.DatabaseSettings(
                **self.inputs, port=port, connect_timeout=timeout
            )
            self.assertEqual((settings.port, settings.connect_timeout), (port, timeout))

    def test_import_and_construction_defer_password_access(self) -> None:
        with patch.object(Path, "read_bytes", side_effect=AssertionError):
            run_path(config.__file__)
            config.DatabaseSettings(**self.inputs)
            config.MigrationDatabaseSettings(
                user="distrisuite_migrator", password_file=self.path
            )

    def test_missing_directory_and_unreadable_file_errors_are_safe(self) -> None:
        for path in (self.path, self.path.parent):
            with self.subTest(path=path.name), self.assertRaises(ValueError) as error:
                config.DatabaseSettings(
                    user="distrisuite_app", password_file=path
                ).build_url()
            self.assertNotIn(str(path), str(error.exception))
        with (
            patch.object(
                Path, "read_bytes", side_effect=PermissionError("private detail")
            ),
            self.assertRaises(ValueError) as error,
        ):
            config.DatabaseSettings(**self.inputs).build_url()
        self.assertNotIn(
            "private detail", "".join(traceback.format_exception(error.exception))
        )

    def test_invalid_password_contents_are_rejected_safely(self) -> None:
        settings = config.DatabaseSettings(**self.inputs)
        for data in (
            b"",
            b" \t\n",
            b"\xff",
            b"\xef\xbb\xbfprivate",
            b"private\x00",
            b"private\r",
            b"private\rtext",
            b"private\ntext",
            b"private\n\r\n",
        ):
            self.path.write_bytes(data)
            with self.subTest(data=data), self.assertRaises(ValueError) as error:
                settings.build_url()
            self.assertNotIn("private", str(error.exception))

    def test_password_preserves_special_characters_and_is_masked(self) -> None:
        settings = config.DatabaseSettings(**self.inputs)
        password = "  synthetic-@:/?#%+\u00e9\t "
        for ending in (b"", b"\n", b"\r\n"):
            self.path.write_bytes(password.encode("utf-8") + ending)
            url = settings.build_url()
            self.assertEqual(url.password, password)
            for obj in (settings, url):
                self.assertNotIn("synthetic-", str(obj))
                self.assertNotIn("synthetic-", repr(obj))


class DatabaseIndependenceTests(IsolatedAsyncioTestCase):
    def test_fresh_api_import_with_invalid_database_configuration(self) -> None:
        env = {"DISTRI_DB_PORT": "invalid", "DISTRI_MIGRATION_DB_PORT": "invalid"}
        if os.name == "nt":
            env["SystemRoot"] = os.environ["SystemRoot"]
        code = (
            "from distri.main import app\n"
            "assert any(route.path == '/health/live' for route in app.routes)"
        )
        subprocess.run(
            [sys.executable, "-B", "-W", "error", "-c", code],
            cwd=Path(__file__).resolve().parents[1],
            env=env,
            check=True,
            timeout=15,
        )

    async def test_liveness_with_invalid_database_configuration(self) -> None:
        with patch.object(os, "environ", {"DISTRI_DB_PORT": "invalid"}):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                trust_env=False,
            ) as client:
                response = await client.get("/health/live")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
