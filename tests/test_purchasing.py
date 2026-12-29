"""HTTP contracts independent of a PostgreSQL installation."""

import os
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from uuid import uuid4

import httpx

from distri.main import app


class WarehouseAcceptance(IsolatedAsyncioTestCase):
    async def test_warehouse_access(self):
        a, b = uuid4(), uuid4()
        url = f"/api/v1/businesses/{a}/warehouses"
        self.enterContext(patch.object(os, "environ", {}))
        client = await self.enterAsyncContext(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                trust_env=False,
            )
        )
        self.assertEqual((await client.get(url)).status_code, 401)
        self.assertEqual((await client.get("/health/live")).status_code, 200)
        from sqlalchemy import create_engine
        from sqlalchemy.pool import StaticPool

        from integration.identities import Identities

        identities = Identities(a, b)
        engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.exec_driver_sql("ATTACH DATABASE ':memory:' AS distri")
            conn.exec_driver_sql(
                "CREATE TABLE distri.warehouse (business_id TEXT, warehouse TEXT, name TEXT)"
            )
            conn.exec_driver_sql(
                "INSERT INTO distri.warehouse VALUES (?,?,?)",
                [
                    (a.hex, "A", "Allowed"),
                    (a.hex, "B", "Denied"),
                    (b.hex, "A", "Other"),
                ],
            )
        with (
            patch.dict(os.environ, identities.environment),
            patch("distri.api.runtime.build_engine", return_value=engine),
            # SQLite models only warehouse scoping. PostgreSQL verifies the real gate.
            patch("distri.api.runtime.verify_contract", lambda *_: None),
        ):
            async with app.router.lifespan_context(app):
                self.assertEqual(
                    (
                        await client.get(
                            url, headers={"Authorization": "Bearer invalid"}
                        )
                    ).status_code,
                    401,
                )
                client.headers.update(identities.headers())
                client.headers["X-Actor"] = "administrator"
                self.assertEqual(
                    (await client.get(url.replace(str(a), str(b)))).status_code, 404
                )
                self.assertEqual(
                    (await client.get(url + "?warehouse=B")).status_code, 404
                )
                response = await client.get(url + "?limit=1")
                self.assertEqual(
                    response.json(),
                    {
                        "items": [{"warehouse": "A", "name": "Allowed"}],
                        "next_cursor": None,
                    },
                )
        with (
            patch.dict(os.environ, identities.environment),
            patch("distri.api.runtime.build_engine", side_effect=OSError),
        ):
            async with app.router.lifespan_context(app):
                self.assertEqual((await client.get(url)).status_code, 503)
                self.assertEqual((await client.get("/health/live")).status_code, 200)
