"""Provision only a new disposable database, with no ambient connection settings."""

import asyncio
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from alembic import command
from alembic.config import Config

from demo.populated import expand, populate
from distri.scenarios import INV_PK_001
from integration.cluster import BIN, Cluster
from integration.onboarding import close_setup, provision_setup
from scripts.onboard_business import Manifest, apply

ROOT = Path(__file__).resolve().parents[1]


def catalogue(*, populated=False):
    data = {
        "business_id": uuid4(),
        "name": "Indus Distribution",
        "currency": "PKR",
        "time_zone": "Asia/Karachi",
        "warehouses": [
            {"warehouse": "A", "name": "Karachi Central"},
            {"warehouse": "B", "name": "Lahore North"},
        ],
        "suppliers": [
            {"supplier": "S1", "name": "Mehran Beverages"},
            {"supplier": "S2", "name": "Orchard Wholesale"},
        ],
        "skus": [
            {
                "sku": "00001",
                "product_name": "Spring water · 500 ml",
                "base_unit": "bottle",
            },
            {"sku": "S12", "product_name": "Bar soap · 120 g", "base_unit": "bar"},
        ],
        "packaging": [
            {"sku": "00001", "pack": "carton", "factor": INV_PK_001.units_per_pack},
            {"sku": "00001", "pack": "each", "factor": 1},
            {"sku": "S12", "pack": "each", "factor": 1},
        ],
    }
    if populated:
        expand(data)
    return Manifest.model_validate(data)


def prepare(cluster, *, populated=False):
    command.upgrade(Config(ROOT / "alembic.ini"), "head")
    business = catalogue(populated=populated)
    login = provision_setup(cluster)
    try:
        if not apply(business, *login):
            raise RuntimeError("Expected a fresh business")
    finally:
        close_setup(cluster)
    if populated:
        asyncio.run(populate(business))
    return business


@contextmanager
def isolated_business(*, populated=False):
    """Entrypoint for one foreground process. Stop before removing any files."""
    if not BIN or not Path(BIN).is_absolute():
        raise RuntimeError(
            "Set DISTRI_TEST_PG_BIN to an absolute PostgreSQL 18 bin path."
        )
    for name in list(os.environ):
        if name.upper().startswith(("PG", "DISTRI_")):
            del os.environ[name]
    temp = TemporaryDirectory(prefix="distri-demo-", delete=False)
    root = Path(temp.name).resolve()
    cluster = None
    try:
        cluster = Cluster(root)
        cluster.initialize()
        yield prepare(cluster, populated=populated)
    finally:
        if cluster is not None and (root / "data/postmaster.pid").exists():
            cluster.stop()
        temp.cleanup()
