import tomllib
from pathlib import Path
from unittest import IsolatedAsyncioTestCase

import httpx

from distri.main import app


class ApiTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                trust_env=False,
            )
        )

    async def test_liveness_returns_ok(self) -> None:
        response = await self.client.get("/health/live")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/json")
        self.assertEqual(response.json(), {"status": "ok"})

    async def test_openapi_reports_project_version_and_keeps_v1_routes(self):
        project = Path(__file__).resolve().parents[1] / "pyproject.toml"
        version = tomllib.loads(project.read_text(encoding="utf-8"))["project"][
            "version"
        ]
        spec = (await self.client.get("/openapi.json")).json()
        self.assertEqual(spec["info"]["version"], version)
        self.assertIn("/api/v1/businesses/{business_id}/warehouses", spec["paths"])

    async def test_liveness_rejects_post(self) -> None:
        response = await self.client.post("/health/live")
        self.assertEqual(response.status_code, 405)

    async def test_unknown_endpoint_returns_not_found(self) -> None:
        response = await self.client.get("/unknown")
        self.assertEqual(response.status_code, 404)

    async def test_openapi_documents_liveness(self) -> None:
        response = await self.client.get("/openapi.json")
        self.assertEqual(response.status_code, 200)
        spec = response.json()
        operation = spec["paths"]["/health/live"]["get"]
        self.assertIn("Health", operation["tags"])
        content = operation["responses"]["200"]["content"]
        ref = content["application/json"]["schema"]["$ref"]
        schema = spec["components"]["schemas"][ref.rsplit("/", 1)[-1]]
        self.assertIn("status", schema["required"])
        self.assertEqual(schema["properties"]["status"]["const"], "ok")

    def test_debug_is_disabled(self) -> None:
        self.assertFalse(app.debug)
