"""Hosted workspaces with real child processes and disposable PostgreSQL clusters."""

import asyncio
import logging
import os
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

import httpx
import psycopg

from hosted.gateway import create_gateway
from hosted.settings import Settings
from integration.test_purchasing_api import purchase
from integration.test_receiving_api import goods
from integration.test_sales_api import inspection, sale

BIN = os.environ.get("DISTRI_TEST_PG_BIN")
ORIGIN = "http://127.0.0.1:8080"


class Hosted(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.assertTrue(BIN, "Set DISTRI_TEST_PG_BIN to PostgreSQL 18 tools")
        logging.getLogger("distri").setLevel(logging.CRITICAL)
        self.addCleanup(logging.getLogger("distri").setLevel, logging.NOTSET)
        state = self.enterContext(TemporaryDirectory(prefix="distri-hosted-"))
        self.settings = Settings(
            pg_bin=BIN, state_dir=state, capacity=3, starts_per_client=50
        )
        self.app = create_gateway(self.settings)
        self.spaces = self.app.state.workspaces
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))

    async def begin(self, mode):
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url=ORIGIN,
            headers={"Origin": ORIGIN},
        )
        self.addAsyncCleanup(client.aclose)
        result = await client.post("/visitor/session", json={"mode": mode})
        self.assertEqual(result.status_code, 202, result.text)
        return client

    async def until(self, client, state):
        for _ in range(600):
            session = (await client.get("/visitor/session")).json()
            if session["state"] == state:
                return session
            if session["state"] == "ended":
                self.fail("Workspace ended: " + session["reason"])
            await asyncio.sleep(0.1)
        self.fail("Timed out")

    async def removed(self):
        for _ in range(300):
            if not self.spaces.held:
                return
            await asyncio.sleep(0.1)
        self.fail("Workspace was not removed")

    async def test_two_visitors_keep_separate_books(self):
        guided, open_ = await asyncio.gather(
            self.begin("guided"), self.begin("interactive")
        )
        first, second = await asyncio.gather(
            self.until(guided, "ready"), self.until(open_, "ready")
        )
        guided.headers["X-Workspace"] = first["run"]
        open_.headers["X-Workspace"] = second["run"]
        mine = f"/api/v1/businesses/{first['business']}"
        theirs = f"/api/v1/businesses/{second['business']}"

        async def figures(client, path):
            data = (await client.get(path + "/overview")).json()
            return [data[k] for k in ("sellable", "held", "on_site")]

        populated = ["9124", "15", "9139"]
        self.assertEqual(await figures(open_, theirs), populated)
        self.assertEqual(await figures(guided, mine), ["0", "0", "0"])

        # A session reaches only its own database, whatever address it requests.
        for client, path in ((guided, theirs), (open_, mine)):
            self.assertEqual((await client.get(path + "/overview")).status_code, 404)
            denied = await client.post(
                path + "/purchase-invoices",
                json=purchase(),
                headers={"Idempotency-Key": token_hex(8)},
            )
            self.assertEqual(denied.status_code, 404)

        dispatch = sale(packs=20, price="600")
        dispatch["currency"] = "PKR"
        dispatch["lines"][0].update(sku="00001", pack="carton", factor=12)
        invoice = "/purchase-invoices/INV-PK-001"
        for path, body in (
            ("/purchase-invoices", purchase()),
            (invoice + "/receipts", goods()),
            (invoice + "/receipts", goods("GR-2", 38, "4")),
            (invoice + "/closure", {}),
            ("/sales", dispatch),
            ("/sales/SO-1/returns", inspection(units=10, damaged=2)),
        ):
            # Two tabs submit the same entry together. Only one may record it.
            headers = {"Idempotency-Key": token_hex(16)}
            results = await asyncio.gather(
                *(guided.post(mine + path, json=body, headers=headers) for _ in "ab")
            )
            self.assertEqual(sorted(r.status_code for r in results), [200, 201])
            self.assertEqual(results[0].json(), results[1].json())
        self.assertEqual(await figures(guided, mine), ["928", "18", "946"])
        overview = (await guided.get(mine + "/overview")).json()
        self.assertEqual(overview["exposure"], {"PKR": "20000.0000"})
        moves = (await guided.get(mine + "/inventory/movements")).json()
        self.assertEqual(len(moves["items"]), 4)
        self.assertEqual(await figures(open_, theirs), populated)

        # Losing one workspace process ends only that session.
        self.spaces.held[first["run"]].process.kill()
        await self.spaces.held[first["run"]].process.wait()
        lost = (await guided.get("/visitor/session")).json()
        self.assertEqual((lost["state"], lost["reason"]), ("ended", "interrupted"))
        self.assertEqual(await figures(open_, theirs), populated)
        await open_.post("/visitor/end", json={"workspace": second["run"]})
        await self.removed()
        self.assertEqual(list(self.spaces.boot.iterdir()), [])

    async def test_sealed_workspace_has_no_administrative_way_in(self):
        client = await self.begin("guided")
        # Keep the application password, which the workspace process then deletes.
        secret, admin = None, None
        while (await client.get("/visitor/session")).json()["state"] == "preparing":
            for root in self.spaces.boot.iterdir():
                for path in root.glob("*_password.txt"):
                    try:
                        value = path.read_text(encoding="ascii")
                    except OSError:
                        continue
                    if path.name.startswith("distrisuite_app"):
                        secret = value or secret
                    elif path.name.startswith("postgres"):
                        admin = value or admin
            await asyncio.sleep(0.01)
        session = await self.until(client, "ready")
        workspace = self.spaces.held[session["run"]]
        self.assertEqual(list(workspace.root.glob("*.txt")), [])
        self.assertTrue(secret and admin)
        pid = (workspace.root / "data/postmaster.pid").read_text().splitlines()
        for user, password, database in (
            ("postgres", admin, "distrisuite"),
            ("postgres", admin, "postgres"),
            ("distrisuite_migrator", admin, "distrisuite"),
            ("distrisuite_onboard", admin, "distrisuite"),
            ("distrisuite_app", secret, "postgres"),
            ("distrisuite_app", admin, "distrisuite"),
        ):
            with self.assertRaises(psycopg.OperationalError):
                psycopg.connect(
                    host="127.0.0.1",
                    port=int(pid[3]),
                    user=user,
                    password=password,
                    dbname=database,
                    connect_timeout=5,
                )
        with psycopg.connect(
            host="127.0.0.1",
            port=int(pid[3]),
            user="distrisuite_app",
            password=secret,
            dbname="distrisuite",
            require_auth="scram-sha-256",
        ) as conn:
            logins = conn.execute("SELECT rolname FROM pg_roles WHERE rolcanlogin")
            self.assertEqual(logins.fetchall(), [("distrisuite_app",)])

    async def test_interrupted_setup_leaves_no_server_or_files(self):
        client = await self.begin("interactive")
        # Wait until its database is running, then abandon the setup.
        for _ in range(600):
            if list(self.spaces.boot.glob("*/data/postmaster.pid")):
                break
            await asyncio.sleep(0.05)
        [root] = self.spaces.boot.iterdir()
        session = (await client.get("/visitor/session")).json()
        self.assertEqual(session["state"], "preparing")
        await client.post("/visitor/end", json={"workspace": session["run"]})
        await self.removed()
        self.assertFalse(Path(root).exists())
        await self.until(await self.begin("guided"), "ready")

    async def test_stale_tab_leaves_the_replacement_and_its_records_alone(self):
        # One client stands for two tabs, because tabs share the browser's cookie.
        client = await self.begin("guided")
        old = await self.until(client, "ready")
        confirm = {"mode": "interactive", "replace": old["run"]}
        accepted = await client.post("/visitor/session", json=confirm)
        self.assertEqual(accepted.status_code, 202)
        new = await self.until(client, "ready")
        self.assertNotEqual(
            (old["run"], old["business"]), (new["run"], new["business"])
        )

        # An entry that names the old workspace, or none, is refused.
        for name in ({"X-Workspace": old["run"]}, {}):
            for business in (old["business"], new["business"]):
                stale = await client.post(
                    f"/api/v1/businesses/{business}/purchase-invoices",
                    json=purchase(),
                    headers=name | {"Idempotency-Key": token_hex(16)},
                )
                self.assertEqual(stale.status_code, 401)
        ended = await client.post("/visitor/end", json={"workspace": old["run"]})
        again = await client.post("/visitor/session", json=confirm)
        for result in (ended, again):
            self.assertEqual(result.status_code, 409)
            self.assertEqual(result.json()["error"]["code"], "WORKSPACE_CHANGED")

        current = f"/api/v1/businesses/{new['business']}"
        own = {"X-Workspace": new["run"]}
        overview = (await client.get(current + "/overview", headers=own)).json()
        self.assertEqual(
            [overview[k] for k in ("sellable", "held", "on_site")],
            ["9124", "15", "9139"],
        )
        missing = await client.get(
            current + "/purchase-invoices/INV-PK-001", headers=own
        )
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(list(self.spaces.held), [new["run"]])
        await client.post("/visitor/end", json={"workspace": new["run"]})
        await self.removed()
