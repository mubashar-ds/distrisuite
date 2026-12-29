"""Validate a complete initial import before opening a separate administrative session."""

import argparse
import hashlib
import json
import sys
from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, model_validator
from pydantic_settings import SettingsConfigDict
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from distri.api.contracts import Code, Contract, Count, Currency
from distri.db.config import _DatabaseSettings


class SetupSettings(_DatabaseSettings):
    model_config = SettingsConfigDict(env_prefix="DISTRI_ONBOARD_DB_")
    user: Literal["distrisuite_onboard"]
    host: Literal["127.0.0.1"]
    name: Literal["distrisuite"]
    port: int = Field(strict=True, ge=1, le=65535)


Name = Annotated[
    str, Field(min_length=1, max_length=200, pattern=r"^\S(?:[^\x00-\x1f]*\S)?$")
]


class Warehouse(Contract):
    warehouse: Code
    name: Name


class Supplier(Contract):
    supplier: Code
    name: Name


class Product(Contract):
    sku: Code
    product_name: Name
    base_unit: Code


class Version(Contract):
    sku: Code
    pack: Code
    factor: Count


class Opening(Contract):
    opening_ref: Code
    warehouse: Code
    sku: Code
    units: int = Field(strict=True, gt=0, le=2**63 - 1)
    batch: Code | None = None
    expires_on: date | None = None


class Manifest(Contract):
    business_id: UUID
    name: Name
    time_zone: Name
    currency: Currency
    warehouses: list[Warehouse] = Field(min_length=1, max_length=1000)
    suppliers: list[Supplier] = Field(min_length=1, max_length=10000)
    skus: list[Product] = Field(min_length=1, max_length=10000)
    packaging: list[Version] = Field(min_length=1, max_length=50000)
    openings: list[Opening] = Field(default_factory=list, max_length=50000)

    @model_validator(mode="after")
    def consistent(self):
        try:
            ZoneInfo(self.time_zone)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError("Unknown time zone") from None
        warehouses = {w.warehouse for w in self.warehouses}
        skus = {s.sku for s in self.skus}
        if (
            len(warehouses) != len(self.warehouses)
            or len(skus) != len(self.skus)
            or len({s.supplier for s in self.suppliers}) != len(self.suppliers)
            or len({(p.sku, p.pack, p.factor) for p in self.packaging})
            != len(self.packaging)
            or len({o.opening_ref for o in self.openings}) != len(self.openings)
            or len({(o.warehouse, o.sku, o.batch, o.expires_on) for o in self.openings})
            != len(self.openings)
        ):
            raise ValueError("Duplicate initial record")
        if {p.sku for p in self.packaging} != skus or any(
            p.pack == "each" and p.factor != 1 for p in self.packaging
        ):
            raise ValueError("Invalid packaging")
        if any(
            o.sku not in skus or o.warehouse not in warehouses for o in self.openings
        ):
            raise ValueError("Unknown opening target")
        return self


def apply(manifest: Manifest, settings: SetupSettings, expected_cluster: str) -> bool:
    engine = create_engine(
        settings.build_url(),
        poolclass=NullPool,
        hide_parameters=True,
        connect_args={
            "hostaddr": "127.0.0.1",
            "options": "-c statement_timeout=30000 -c lock_timeout=3000",
        },
    )
    try:
        with engine.begin() as conn:
            identity = conn.exec_driver_sql(
                "SELECT current_database(), session_user, current_user, system_identifier::text "
                "FROM pg_catalog.pg_control_system()"
            ).one()
            if tuple(identity) != (
                settings.name,
                settings.user,
                settings.user,
                expected_cluster,
            ):
                raise ValueError("Wrong onboarding target")
            return conn.scalar(
                text("SELECT distri.onboard(CAST(:manifest AS jsonb))"),
                {"manifest": manifest.model_dump_json()},
            )
    finally:
        engine.dispose()


def unique_fields(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("Duplicate input keys")
    return dict(pairs)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--cluster", required=True)
    parser.add_argument("--approve", help="Reviewed target and manifest fingerprint")
    args = parser.parse_args()
    try:
        manifest = Manifest.model_validate(
            json.loads(
                args.manifest.read_text(encoding="utf-8"),
                object_pairs_hook=unique_fields,
            )
        )
        fingerprint = hashlib.sha256(
            (args.cluster + "\n" + manifest.model_dump_json()).encode()
        ).hexdigest()
        if not args.approve:
            print(
                f"Validated {manifest.business_id}, {len(manifest.openings)} openings, {sum(o.units for o in manifest.openings)} units. Review fingerprint {fingerprint}"
            )
            return 0
        if args.approve != fingerprint:
            raise ValueError("Review mismatch")
        created = apply(manifest, SetupSettings(), args.cluster)
        print("Business created." if created else "Already onboarded.")
        return 0
    except (OSError, ValueError, SQLAlchemyError, RecursionError):
        print(
            "Onboarding unsuccessful. Verify target, input and permissions before retrying the same manifest.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
