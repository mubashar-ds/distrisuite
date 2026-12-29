"""Dedicated, synthetic setup login confined to a verified temporary cluster."""

from secrets import token_hex

from scripts.onboard_business import Manifest, SetupSettings
from scripts.provision_local_db import STATE_SQL


def close_setup(cluster):
    """Close the temporary maintenance window and recheck the original role policy."""
    with cluster.admin() as conn, conn.transaction():
        conn.execute("ALTER ROLE distrisuite_onboard NOLOGIN")
        conn.execute(
            "REVOKE EXECUTE ON FUNCTION distri.onboard(jsonb) FROM distrisuite_onboard"
        )
        conn.execute(
            "REVOKE EXECUTE ON FUNCTION pg_catalog.pg_control_system() FROM distrisuite_onboard"
        )
        conn.execute("REVOKE USAGE ON SCHEMA distri FROM distrisuite_onboard")
        conn.execute("REVOKE CONNECT ON DATABASE distrisuite FROM distrisuite_onboard")
        if conn.execute(STATE_SQL).fetchone() != ("ROLES_ENABLED",):
            raise AssertionError("Unexpected role policy after setup")


def grant_setup(cluster):
    with cluster.admin() as conn, conn.transaction():
        conn.execute(
            "GRANT EXECUTE ON FUNCTION distri.onboard(jsonb) TO distrisuite_onboard"
        )


def provision_setup(cluster):
    secret = token_hex(32)
    path = cluster.root / "setup.txt"
    path.write_text(secret, encoding="ascii")
    path.chmod(0o600)
    with cluster.admin() as conn, conn.transaction():
        cluster_id = conn.execute(
            "SELECT system_identifier::text FROM pg_control_system()"
        ).fetchone()[0]
        conn.execute("CREATE ROLE distrisuite_onboard LOGIN NOINHERIT")
        conn.pgconn.change_password(b"distrisuite_onboard", secret.encode())
        conn.execute("GRANT CONNECT ON DATABASE distrisuite TO distrisuite_onboard")
        conn.execute("GRANT USAGE ON SCHEMA distri TO distrisuite_onboard")
        conn.execute(
            "GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO distrisuite_onboard"
        )
    grant_setup(cluster)
    settings = SetupSettings(
        host="127.0.0.1",
        port=cluster.port,
        name="distrisuite",
        user="distrisuite_onboard",
        password_file=path,
    )
    return settings, cluster_id


def initial(business):
    return Manifest.model_validate(
        {
            "business_id": business,
            "name": "تجارت",
            "currency": "PKR",
            "time_zone": "Asia/Karachi",
            "warehouses": [{"warehouse": "W", "name": "مخزن"}],
            "suppliers": [{"supplier": "S", "name": "Société"}],
            "skus": [{"sku": "0000123", "product_name": "حليب", "base_unit": "piece"}],
            "packaging": [
                {"sku": "0000123", "pack": "each", "factor": 1},
                {"sku": "0000123", "pack": "carton", "factor": 12},
            ],
        }
    )
