"""Synthetic issuer and asset isolation, without a database."""

import os
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch
from uuid import uuid4

import httpx

from demo.__main__ import main
from demo.server import ORIGIN, create_demo
from demo.setup import catalogue, isolated_business
from distri.main import app
from integration.cluster import Cluster


class DemoCode(IsolatedAsyncioTestCase):
    async def test_launcher_and_session_accept_exact_boundaries(self):
        self.enterContext(patch.dict(os.environ))
        for length in (8, 64):
            code = "!" + token_hex(31)[: length - 2] + "~"
            with (
                patch("sys.argv", ["demo"]),
                patch("sys.stdin.isatty", return_value=True),
                patch("demo.__main__.getpass", return_value=code),
                patch("demo.__main__.socket.socket"),
                patch("demo.__main__.serve") as serve,
            ):
                main()
                self.assertTrue(serve.call_args.args[-1] == code)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_demo(catalogue(), code)),
                base_url=ORIGIN,
                trust_env=False,
            ) as client:
                response = await client.post(
                    "/session", headers={"Origin": ORIGIN}, json={"code": code}
                )
                self.assertEqual(response.status_code, 200)

    def test_launcher_and_factory_reject_invalid_codes_before_startup(self):
        valid = token_hex(32)
        for code in (
            " " + valid + " ",
            "",
            valid[:7],
            valid + "x",
            " " + valid,
            valid + " ",
            "a b" + valid[:8],
            valid[:8] + "\t",
            valid[:8] + "\n",
            valid[:8] + "\x7f",
            "é" * 8,
            "📦" * 33,
        ):
            with (
                patch("sys.argv", ["demo"]),
                patch("sys.stdin.isatty", return_value=True),
                patch("demo.__main__.getpass", return_value=code),
                patch("demo.__main__.socket.socket") as listener,
                patch("demo.__main__.serve"),
            ):
                with self.assertRaisesRegex(SystemExit, "ASCII"):
                    main()
                listener.assert_not_called()
            with self.assertRaisesRegex(ValueError, "ASCII"):
                create_demo(catalogue(), code)


class DemoLifecycle(TestCase):
    def test_failed_construction_and_interruption_clean_run_only(self):
        with (
            TemporaryDirectory() as parent,
            patch.dict(os.environ),
            patch("demo.setup.BIN", parent),
        ):
            sentinel = Path(parent) / "keep"
            sentinel.touch()
            for failure in [RuntimeError, KeyboardInterrupt]:
                with (
                    patch(
                        "demo.setup.TemporaryDirectory",
                        side_effect=lambda **kw: TemporaryDirectory(dir=parent, **kw),
                    ),
                    patch("demo.setup.Cluster") as cls,
                ):
                    if failure is RuntimeError:
                        cls.side_effect = failure
                    else:
                        cls.return_value.initialize.side_effect = failure
                    with self.assertRaises(failure), isolated_business():
                        self.fail("Startup should fail")
                self.assertEqual(list(Path(parent).iterdir()), [sentinel])

    def test_stop_refuses_foreign_directory_and_port(self):
        with TemporaryDirectory() as root:
            cluster = Cluster(Path(root))
            cluster.data.mkdir()
            with patch.object(cluster, "run") as run:
                for path, port in [(root, cluster.port), (cluster.data, 5433)]:
                    (cluster.data / "postmaster.pid").write_text(
                        f"123\n{path}\n1\n{port}\n", encoding="utf8"
                    )
                    with self.assertRaises(RuntimeError):
                        cluster.stop()
                run.assert_not_called()


class DemoBoundary(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ))
        self.business = catalogue()
        self.code = token_hex(16)
        demo = create_demo(self.business, self.code)
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=demo),
                base_url=ORIGIN,
                trust_env=False,
            )
        )
        self.path = f"/api/v1/businesses/{self.business.business_id}/overview"

    async def test_normal_app_has_no_local_routes(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, trust_env=False
        ) as client:
            for path in ["/", "/app.mjs", self.path, "/session"]:
                self.assertEqual((await client.get(path)).status_code, 404)
            self.assertEqual((await client.post("/session")).status_code, 404)

    async def test_no_anonymous_or_cross_origin_session(self):
        self.assertEqual((await self.client.get(self.path)).status_code, 401)
        for headers, status in [
            ({}, 403),
            ({"Origin": "https://other.invalid"}, 403),
            ({"Origin": ORIGIN, "Host": "other.invalid"}, 403),
            ({"Origin": ORIGIN}, 401),
        ]:
            result = await self.client.post(
                "/session", headers=headers, json={"code": token_hex(8)}
            )
            self.assertEqual(result.status_code, status)
            self.assertNotIn("token", result.text)

    async def test_issuer_scopes_session_and_denies_other_business(self):
        result = await self.client.post(
            "/session", headers={"Origin": ORIGIN}, json={"code": self.code}
        )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["cache-control"], "no-store")
        token = result.json()["token"]
        response = await self.client.get(
            f"/api/v1/businesses/{uuid4()}/overview",
            headers={"Authorization": "Bearer " + token},
        )
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(token, response.text)

    async def test_session_never_trims_or_echoes_a_supplied_code(self):
        for value in (" " + self.code, self.code + " ", self.code + "📦", None):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(
                    app=create_demo(self.business, self.code)
                ),
                base_url=ORIGIN,
                trust_env=False,
            ) as client:
                result = await client.post(
                    "/session", headers={"Origin": ORIGIN}, json={"code": value}
                )
                self.assertEqual(result.status_code, 401)
                self.assertEqual(result.content, b"")

    async def test_same_run_reauthentication_and_fresh_issuer(self):
        async def session(client):
            result = await client.post(
                "/session", headers={"Origin": ORIGIN}, json={"code": self.code}
            )
            self.assertEqual(result.status_code, 200)
            return result.json()

        first = await session(self.client)
        self.assertEqual(first["run"], (await session(self.client))["run"])
        self.assertEqual(first["warehouses"], ["A", "B"])
        self.assertEqual(first["time_zone"], "Asia/Karachi")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(
                app=create_demo(self.business, self.code, True)
            ),
            base_url=ORIGIN,
            trust_env=False,
        ) as other:
            new = await session(other)
            self.assertNotEqual(first["run"], new["run"])
            self.assertEqual(new["warehouses"], ["A"])
            response = await other.get(
                self.path, headers={"Authorization": "Bearer " + first["token"]}
            )
            self.assertEqual(response.status_code, 401)

    async def test_static_mount_is_restricted_and_protected(self):
        for path in ["/", "/app.mjs", "/mark.svg", "/app.css"]:
            result = await self.client.get(path)
            self.assertEqual(result.status_code, 200)
            self.assertIn(
                "frame-ancestors 'none'", result.headers["content-security-policy"]
            )
            self.assertNotIn(self.code, result.text)
        for path in ["/report.html", "/demo/server.py", "/compose.yaml"]:
            self.assertEqual((await self.client.get(path)).status_code, 404)
        self.assertEqual(
            (await self.client.get("/health/live")).json(), {"status": "ok"}
        )
