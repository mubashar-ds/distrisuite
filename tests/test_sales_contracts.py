"""Offline sales and return wire contracts and signed authentication before SQL."""

import os
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch
from uuid import uuid4

import httpx
from pydantic import ValidationError

from distri.api.sales_contracts import Dispatch, Inspection
from distri.main import app
from distri.services.sales import digest
from integration.identities import Identities


def sample(model):
    return model.model_json_schema()["examples"][0]


class SalesContracts(TestCase):
    def test_bounded_document_and_trusted_fields(self):
        body = sample(Dispatch)
        for fields in (
            {"currency": "ZZZ"},
            {"warehouse": " A"},
            {"sale_ref": "X/Y"},
            {"lines": []},
            {"lines": body["lines"] * 201},
            {"line_count": 1},
            {"business_id": str(uuid4())},
            {"actor": "spoof"},
            {"total": "1"},
            {"posted_at": "2026-01-01"},
            {"balance": 1},
            {"request_key": "x"},
        ):
            with self.subTest(fields=list(fields)), self.assertRaises(ValidationError):
                Dispatch.model_validate(body | fields)

    def test_strict_sale_quantities_prices_and_lots(self):
        body = sample(Dispatch)
        line = body["lines"][0]
        for key, values in {
            "packs": [0, -1, True, 1.5, "1", 2147483648],
            "factor": [True, 0, "1", 2147483648],
            "unit_price": [
                1,
                True,
                1.5,
                "-0.5",
                "0.00001",
                "1e2",
                "01",
                "NaN",
                "1000000000000",
            ],
            "batch": ["", " x"],
            "expires_on": [123456, "2027-02-29", "2026-01-01T00:00:00Z"],
            "units": [70],
            "line_no": [1],
            "damaged": [1],
            "line_value": ["42"],
        }.items():
            for value in values:
                with (
                    self.subTest(key=key, value=value),
                    self.assertRaises(ValidationError),
                ):
                    Dispatch.model_validate(body | {"lines": [line | {key: value}]})

    def test_return_counts_require_canonical_integer_strings(self):
        body = sample(Inspection)
        bad = [
            False,
            True,
            0,
            1,
            1.2,
            "01",
            "+2",
            "1.0",
            "-1",
            "1e3",
            "9" * 20,
            " 2",
            None,
        ]
        for key, values in (
            ("returned_units", bad + ["0"]),
            ("damaged_units", bad),
            ("line_no", [True, "1", 0, 1.5, 2147483648]),
        ):
            for value in values:
                with (
                    self.subTest(key=key, value=value),
                    self.assertRaises(ValidationError),
                ):
                    Inspection.model_validate(body | {key: value})

    def test_no_return_redirection_or_spoofing(self):
        for field in (
            "sale_ref",
            "warehouse",
            "sku",
            "batch",
            "expires_on",
            "actor",
            "posted_at",
            "good_returned_units",
            "unit_price",
            "business_id",
            "request_key",
        ):
            with self.subTest(field=field), self.assertRaises(ValidationError):
                Inspection.model_validate(sample(Inspection) | {field: "override"})

    def test_normalization_and_order_in_sale_fingerprint(self):
        business = uuid4()
        body = sample(Dispatch)
        first = body["lines"][0]
        second = first | {"unit_price": "0", "batch": "PROMO"}

        def fingerprint(*lines, tenant=business):
            return digest(tenant, Dispatch.model_validate(body | {"lines": lines}))

        value = fingerprint(first, second)
        self.assertEqual(
            value, fingerprint(first | {"unit_price": "3.75", "batch": None}, second)
        )
        self.assertNotEqual(value, fingerprint(second, first))
        self.assertNotEqual(value, fingerprint(first, second, tenant=uuid4()))
        self.assertNotEqual(value, fingerprint(first, second | {"batch": "X"}))

    def test_openapi_examples_and_replay(self):
        spec = app.openapi()
        for suffix, command in (
            ("/sales", Dispatch),
            ("/sales/{ref}/returns", Inspection),
        ):
            post = spec["paths"]["/api/v1/businesses/{business_id}" + suffix]["post"]
            self.assertTrue(
                any(
                    p["name"] == "Idempotency-Key" and p["required"]
                    for p in post["parameters"]
                )
            )
            self.assertTrue(
                {
                    "200",
                    "201",
                    "400",
                    "401",
                    "403",
                    "404",
                    "409",
                    "413",
                    "422",
                    "500",
                    "503",
                }
                <= post["responses"].keys()
            )
            schemas = spec["components"]["schemas"]
            command.model_validate(schemas[command.__name__]["examples"][0])
            self.assertEqual(
                post["responses"]["200"]["content"], post["responses"]["201"]["content"]
            )
        self.assertNotRegex(str(schemas["ReturnableLine"]), "price|currency|total")


class SalesAccess(IsolatedAsyncioTestCase):
    async def test_all_operations_require_identity_and_action(self):
        tenant = uuid4()
        issuer = Identities(tenant, uuid4())
        prefix = f"/api/v1/businesses/{tenant}"
        with (
            patch.dict(os.environ, issuer.environment),
            patch("distri.api.runtime.build_engine") as db,
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                trust_env=False,
            ) as client:
                for suffix, command in (
                    ("/sales", Dispatch),
                    ("/sales", None),
                    ("/sales/S", None),
                    ("/sales/S/returnable-lines", None),
                    ("/sales/S/returns", Inspection),
                    ("/returns/R", None),
                ):
                    for headers, status in (
                        ({}, 401),
                        (issuer.headers(aud="other"), 401),
                        (issuer.headers(), 403),
                        (issuer.headers("other"), 404),
                    ):
                        response = await client.request(
                            "POST" if command else "GET",
                            prefix + suffix,
                            headers=headers
                            | {"Idempotency-Key": "k", "X-Actor": "forged"},
                            json=sample(command) if command else None,
                        )
                        self.assertEqual(response.status_code, status, response.text)
                        self.assertEqual(
                            response.json()["error"]["request_id"],
                            response.headers["x-request-id"],
                        )
                        self.assertEqual(response.headers["cache-control"], "no-store")
            db.assert_not_called()
