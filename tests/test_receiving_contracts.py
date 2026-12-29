"""Browser and offline contract regressions."""

import subprocess
from datetime import UTC, datetime
from unittest import TestCase

from pydantic import BaseModel, ValidationError

from distri.api.contracts import BilledLine
from distri.api.receiving_contracts import Balance, Close, Delivery, Movement


class Sample(BaseModel):
    line: BilledLine
    stock: Balance
    moves: list[Movement]


class ReceivingContracts(TestCase):
    def test_browser_json_preserves_units_and_signed_deltas(self):
        maximum = 2147483647
        sample = Sample(
            line=BilledLine(
                line_no=1,
                sku="00001",
                pack="max",
                packs=maximum,
                factor=maximum,
                units=str(maximum**2),
                unit_price="999999999999.9999",
            ),
            stock=Balance(
                warehouse="A",
                sku="00001",
                product_name="Water",
                base_unit="bottle",
                sellable="0",
                held=str(maximum**2 * 200),
                on_site=str(maximum**2 * 200),
            ),
            moves=[
                Movement(
                    kind="sale" if n < 0 else "receipt",
                    source_ref="M",
                    line_no=i,
                    warehouse="A",
                    sku="00001",
                    batch=None,
                    expires_on=None,
                    posted_at=datetime.now(UTC),
                    sellable_delta=str(n),
                    held_delta="0",
                )
                for i, n in enumerate((0, 708, -70, 2**53 - 1, 2**53, maximum**2), 1)
            ],
        )
        subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                """
            import assert from 'node:assert/strict';
            import {readFileSync} from 'node:fs';
            const {line, stock, moves} = JSON.parse(readFileSync(0, 'utf8'));
            const max = 2147483647n ** 2n;
            assert.equal(line.units, max.toString());
            assert.equal(line.packs,2147483647);
            assert.equal(line.unit_price,'999999999999.9999');
            assert.equal(stock.on_site,(200n * max).toString());
            assert.equal(BigInt(stock.sellable)+BigInt(stock.held),BigInt(stock.on_site));
            assert.deepEqual(moves.map(m=>m.sellable_delta),
              [0n,708n,-70n,9007199254740991n,9007199254740992n,max].map(String));
            assert.ok(moves.every(m=>m.held_delta==='0'));
        """,
            ],
            input=sample.model_dump_json(),
            text=True,
            check=True,
            timeout=15,
        )

    def test_strict_quantities_and_date(self):
        line = {
            "sku": "00001",
            "pack": "case",
            "packs": 2,
            "factor": 12,
            "damaged": "0",
            "invoice_line_no": 1,
        }
        for field, values in {
            "packs": [True, False, 0, -1, 1.2, "1", 2147483648],
            "factor": [True, 0, 1.5],
            "invoice_line_no": [True, 0, -1],
            "damaged": [True, 1, "-1", "01", "1.2", None, "9" * 20],
            "expires_on": [True, 172800, "2025-02-29", "2025-01-01T00:00:00Z"],
            "batch": ["", "lot/1"],
            "supplier": ["override"],
            "units": [24],
        }.items():
            for value in values:
                with (
                    self.subTest(field=field, value=value),
                    self.assertRaises(ValidationError),
                ):
                    Delivery(
                        receipt_ref="GR", warehouse="A", lines=[line | {field: value}]
                    )

    def test_line_limits_and_server_fields(self):
        line = {
            "sku": "00001",
            "pack": "case",
            "packs": 2,
            "factor": 12,
            "damaged": "0",
            "invoice_line_no": 1,
        }
        for lines in ([], [line] * 201):
            with self.assertRaises(ValidationError):
                Delivery(receipt_ref="GR", warehouse="A", lines=lines)
        for field in (
            "actor",
            "business_id",
            "posted_at",
            "supplier",
            "invoice_ref",
            "permissions",
        ):
            with self.assertRaises(ValidationError):
                Delivery(
                    receipt_ref="GR", warehouse="A", lines=[line], **{field: "private"}
                )
            with self.assertRaises(ValidationError):
                Close(**{field: "private"})
