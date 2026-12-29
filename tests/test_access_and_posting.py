"""Verify signed request boundaries and transaction outcomes without PostgreSQL."""

import asyncio
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from distri.api.auth import Access, Grant
from distri.api.contracts import Purchase
from distri.api.errors import Problem
from distri.api.runtime import Database
from distri.main import app
from distri.services import purchasing
from integration.identities import Identities
from integration.onboarding import initial
from scripts.onboard_business import Manifest, unique_fields


def command():
    return {
        "invoice_ref": "INV-104",
        "supplier": "S",
        "currency": "USD",
        "lines": [
            {
                "sku": "S12",
                "pack": "each",
                "factor": 1,
                "packs": 120,
                "unit_price": "2.50",
            }
        ],
    }


class SecurityTests(IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tenant = uuid4()
        cls.issuer = Identities(cls.tenant, uuid4())
        cls.foreign = Identities(cls.tenant, uuid4())
        cls.path = f"/api/v1/businesses/{cls.tenant}/purchase-invoices"

    async def asyncSetUp(self):
        self.enterContext(patch.object(os, "environ", self.issuer.environment))
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                trust_env=False,
            )
        )
        self.db = self.enterContext(
            patch(
                "distri.api.runtime.build_engine",
                side_effect=AssertionError("SQL before authorization"),
            )
        )

    async def test_bad_tokens_fail_before_database(self):
        now = int(time.time())
        variants = [
            {"iss": "https://other.invalid"},
            {"aud": "elsewhere"},
            {"sub": ""},
            {"iat": now + 300},
            {"exp": now - 1},
            {"exp": now + 86400},
            {"nbf": now + 60},
            {"iat": str(now)},
            {"token_use": "id"},
            {"headers": {"typ": "JWT"}},
            {"headers": {"typ": "id+jwt"}},
            {"headers": {"kid": "absent"}},
            {"headers": {"jku": "https://untrusted.invalid"}},
            {"headers": {"x5u": "https://untrusted.invalid"}},
            {"signing_key": self.foreign.key},
            *[
                {"omit": [claim]}
                for claim in ("sub", "exp", "iat", "nbf", "aud", "iss")
            ],
        ]
        for index, variant in enumerate(variants):
            with self.subTest(index=index):
                signed = await asyncio.to_thread(self.issuer.headers, **variant)
                result = await self.client.get(self.path, headers=signed)
                self.assertEqual(result.status_code, 401, result.text)
                self.assertEqual(result.headers["www-authenticate"], "Bearer")
                self.assertNotIn(signed["Authorization"], result.text)
        self.db.assert_not_called()

    async def test_algorithm_and_ambiguous_header_rejected(self):
        import jwt

        signed = jwt.encode(
            {"sub": "buyer"},
            self.issuer.key,
            algorithm="RS512",
            headers={"typ": "at+jwt", "kid": "one"},
        )
        self.assertEqual(
            (
                await self.client.get(
                    self.path, headers={"Authorization": "Bearer " + signed}
                )
            ).status_code,
            401,
        )
        headers = list(self.issuer.headers().items()) * 2
        self.assertEqual(
            (await self.client.get(self.path, headers=headers)).status_code, 401
        )
        self.db.assert_not_called()

    async def test_token_use_profile_requires_access_claim_and_signed_type(self):
        with patch.dict(
            os.environ,
            {
                "DISTRI_AUTH_JSON": json.dumps(
                    self.issuer.policy | {"profile": "token_use"}
                )
            },
        ):
            for value, expected in (
                ({}, 401),
                ({"token_use": "id"}, 401),
                ({"token_use": "access"}, 403),
            ):
                headers = self.issuer.headers("viewer", headers={"typ": "JWT"}, **value)
                response = await self.client.get(self.path, headers=headers)
                self.assertEqual(response.status_code, expected)
            self.db.assert_not_called()

    async def test_missing_configuration_and_liveness(self):
        headers = self.issuer.headers()
        with patch.dict(os.environ, {}, clear=True):
            result = await self.client.get(self.path, headers=headers)
            self.assertEqual(result.status_code, 503)
            self.assertEqual(
                (await self.client.get("/health/live")).json(), {"status": "ok"}
            )
            self.db.assert_not_called()

    async def test_operation_and_scope_denial_and_redaction(self):
        headers = self.issuer.headers(
            "viewer", actor="buyer-1", roles=["administrator"]
        ) | {"X-Actor": "buyer-1"}
        with self.assertLogs("distri.operations", level="INFO") as logs:
            result = await self.client.get(self.path, headers=headers)
        self.assertEqual(result.status_code, 403)
        self.assertEqual(logs.records[0].actor, "reader")
        self.assertEqual(
            result.json()["error"]["request_id"], result.headers["x-request-id"]
        )
        self.assertNotIn(headers["Authorization"], str(vars(logs.records[0])))
        unknown = await self.client.get(
            self.path, headers=self.issuer.headers("unknown")
        )
        self.assertEqual(unknown.status_code, 404)
        self.db.assert_not_called()

    async def test_invalid_input_and_path_are_safe(self):
        headers = self.issuer.headers()
        oversized = await self.client.post(
            self.path,
            headers=headers | {"Content-Type": "application/json"},
            content=b"x" * 131073,
        )
        self.assertEqual(oversized.status_code, 413)
        with patch.object(app.state.database, "sessions", return_value=Mock()):
            for ref in ("bad%20code", "bad%3Fcode", "..%2Fother", "bad%25code"):
                result = await self.client.get(self.path + "/" + ref, headers=headers)
                self.assertIn(result.status_code, (404, 422))
            response = await self.client.post(
                self.path,
                content="{",
                headers=headers | {"content-type": "application/json"},
            )
            self.assertEqual(response.status_code, 400)
            response = await self.client.post(
                self.path, json=command(), headers=headers
            )
            self.assertEqual(response.status_code, 422)
            response = await self.client.post(
                self.path,
                json=command() | {"actor": "private-input"},
                headers=headers | {"Idempotency-Key": "A"},
            )
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("private-input", response.text)
            self.assertEqual(set(response.json()["error"]), {"code", "request_id"})

    async def test_c1_permissions_never_imply_receiving(self):
        for path in ("receiving-lines", "reconciliation"):
            response = await self.client.get(
                self.path + "/INV/" + path, headers=self.issuer.headers()
            )
            self.assertEqual(response.status_code, 403)
        for path in ("closure", "receipts"):
            for headers, status in (({}, 401), (self.issuer.headers(), 403)):
                result = await self.client.post(
                    self.path + "/INV/" + path, json={}, headers=headers
                )
                self.assertEqual(result.status_code, status)
        self.db.assert_not_called()

    async def test_movement_filters_reject_non_iso_input_before_sql(self):
        path = f"/api/v1/businesses/{self.tenant}/inventory/movements"
        grant = self.issuer.policy["subjects"]["buyer"]["businesses"][str(self.tenant)]
        headers = self.issuer.headers()
        factory = Mock()
        with (
            patch.dict(grant, operations=["movements:read"]),
            patch.dict(os.environ, self.issuer.environment),
            patch.object(app.state.database, "sessions", return_value=factory),
        ):
            for field in ("start", "end"):
                for value in (
                    "0",
                    "-1700000000",
                    "1700000000.5",
                    "1700000000000",
                    "20261230",
                    "20261230T090000Z",
                    "2026-12-30",
                    "2026-12-30T09:00:00",
                    "2026-02-29T09:00:00Z",
                    "2026-12-30T24:00:00Z",
                    "2026-12-30T09:00:00+24:00",
                    "2026-12-30T09:00:00+01:60",
                    "2026-12-30T09:00:00.1234567Z",
                    "2026-12-30T09:00:00Zextra",
                ):
                    with self.subTest(field=field, value=value):
                        response = await self.client.get(
                            path, params={field: value}, headers=headers
                        )
                        self.assertEqual(response.status_code, 422, response.text)
                        self.assertEqual(
                            response.json()["error"]["code"], "INVALID_INPUT"
                        )
            factory.begin.assert_not_called()

    async def test_receiving_openapi(self):
        spec = (await self.client.get("/openapi.json")).json()
        for name, fields in {
            "BilledLine": ["units"],
            "Balance": ["sellable", "held", "on_site"],
            "Movement": ["sellable_delta", "held_delta"],
            "IncomingLine": ["damaged"],
            "ExposureLine": ["outstanding", "confirmed_shortage", "potential_exposure"],
        }.items():
            for field in fields:
                self.assertEqual(
                    spec["components"]["schemas"][name]["properties"][field]["type"],
                    "string",
                )
        for action in ("receipts", "closure"):
            post = spec["paths"][
                "/api/v1/businesses/{business_id}/purchase-invoices/{ref}/" + action
            ]["post"]
            self.assertTrue({"200", "201", "409", "503"} <= post["responses"].keys())
            self.assertTrue(
                any(
                    p["name"] == "Idempotency-Key" and p["required"]
                    for p in post["parameters"]
                )
            )

    async def test_openapi_protects_all_operations_and_preserves_health(self):
        spec = (await self.client.get("/openapi.json")).json()
        secured = [
            operation
            for path, methods in spec["paths"].items()
            if path.startswith("/api/v1/")
            for operation in methods.values()
        ]
        self.assertEqual(len(secured), 15)
        for operation in secured:
            self.assertEqual(operation["security"], [{"HTTPBearer": []}])
            self.assertTrue(
                {"401", "403", "404", "422", "503"} <= operation["responses"].keys()
            )
        for path in ("/health/live", "/health/ready"):
            self.assertNotIn("security", spec["paths"][path]["get"])
        post = spec["paths"]["/api/v1/businesses/{business_id}/purchase-invoices"][
            "post"
        ]
        self.assertTrue(
            any(
                p["name"] == "Idempotency-Key" and p["required"]
                for p in post["parameters"]
            )
        )
        self.assertTrue({"200", "201", "409"} <= post["responses"].keys())
        self.db.assert_not_called()


class PostingTests(TestCase):
    def setUp(self):
        self.access = Access(
            business_id=uuid4(),
            actor="buyer",
            grant=Grant(operations=["invoices:post"]),
        )
        self.command = Purchase.model_validate(command())

    def test_contract_bounds_and_hash(self):
        body = command()
        for fields in (
            {"invoice_ref": "INV/1"},
            {"invoice_ref": " bad"},
            {"currency": "ZZZ"},
            {"lines": []},
            {"lines": body["lines"] * 201},
        ):
            with self.assertRaises(ValidationError):
                Purchase.model_validate(body | fields)
        for fields in (
            {"packs": 0},
            {"packs": 1.5},
            {"packs": True},
            {"factor": 0},
            {"unit_price": "1e3"},
            {"unit_price": "-1"},
            {"unit_price": "0.00001"},
            {"unit_price": "NaN"},
            {"line_no": 2},
            {"units": 1},
            {"unit_price": "1000000000000"},
        ):
            with self.assertRaises(ValidationError):
                Purchase.model_validate(body | {"lines": [body["lines"][0] | fields]})
        tenant = self.access.business_id
        fingerprint = purchasing.digest(tenant, self.command)
        self.assertNotEqual(fingerprint, purchasing.digest(uuid4(), self.command))
        body["lines"][0]["unit_price"] = "2.5000"
        self.assertEqual(
            purchasing.digest(tenant, Purchase.model_validate(body)), fingerprint
        )
        body["lines"][0]["packs"] = 121
        self.assertNotEqual(
            purchasing.digest(tenant, Purchase.model_validate(body)), fingerprint
        )

    def test_lazy_single_engine_across_workers(self):
        db = Database()
        with patch("distri.api.runtime.build_engine") as build:
            with ThreadPoolExecutor(max_workers=8) as pool:
                factories = list(pool.map(lambda _: db.sessions(), range(32)))
            self.assertEqual(len(set(factories)), 1)
            build.assert_called_once()
            db.dispose()
            db.dispose()
            build.return_value.dispose.assert_called_once()

    def attempt(self, states, constraint=None):
        attempts = []

        @contextmanager
        def transaction():
            attempts.append(object())
            yield attempts[-1]
            state = states.pop(0)
            if state != "success":
                raise OperationalError(
                    None,
                    None,
                    Mock(sqlstate=state, diag=Mock(constraint_name=constraint)),
                )

        factory = Mock(begin=transaction)
        with (
            patch.object(purchasing, "replay", return_value=None),
            patch.object(purchasing, "write", return_value="document"),
            patch("distri.services.posting.time.sleep"),
        ):
            self.attempts = attempts
            return purchasing.post(factory, self.access, self.command, "K", "request")

    def test_fresh_whole_transactions_retry_only_rollback(self):
        self.assertEqual(
            self.attempt(["40P01", "40001", "success"]), ("document", True)
        )
        self.assertEqual(len(set(self.attempts)), 3)
        with self.assertRaises(Problem) as exc:
            self.attempt(["40P01"] * 3)
        self.assertEqual(exc.exception.code, "RETRY_EXHAUSTED")
        self.assertEqual(len(self.attempts), 3)

    def test_unknown_unique_violation_is_internal(self):
        for name in (None, "unrelated"):
            with self.assertRaises(Problem) as exc:
                self.attempt(["23505"], name)
            self.assertEqual(
                (exc.exception.status, exc.exception.code), (500, "PERSISTENCE_FAILURE")
            )
            self.assertEqual(len(self.attempts), 1)

    def test_expired_budget_prevents_retry_and_reconciliation(self):
        for state, times in [
            ("40P01", [0, 12]),
            ("40001", [0, 11, 12]),
            ("23505", [0, 13]),
        ]:
            with (
                patch.object(purchasing.posting.time, "monotonic", side_effect=times),
                self.assertRaises(Problem) as exc,
            ):
                self.attempt([state, "success"], "pk_purchase_invoice")
            self.assertEqual(exc.exception.status, 503)
            self.assertEqual(len(self.attempts), 1)

    def test_no_blind_retry_on_ambiguous_commit(self):
        with self.assertRaises(Problem) as exc:
            self.attempt(["08006"])
        self.assertEqual(exc.exception.code, "COMMIT_UNKNOWN")
        self.assertEqual(len(self.attempts), 1)

    def test_onboarding_validation_before_mutation(self):
        body = initial(uuid4()).model_dump()
        for bad in (
            {"time_zone": "Not/AZone"},
            {"warehouses": body["warehouses"] * 2},
            {"packaging": []},
            {"packaging": [{"sku": "0000123", "pack": "each", "factor": 2}]},
            {
                "openings": [
                    {"opening_ref": "O", "sku": "missing", "warehouse": "W", "units": 1}
                ]
            },
        ):
            with self.assertRaises(ValidationError):
                Manifest.model_validate(body | bad)
        with self.assertRaises(ValueError):
            unique_fields([("sku", "one"), ("sku", "two")])
