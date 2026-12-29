import asyncio
import os
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx
from sqlalchemy.pool import NullPool

from distri.main import app


class ReadinessTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                trust_env=False,
            )
        )
        self.secret = Path(self.enterContext(TemporaryDirectory())) / "private.txt"
        self.secret.write_bytes(b"synthetic-private")
        self.enterContext(
            patch.object(
                os,
                "environ",
                {
                    "DISTRI_DB_USER": "distrisuite_app",
                    "DISTRI_DB_PASSWORD_FILE": str(self.secret),
                    "DISTRI_DB_CONNECT_TIMEOUT": "60",
                },
            )
        )
        self.create = self.enterContext(patch("distri.db.readiness.create_engine"))
        self.engine = self.create.return_value
        self.connection = self.engine.connect.return_value
        self.query = self.connection.__enter__.return_value.execute
        self.query.return_value.one.return_value = (
            "distrisuite",
            "distrisuite_app",
            "distrisuite_app",
            True,
        )

    async def assert_probe(self, ready: bool) -> None:
        response = await self.client.get("/health/ready")
        self.assertEqual(response.status_code, 200 if ready else 503)
        self.assertEqual(
            response.json(), {"status": "ready" if ready else "unavailable"}
        )
        self.assertNotIn("private", str(response.headers))
        self.assertEqual(response.headers["cache-control"], "no-store")

    async def test_busy_probe_budget_fails_without_opening_an_engine(self) -> None:
        budget = threading.BoundedSemaphore(1)
        with patch("distri.db.readiness._slots", budget):
            with budget:
                await self.assert_probe(False)
                self.create.assert_not_called()
            await self.assert_probe(True)

    async def test_success_uses_restricted_role_and_bounded_timeouts(self) -> None:
        await self.assert_probe(True)
        url = self.create.call_args.args[0]
        self.assertEqual(url.username, "distrisuite_app")
        self.assertEqual(url.query["require_auth"], "scram-sha-256")
        self.assertEqual(url.query["connect_timeout"], "2")
        self.assertEqual(url.query["options"], "-c statement_timeout=1000")
        self.assertIs(self.create.call_args.kwargs["poolclass"], NullPool)
        self.assertTrue(self.create.call_args.kwargs["hide_parameters"])
        self.assertIn("has_schema_privilege", str(self.query.call_args.args[0]))
        self.connection.__exit__.assert_called_once()
        self.engine.dispose.assert_called_once()

    async def test_invalid_settings_and_denied_file_fail_before_engine_creation(
        self,
    ) -> None:
        for key, value in (
            ("USER", "postgres"),
            ("PORT", "invalid"),
            ("PASSWORD_FILE", ""),
        ):
            with (
                self.subTest(key=key),
                patch.dict(os.environ, {"DISTRI_DB_" + key: value}),
            ):
                await self.assert_probe(False)
        with patch.object(Path, "read_bytes", side_effect=PermissionError("private")):
            await self.assert_probe(False)
        self.secret.write_bytes(b"")
        await self.assert_probe(False)
        self.secret.unlink()
        await self.assert_probe(False)
        self.create.assert_not_called()
        self.secret.write_bytes(b"recovered")
        await self.assert_probe(True)

    async def test_connection_failure_and_recovery_reload_the_password(self) -> None:
        self.engine.connect.side_effect = TimeoutError("private")
        await self.assert_probe(False)
        self.engine.dispose.assert_called_once()
        self.query.assert_not_called()
        self.secret.write_bytes(b"replacement")
        self.engine.connect.side_effect = None
        await self.assert_probe(True)
        self.assertEqual(self.create.call_args.args[0].password, "replacement")
        self.assertEqual(self.engine.dispose.call_count, 2)

    async def test_failure_during_creation_query_or_cleanup_is_generic(self) -> None:
        for operation in (self.create, self.query, self.engine.dispose):
            with self.subTest(operation=operation._mock_name):
                operation.side_effect = RuntimeError("synthetic-private")
                await self.assert_probe(False)
                operation.side_effect = None
        self.assertEqual(self.connection.__exit__.call_count, 2)
        self.assertEqual(self.engine.dispose.call_count, 2)

    async def test_unexpected_database_identity_or_missing_usage_is_unavailable(
        self,
    ) -> None:
        valid = list(self.query.return_value.one.return_value)
        for index, wrong in enumerate(
            ("other", "postgres", "distrisuite_owner", False)
        ):
            with self.subTest(index=index):
                row = valid.copy()
                row[index] = wrong
                self.query.return_value.one.return_value = tuple(row)
                await self.assert_probe(False)

    async def test_deadline_leaves_liveness_responsive_and_worker_cleans_up(
        self,
    ) -> None:
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        disposed = asyncio.Event()
        release = threading.Event()
        worker = []

        def slow_query(statement):
            worker.append(threading.get_ident())
            loop.call_soon_threadsafe(started.set)
            release.wait(3)
            return self.query.return_value

        self.query.side_effect = slow_query
        self.engine.dispose.side_effect = lambda: loop.call_soon_threadsafe(
            disposed.set
        )
        try:
            with patch("distri.main.READINESS_TIMEOUT", 0.25):
                task = asyncio.create_task(self.assert_probe(False))
                await asyncio.wait_for(started.wait(), 1)
                self.assertNotEqual(worker, [threading.get_ident()])
                response = await self.client.get("/health/live")
                self.assertEqual(response.json(), {"status": "ok"})
                await asyncio.wait_for(task, 1)
                self.engine.dispose.assert_not_called()
        finally:
            release.set()
        await asyncio.wait_for(disposed.wait(), 1)
        await self.assert_probe(True)

    async def test_openapi_and_liveness_do_not_probe(self) -> None:
        response = await self.client.get("/openapi.json")
        operation = response.json()["paths"]["/health/ready"]["get"]
        self.assertEqual(set(operation["responses"]), {"200", "503"})
        self.assertEqual((await self.client.post("/health/ready")).status_code, 405)
        self.assertEqual((await self.client.get("/health/live")).status_code, 200)
        self.create.assert_not_called()
