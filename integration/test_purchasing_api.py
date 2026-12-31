"""HTTP through the real FastAPI lifespan and an isolated PostgreSQL 18 cluster."""

import asyncio
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import httpx
from alembic import command
from alembic.config import Config
from psycopg.sql import SQL, Literal
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

from distri.db.config import DatabaseSettings
from distri.db.session import create_app_engine
from distri.main import app
from distri.scenarios import INV_104, INV_PK_001
from distri.services import purchasing
from integration.identities import Identities
from integration.onboarding import close_setup, grant_setup, provision_setup
from integration.test_postgres import DisposablePostgres
from scripts.onboard_business import Manifest, apply, main

ROOT = Path(__file__).resolve().parents[1]


def manifest(tenant, label):
    return Manifest.model_validate(
        {
            "business_id": tenant,
            "name": label,
            "currency": "PKR",
            "time_zone": "Asia/Karachi",
            "warehouses": [
                {"warehouse": "A", "name": label},
                {"warehouse": "B", "name": "Private"},
            ],
            "suppliers": [
                {"supplier": "S1", "name": label},
                {"supplier": "S2", "name": "Next"},
            ],
            "skus": [
                {"sku": "00001", "product_name": label, "base_unit": "bottle"},
                {"sku": "S12", "product_name": "Soap", "base_unit": "bar"},
            ],
            "packaging": [
                {"sku": "00001", "pack": "carton", "factor": 12},
                {"sku": "00001", "pack": "carton", "factor": 24},
                {"sku": "S12", "pack": "each", "factor": 1},
            ],
            "openings": [
                {"opening_ref": "INIT", "warehouse": "A", "sku": "S12", "units": 40}
            ],
        }
    )


def purchase(case=INV_PK_001):
    return {
        "invoice_ref": case.ref,
        "supplier": "S1",
        "currency": case.currency,
        "lines": [
            {
                "sku": "00001" if case.units_per_pack == 12 else "S12",
                "pack": "carton" if case.units_per_pack == 12 else "each",
                "factor": case.units_per_pack,
                "packs": case.packs,
                "unit_price": str(case.unit_price),
            }
        ],
    }


class BusinessAPI(DisposablePostgres):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.enterClassContext(patch.object(sys, "path", sys.path.copy()))
        cls.config = Config(ROOT / "alembic.ini")
        command.upgrade(cls.config, "head")
        cls.setup_login = provision_setup(cls.cluster)
        cls.addClassCleanup(close_setup, cls.cluster)

    extra_packs = ()

    def setUp(self):
        self.a, self.b = uuid4(), uuid4()
        self.accounts = Identities(self.a, self.b)
        self.enterContext(patch.dict(os.environ, self.accounts.environment))
        self.buyer = self.accounts.headers()
        self.other = self.accounts.headers("other")
        self.prefix = f"/api/v1/businesses/{self.a}"
        self.invoices = self.prefix + "/purchase-invoices"
        self.manifest = manifest(self.a, "Karachi")
        self.manifest = Manifest.model_validate(
            self.manifest.model_dump()
            | {"packaging": [*self.manifest.packaging, *self.extra_packs]}
        )
        self.assertTrue(apply(self.manifest, *self.setup_login))
        self.assertTrue(apply(manifest(self.b, "Dubai"), *self.setup_login))
        self.runner = self.enterContext(asyncio.Runner())
        self.run_async = self.runner.run
        stack = AsyncExitStack()
        self.addCleanup(self.assert_shutdown, stack)
        self.assertIsNone(app.state.database.engine)
        self.run_async(stack.enter_async_context(app.router.lifespan_context(app)))
        self.assertIsNone(app.state.database.engine)
        self.client = self.run_async(
            stack.enter_async_context(
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://test",
                    trust_env=False,
                )
            )
        )
        self.engine = create_app_engine(DatabaseSettings())
        self.addCleanup(self.engine.dispose)

    def assert_shutdown(self, stack):
        engine = app.state.database.engine
        if engine:
            with patch.object(engine, "dispose", wraps=engine.dispose) as disposed:
                self.run_async(stack.aclose())
                disposed.assert_called_once()
        else:
            self.run_async(stack.aclose())
        self.assertIsNone(app.state.database.engine)

    def get(self, path, headers=None):
        return self.run_async(
            self.client.get(path, headers=self.buyer if headers is None else headers)
        )

    def post(self, data, key="key-1", headers=None, path=None):
        return self.run_async(
            self.client.post(
                path or self.invoices,
                json=data,
                headers={
                    **(self.buyer if headers is None else headers),
                    "Idempotency-Key": key,
                },
            )
        )

    def count(self, table):
        with self.engine.connect() as conn:
            return conn.scalar(
                text(f"SELECT count(*) FROM distri.{table} WHERE business_id=:id"),
                {"id": self.a},
            )


class PurchasingAPI(BusinessAPI):
    def test_both_scenarios_no_physical_postings(self):
        for case, total in ((INV_104, "300.0000"), (INV_PK_001, "600000.0000")):
            response = self.post(purchase(case), case.ref)
            self.assertEqual(response.status_code, 201, response.text)
            body = response.json()
            self.assertEqual(
                (body["total"], body["currency"], body["lines"][0]["units"]),
                (total, case.currency, str(case.billed)),
            )
            self.assertEqual(self.get(self.invoices + "/" + case.ref).json(), body)
            self.assertTrue(response.headers["x-request-id"])
            self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(self.count("inventory_movement"), 1)
        with self.engine.connect() as conn:
            self.assertEqual(
                conn.execute(
                    text(
                        "SELECT sku,sellable,held FROM distri.stock_balance WHERE business_id=:id"
                    ),
                    {"id": self.a},
                ).all(),
                [("S12", 40, 0)],
            )
            self.assertEqual(
                conn.execute(
                    text(
                        "SELECT received,shortage,amount,closed FROM distri.supplier_discrepancy WHERE business_id=:id"
                    ),
                    {"id": self.a},
                ).all(),
                [(0, 0, 0, False)] * 2,
            )
        first = self.get(self.invoices + "?limit=1").json()
        self.assertEqual(first["next_cursor"], "INV-104")
        self.assertEqual(
            self.get(self.invoices + "?after=INV-104").json()["items"][0][
                "invoice_ref"
            ],
            "INV-PK-001",
        )

    def test_multi_product_versions_and_precise_value(self):
        data = purchase()
        data["lines"].extend(
            [
                {
                    "sku": "00001",
                    "pack": "carton",
                    "factor": 24,
                    "packs": 1,
                    "unit_price": "0.0001",
                },
                purchase(INV_104)["lines"][0],
            ]
        )
        response = self.post(data)
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertEqual(body["total"], "600300.0024")
        self.assertEqual(
            [(x["line_no"], x["units"]) for x in body["lines"]],
            [(1, "1200"), (2, "24"), (3, "120")],
        )
        self.assertEqual(self.count("invoice_line"), 3)
        self.assertEqual(self.count("inventory_movement"), 1)

    def test_catalogue_scoped_before_paging(self):
        for path, field in [
            ("/warehouses", "name"),
            ("/suppliers", "name"),
            ("/skus", "product_name"),
        ]:
            result = self.get(
                self.prefix + path + "?limit=1", self.buyer | {"X-Actor": "other"}
            ).json()
            self.assertEqual(result["items"][0][field], "Karachi")
            self.assertEqual(result["next_cursor"] is None, path == "/warehouses")
            self.assertEqual(self.get(self.prefix + path, self.other).status_code, 404)
        self.assertEqual(
            self.get(self.prefix + "/warehouses?warehouse=B").status_code, 404
        )
        path = self.prefix + "/skus/00001/packaging"
        self.assertEqual(self.get(path + "?limit=1").json()["next_cursor"], "carton~12")
        self.assertEqual(
            self.get(path + "?after=carton~12").json()["items"],
            [{"pack": "carton", "factor": 24}],
        )
        self.assertEqual(
            self.get(self.prefix + "/skus/unknown/packaging").status_code, 404
        )
        self.assertEqual(
            self.get(
                self.prefix + "/suppliers", self.accounts.headers("viewer")
            ).status_code,
            403,
        )
        self.assertEqual(self.get(self.invoices + "?limit=201").status_code, 422)

    def test_same_key_after_lost_response_and_business_isolation(self):
        data = purchase()
        original = self.post(data, headers=self.buyer | {"X-Actor": "forged"})
        self.assertEqual(original.status_code, 201)
        data["lines"][0]["unit_price"] = "500.0000"
        replay = self.post(data)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json(), original.json())
        for changed in (data | {"supplier": "S2"}, data | {"invoice_ref": "NEW"}):
            self.assertEqual(self.post(changed).status_code, 409)
        self.assertEqual(self.post(data, "another").status_code, 409)
        self.assertEqual(
            self.post(data, headers=self.accounts.headers("peer")).status_code, 403
        )
        self.assertEqual(
            self.post(data, headers=self.accounts.headers("viewer")).status_code, 403
        )
        self.assertEqual(self.post(data, headers=self.other).status_code, 404)
        other_path = self.invoices.replace(str(self.a), str(self.b))
        self.assertEqual(
            self.post(data, headers=self.other, path=other_path).status_code, 201
        )
        self.assertEqual(self.get(other_path + "/" + INV_PK_001.ref).status_code, 404)
        self.assertEqual(self.count("purchase_invoice"), 1)
        with self.engine.connect() as conn:
            self.assertEqual(
                conn.scalar(
                    text(
                        "SELECT actor FROM distri.purchase_invoice WHERE business_id=:id"
                    ),
                    {"id": self.a},
                ),
                "buyer-1",
            )

    def test_invalid_catalogue_and_unexpected_fields(self):
        data = purchase()
        for field in (
            "actor",
            "posted_at",
            "line_count",
            "business_id",
            "payload_hash",
        ):
            self.assertEqual(self.post(data | {field: "do-not-echo"}).status_code, 422)
        self.assertEqual(self.post(data | {"supplier": "missing"}).status_code, 422)
        for invalid in (
            {"factor": 4},
            {"sku": "missing"},
            {"packs": True},
            {"units": 7},
            {"unit_price": 0.3},
            {"unit_price": "0.00001"},
        ):
            response = self.post(data | {"lines": [data["lines"][0] | invalid]})
            self.assertEqual(response.status_code, 422)
        self.assertEqual(self.count("purchase_invoice"), 0)
        self.assertEqual(self.post(data).status_code, 201)

    def test_concurrent_identical_postings(self):
        responses = self.race(purchase())
        self.assertEqual(sorted(r.status_code for r in responses), [200, 201])
        self.assertEqual(responses[0].json(), responses[1].json())
        self.assertEqual(self.count("purchase_invoice"), 1)
        self.assertEqual(self.count("invoice_line"), 1)

    def test_concurrent_conflicting_key(self):
        responses = self.race(purchase() | {"invoice_ref": "DIFFERENT"})
        self.assertEqual(sorted(r.status_code for r in responses), [201, 409])
        self.assertEqual(
            next(r for r in responses if r.status_code == 409).json()["error"]["code"],
            "IDEMPOTENCY_CONFLICT",
        )
        self.assertEqual(self.count("purchase_invoice"), 1)

    def race(self, second):
        barrier = Barrier(2, timeout=8)
        original = purchasing.write

        def simultaneous(*args):
            barrier.wait()
            return original(*args)

        async def concurrent():
            return await asyncio.gather(
                *(
                    self.client.post(
                        self.invoices,
                        headers=self.buyer | {"Idempotency-Key": "duplicate"},
                        json=data,
                    )
                    for data in (purchase(), second)
                )
            )

        with patch.object(purchasing, "write", side_effect=simultaneous):
            return self.run_async(concurrent())

    def test_commit_time_rejection_rolls_back_complete_request(self):
        # Install a real deferred constraint on this disposable cluster only.
        with self.cluster.admin() as conn:
            conn.execute("""CREATE FUNCTION distri.reject_commit() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'private-db-diagnostic' USING ERRCODE='23514'; END $$""")
            conn.execute("""CREATE CONSTRAINT TRIGGER reject_commit AFTER INSERT ON distri.purchase_invoice
                DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION distri.reject_commit()""")
            try:
                result = self.post(purchase())
                self.assertEqual(result.status_code, 409)
                self.assertNotIn("private-db-diagnostic", result.text)
                self.assertEqual(self.count("purchase_invoice"), 0)
                self.assertEqual(self.count("invoice_line"), 0)
            finally:
                conn.execute("DROP TRIGGER reject_commit ON distri.purchase_invoice")
                conn.execute("DROP FUNCTION distri.reject_commit()")
        self.assertEqual(self.post(purchase()).status_code, 201)

    def test_outage_and_pool_recovery(self):
        self.assertEqual(self.get(self.invoices).status_code, 200)
        self.cluster.stop()
        try:
            response = self.post(purchase())
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("postgres", response.text)
            self.assertEqual(self.get("/health/live", {}).status_code, 200)
            self.assertEqual(self.get("/health/ready", {}).status_code, 503)
        finally:
            self.cluster.start()
        with self.cluster.admin():
            self.assertEqual(self.get("/health/ready", {}).status_code, 200)
            self.assertEqual(self.post(purchase()).status_code, 201)

    def test_runtime_denials_and_setup_isolation(self):
        with self.engine.connect() as conn:
            for relation in (
                "warehouse",
                "supplier",
                "sku",
                "packaging",
                "opening_stock",
                "business",
            ):
                self.assertFalse(
                    conn.scalar(
                        text(
                            "SELECT has_any_column_privilege(current_user,:name,'INSERT')"
                        ),
                        {"name": "distri." + relation},
                    )
                )
        for sql in [
            "SELECT distri.onboard('{}')",
            "INSERT INTO distri.warehouse DEFAULT VALUES",
            "INSERT INTO distri.opening_stock (units) VALUES (10)",
        ]:
            with (
                self.assertRaises(ProgrammingError) as exc,
                self.engine.begin() as conn,
            ):
                conn.exec_driver_sql(sql)
            self.assertEqual(exc.exception.orig.sqlstate, "42501")
        setup = create_engine(self.setup_login[0].build_url(), hide_parameters=True)
        self.addCleanup(setup.dispose)
        with self.assertRaises(ProgrammingError) as exc, setup.begin() as conn:
            conn.exec_driver_sql("SELECT * FROM distri.purchase_invoice")
        self.assertEqual(exc.exception.orig.sqlstate, "42501")
        with self.cluster.admin() as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT pg_get_userbyid(proowner),prosecdef FROM pg_proc WHERE oid='distri.onboard(jsonb)'::regprocedure"
                ).fetchone(),
                ("distrisuite_owner", True),
            )

    def test_review_then_approve_exact_manifest_in_separate_setup_context(self):
        settings, cluster_id = self.setup_login
        tenant = uuid4()
        path = self.cluster.root / "manifest.json"
        path.write_text(manifest(tenant, "Onboard").model_dump_json(), encoding="utf-8")
        args = ["onboard", str(path), "--cluster", cluster_id]
        with patch.object(sys, "argv", args), redirect_stdout(StringIO()) as preview:
            self.assertEqual(main(), 0)
        fingerprint = preview.getvalue().split()[-1]
        with self.engine.connect() as conn:
            self.assertEqual(
                conn.scalar(
                    text("SELECT count(*) FROM distri.business WHERE business_id=:id"),
                    {"id": tenant},
                ),
                0,
            )
        env = {
            "DISTRI_ONBOARD_DB_" + k.upper(): str(v)
            for k, v in settings.model_dump().items()
        }
        with (
            patch.dict(os.environ, env),
            patch.object(sys, "argv", [*args, "--approve", fingerprint]),
        ):
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(main(), 0)
                self.assertEqual(main(), 0)
            self.assertIn("Already onboarded", output.getvalue())
            path.write_text(
                manifest(tenant, "Edited").model_dump_json(), encoding="utf-8"
            )
            with redirect_stderr(StringIO()):
                self.assertEqual(main(), 1)

    def test_import_atomicity_target_and_replay(self):
        self.assertFalse(apply(self.manifest, *self.setup_login))
        with self.assertRaises(ValueError):
            apply(self.manifest, self.setup_login[0], "wrong")
        changed = self.manifest.model_copy(deep=True)
        changed.openings[0].units = 77
        with self.assertRaises(IntegrityError):
            apply(changed, *self.setup_login)
        self.assertEqual(self.count("opening_stock"), 1)
        new = manifest(uuid4(), "Fresh")
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(
                sorted(pool.map(lambda _: apply(new, *self.setup_login), range(2))),
                [False, True],
            )
        # A late FK error in the database function rolls back the entire import.
        setup = create_engine(self.setup_login[0].build_url(), hide_parameters=True)
        self.addCleanup(setup.dispose)
        with self.assertRaises(IntegrityError), setup.begin() as conn:
            bad = manifest(uuid4(), "Bad")
            bad.openings[0].sku = "missing"
            conn.execute(
                text("SELECT distri.onboard(CAST(:doc AS jsonb))"),
                {"doc": bad.model_dump_json()},
            )
        with self.engine.connect() as conn:
            self.assertFalse(
                conn.scalar(
                    text(
                        "SELECT EXISTS(SELECT FROM distri.business WHERE business_id=:id)"
                    ),
                    {"id": bad.business_id},
                )
            )

    def test_b002_downgrade_reapply_and_existing_data(self):
        self.engine.dispose()
        try:
            command.downgrade(self.config, "b001")
            with self.cluster.admin() as conn:
                self.assertTrue(
                    conn.execute(
                        "SELECT has_any_column_privilege('distrisuite_app','distri.opening_stock','INSERT')"
                    ).fetchone()[0]
                )
        finally:
            command.upgrade(self.config, "head")
            grant_setup(self.cluster)
        command.upgrade(self.config, "head")
        command.check(self.config)
        self.assertEqual(self.count("opening_stock"), 1)
        with self.assertRaises(IntegrityError):
            apply(self.manifest, *self.setup_login)

    def test_schema_gate_and_privilege_drift(self):
        def rejected():
            self.assertEqual(self.get("/health/live", {}).status_code, 200)
            self.assertEqual(self.get("/health/ready", {}).status_code, 200)
            self.assertEqual(self.get(self.invoices).status_code, 503)
            self.assertEqual(self.post(purchase()).status_code, 503)

        def compatible():
            self.assertEqual(self.get(self.invoices).status_code, 200)
            self.assertEqual(self.count("purchase_invoice"), 0)

        compatible()
        with self.cluster.admin() as db:
            db.execute("CREATE ROLE drift_source NOLOGIN")
            db.execute("GRANT INSERT (units) ON distri.opening_stock TO drift_source")
            for grant, revoke in [
                (
                    "GRANT drift_source TO distrisuite_app WITH INHERIT TRUE",
                    "REVOKE drift_source FROM distrisuite_app",
                ),
                (
                    "GRANT UPDATE (name) ON distri.warehouse TO distrisuite_app",
                    "REVOKE UPDATE (name) ON distri.warehouse FROM distrisuite_app",
                ),
                (
                    "GRANT EXECUTE ON FUNCTION distri.onboard(jsonb) TO distrisuite_app",
                    "REVOKE EXECUTE ON FUNCTION distri.onboard(jsonb) FROM distrisuite_app",
                ),
                (
                    "REVOKE SELECT ON distri.sku FROM distrisuite_app",
                    "GRANT SELECT ON distri.sku TO distrisuite_app",
                ),
                (
                    "REVOKE INSERT (actor) ON distri.purchase_invoice FROM distrisuite_app",
                    "GRANT INSERT (actor) ON distri.purchase_invoice TO distrisuite_app",
                ),
            ]:
                db.execute(grant)
                try:
                    rejected()
                finally:
                    db.execute(revoke)
                compatible()
        self.engine.dispose()
        try:
            command.downgrade(self.config, "b001")
            rejected()
            self.assertEqual(self.count("purchase_invoice"), 0)
            command.downgrade(self.config, "base")
            rejected()
        finally:
            command.upgrade(self.config, "head")
            grant_setup(self.cluster)
        apply(self.manifest, *self.setup_login)
        compatible()
        self.assertEqual(self.post(purchase()).status_code, 201)

    def test_packaging_parent_with_and_without_cursor(self):
        with self.cluster.admin() as db:
            db.execute(
                "INSERT INTO distri.sku VALUES (%s,'OTHER','Test','piece')", (self.b,)
            )
        for sku in ("UNKNOWN", "OTHER"):
            for suffix in ("", "?after=carton~12"):
                self.assertEqual(
                    self.get(
                        self.prefix + f"/skus/{sku}/packaging" + suffix
                    ).status_code,
                    404,
                )
        result = self.get(self.prefix + "/skus/00001/packaging?after=carton~24")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), {"items": [], "next_cursor": None})

    def test_maximum_invoice_exact(self):
        maximum = 2147483647
        with self.cluster.admin() as db:
            db.execute(
                "INSERT INTO distri.packaging VALUES (%s,'00001','case',%s)",
                (self.a, maximum),
            )
        data = purchase()
        data["lines"] = [
            dict(
                data["lines"][0],
                pack="case",
                packs=maximum,
                factor=maximum,
                unit_price="999999999999.9999",
            )
        ] * 200
        before = self.count("inventory_movement")
        result = self.post(data)
        self.assertEqual(result.status_code, 201)
        scaled = maximum**2 * (10**16 - 1) * 200
        expected = f"{scaled // 10000}.{scaled % 10000:04d}"
        self.assertEqual(expected, "922337202826484029566279717351587.8200")
        self.assertEqual(result.json()["total"], expected)
        self.assertEqual(
            [row["units"] for row in result.json()["lines"]],
            ["4611686014132420609"] * 200,
        )
        with self.engine.connect() as conn:
            self.assertEqual(
                conn.execute(
                    text(
                        "SELECT count(*),min(units),max(units),sum(units*unit_price)::text FROM distri.invoice_line WHERE business_id=:id"
                    ),
                    {"id": self.a},
                ).one(),
                (200, maximum**2, maximum**2, expected),
            )
        self.assertEqual(self.count("inventory_movement"), before)

    def test_unrelated_unique_failure_rolls_back(self):
        with self.cluster.admin() as db:
            # Other tests share this table and may keep repeated products.
            db.execute(
                SQL(
                    "CREATE UNIQUE INDEX unrelated_line ON distri.invoice_line (business_id,invoice_ref,sku) WHERE business_id={}"
                ).format(Literal(self.a))
            )
            try:
                data = purchase()
                data["lines"] *= 2
                result = self.post(data)
                self.assertEqual(result.status_code, 500)
                self.assertEqual(result.json()["error"]["code"], "PERSISTENCE_FAILURE")
                self.assertNotIn("unrelated_line", result.text)
                self.assertEqual(self.count("purchase_invoice"), 0)
                self.assertEqual(self.count("invoice_line"), 0)
            finally:
                db.execute("DROP INDEX distri.unrelated_line")

    def test_direct_manifest_validation_and_recovery(self):
        setup = create_engine(self.setup_login[0].build_url(), hide_parameters=True)
        self.addCleanup(setup.dispose)

        def direct(data):
            with setup.begin() as conn:
                return conn.scalar(
                    text("SELECT distri.onboard(CAST(:d AS jsonb))"),
                    {"d": json.dumps(data)},
                )

        template = self.manifest.model_dump(mode="json")
        bad_cases = [
            {"currency": "XYZ"},
            {"time_zone": "Invalid/Zone"},
            {"name": " "},
            {"name": False},
            {"unexpected": 1},
            {"onboarding_hash": "x"},
            {"warehouses": [{"warehouse": "invalid/path", "name": "name"}]},
            {"suppliers": [{"supplier": "S"}]},
            {"skus": [None]},
            {"packaging": template["packaging"][:1]},
            {"warehouses": template["warehouses"] * 501},
            {"openings": None},
            {
                "openings": [
                    template["openings"][0],
                    dict(template["openings"][0], opening_ref="EXTRA"),
                ]
            },
        ]
        for key in ("warehouses", "suppliers", "skus", "packaging"):
            bad_cases.extend([{key: []}, {key: {}}, {key: template[key] * 2}])
        for key, fields in [
            (
                "packaging",
                [
                    {"factor": 0},
                    {"factor": "1"},
                    {"factor": True},
                    {"factor": 1.5},
                    {"sku": "UNKNOWN"},
                ],
            ),
            (
                "openings",
                [
                    {"units": 0},
                    {"units": "40"},
                    {"warehouse": "BAD"},
                    {"sku": "BAD"},
                    {"batch": 42},
                    {"expires_on": "2030-02-31"},
                    {"units": None},
                ],
            ),
        ]:
            bad_cases.extend(
                [
                    {key: [template[key][0] | change, *template[key][1:]]}
                    for change in fields
                ]
            )
        for i, change in enumerate([None, *bad_cases]):
            with self.subTest(index=i):
                tenant = uuid4()
                good = template | {"business_id": str(tenant)}
                bad = (
                    good | change
                    if change
                    else {
                        k: good[k]
                        for k in ("business_id", "name", "currency", "time_zone")
                    }
                )
                with self.assertRaises(DBAPIError):
                    direct(bad)
                with self.cluster.admin() as db:
                    for table in (
                        "business",
                        "warehouse",
                        "supplier",
                        "sku",
                        "packaging",
                        "opening_stock",
                    ):
                        self.assertEqual(
                            db.execute(
                                f"SELECT count(*) FROM distri.{table} WHERE business_id=%s",
                                (tenant,),
                            ).fetchone(),
                            (0,),
                        )
                self.assertTrue(direct(good))
                self.assertFalse(direct(good))
                with self.assertRaises(IntegrityError):
                    direct(good | {"name": "Changed"})
