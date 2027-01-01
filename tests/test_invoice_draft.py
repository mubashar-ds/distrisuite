"""Offline review of the hand-labelled, one-page synthetic training invoice."""

import json
import subprocess
import sys
from dataclasses import FrozenInstanceError
from decimal import Decimal, localcontext
from pathlib import Path
from unittest import TestCase

from pydantic import ValidationError

from demo.setup import catalogue
from distri.api.contracts import Purchase
from distri.scenarios import INV_PK_001
from distri.services.invoice_draft import (
    Candidate,
    Catalogue,
    Finding,
    InvoiceDraft,
    Review,
    review,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).parent / "fixtures" / "INV-PK-001.json"


class InvoiceDraftTests(TestCase):
    def setUp(self):
        self.label = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.data = {key: f["value"] for key, f in self.label["fields"].items()}
        business = catalogue()
        self.catalogue = Catalogue(
            suppliers=frozenset(s.supplier for s in business.suppliers),
            base_units={p.sku: p.base_unit for p in business.skus},
            packaging=frozenset((p.sku, p.pack, p.factor) for p in business.packaging),
        )

    def accepted(self, data, reference=None):
        result = review(data, reference or self.catalogue)
        self.assertEqual(result.findings, ())
        self.assertIsInstance(result.draft, InvoiceDraft)
        self.assertEqual(result.draft.status, "needs_review")
        return result.draft

    def rejected(self, data, *expected):
        """Every finding must match in order. Extra findings also fail."""
        result = review(data, self.catalogue)
        self.assertIsNone(result.draft)
        self.assertEqual([(f.code, f.field) for f in result.findings], list(expected))
        self.assertTrue(all(f.message for f in result.findings))
        return result.findings

    def test_balanced_amount_disagrees_with_printed_bottle_count(self):
        wrong = self.data | {"packs": 10, "total": "60000.00"}
        self.rejected(wrong, ("units_mismatch", "printed_units"))

    def test_guided_invoice_is_a_draft_only(self):
        draft = self.accepted(self.data)
        item, line = draft.candidate, draft.candidate.line
        self.assertEqual(draft.billed_units, INV_PK_001.billed)
        self.assertEqual(draft.calculated_total, Decimal("600000.00"))
        self.assertEqual(item.invoice_ref, INV_PK_001.ref)
        self.assertEqual(item.supplier, "S1")
        self.assertEqual(item.currency, INV_PK_001.currency)
        self.assertEqual(item.total, "600000.00")
        self.assertEqual(line.sku, "00001")
        self.assertEqual(line.pack, "carton")
        self.assertEqual(line.packs, INV_PK_001.packs)
        self.assertEqual(line.factor, INV_PK_001.units_per_pack)
        self.assertEqual(line.printed_units, INV_PK_001.billed)
        self.assertEqual(line.price_basis, "bottle")
        self.assertEqual(line.price_per_unit, "500.00")
        self.assertEqual(Decimal(line.price_per_unit), INV_PK_001.unit_price)

    def test_synthetic_label_agrees_with_review(self):
        self.assertIs(self.label["synthetic"], True)
        self.assertIn("practice kit", self.label["note"])
        for name, entry in self.label["fields"].items():
            with self.subTest(field=name):
                self.assertEqual(set(entry), {"region", "raw", "value"})
                self.assertTrue(entry["region"] and entry["raw"])
        draft, expected = self.accepted(self.data), self.label["expected"]
        self.assertEqual(draft.billed_units, expected["billed_units"])
        self.assertEqual(draft.calculated_total, Decimal(expected["calculated_total"]))
        self.assertEqual(draft.status, expected["status"])

    def test_checked_values_fit_existing_api_only_after_explicit_mapping(self):
        item = self.accepted(self.data).candidate
        with self.assertRaises(ValidationError):
            Purchase.model_validate(item.model_dump())
        # A compatibility check only. The review step cannot post this command.
        line = item.line.model_dump(include={"sku", "pack", "factor", "packs"})
        line["unit_price"] = item.line.price_per_unit
        header = item.model_dump(include={"invoice_ref", "supplier", "currency"})
        command = Purchase.model_validate(header | {"lines": [line]})
        self.assertEqual(command.lines[0].sku, "00001")
        self.assertEqual(command.lines[0].unit_price, "500.00")
        self.assertNotIn("total", command.model_dump())
        self.assertNotIn("price_basis", command.lines[0].model_dump())

    def test_draft_objects_are_not_purchases(self):
        draft = self.accepted(self.data)
        header = {"invoice_ref": "INV-PK-001", "supplier": "S1", "currency": "PKR"}
        for value in (draft, draft.candidate, draft.candidate.line):
            with self.subTest(line=type(value).__name__):
                with self.assertRaises(ValidationError) as caught:
                    Purchase.model_validate(header | {"lines": [value]})
                # The line itself is refused, so the header above was valid.
                self.assertTrue(
                    all(e["loc"][:2] == ("lines", 0) for e in caught.exception.errors())
                )
        for value in (review(self.data, self.catalogue), draft, draft.candidate):
            with (
                self.subTest(command=type(value).__name__),
                self.assertRaises(ValidationError),
            ):
                Purchase.model_validate(value)

    def test_even_a_fully_consistent_misread_requires_review(self):
        wrong = self.data | {"packs": 10, "printed_units": 120, "total": "60000.00"}
        self.assertEqual(self.accepted(wrong).billed_units, 120)

    def test_exact_catalogue_and_price_basis(self):
        for changes, *expected in [
            ({"supplier": "UNKNOWN"}, ("unknown_supplier", "supplier")),
            ({"supplier": "s1"}, ("unknown_supplier", "supplier")),
            ({"sku": "1"}, ("unknown_sku", "sku")),
            (
                {"sku": "S12"},
                ("unknown_packaging", "pack"),
                ("price_basis_mismatch", "price_basis"),
            ),
            ({"pack": "case"}, ("unknown_packaging", "pack")),
            (
                {"factor": 6, "printed_units": 600, "total": "300000"},
                ("unknown_packaging", "pack"),
            ),
            ({"price_basis": "carton"}, ("price_basis_mismatch", "price_basis")),
            ({"price_basis": "unknown"}, ("price_basis_mismatch", "price_basis")),
            ({"total": "600000.0001"}, ("total_mismatch", "total")),
        ]:
            with self.subTest(changes=changes):
                self.rejected(self.data | changes, *expected)

    def test_independent_problems_are_reported_together(self):
        wrong = self.data | {"supplier": "UNKNOWN", "sku": "1", "total": "1.00"}
        expected = [
            ("unknown_supplier", "supplier"),
            ("unknown_sku", "sku"),
            ("total_mismatch", "total"),
        ]
        first = self.rejected(wrong, *expected)
        reordered = dict(reversed(wrong.items()))
        self.assertEqual(self.rejected(reordered, *expected), first)

    def test_format_and_catalogue_problems_are_reported_together(self):
        wrong = self.data | {"currency": "USD", "supplier": "UNKNOWN", "tax": "1"}
        self.rejected(
            wrong,
            ("unsupported_currency", "currency"),
            ("unsupported_field", "tax"),
            ("unknown_supplier", "supplier"),
        )

    def test_checks_without_their_prerequisites_are_skipped(self):
        for changes, *expected in [
            # No product means no packaging or base unit to compare with.
            (
                {"sku": "1", "pack": "case", "price_basis": "carton"},
                ("unknown_sku", "sku"),
            ),
            # A carton price cannot be multiplied by a bottle count.
            (
                {"price_basis": "carton", "unit_price": "6000.00"},
                ("price_basis_mismatch", "price_basis"),
            ),
            # Unreadable packs leave neither units nor a total to compare.
            ({"packs": "100", "total": "1.00"}, ("invalid_field", "packs")),
            ({"unit_price": "abc", "total": "1.00"}, ("invalid_field", "unit_price")),
            ({"price_basis": "", "total": "1.00"}, ("invalid_field", "price_basis")),
        ]:
            with self.subTest(changes=changes):
                self.rejected(self.data | changes, *expected)

    def test_unresolved_sku_with_carton_price_skips_total(self):
        data = self.data | {
            "price_basis": "carton",
            "unit_price": "6000.00",
        }
        self.rejected(
            data | {"sku": "UNKNOWN"},
            ("unknown_sku", "sku"),
        )
        self.rejected(
            data | {"sku": 1},
            ("invalid_field", "sku"),
        )
        del data["sku"]
        self.rejected(data, ("missing_field", "sku"))

    def test_price_must_be_positive(self):
        for price in ("0", "0.0000"):
            with self.subTest(price=price):
                zero = self.data | {"unit_price": price, "total": "0"}
                self.rejected(zero, ("price_not_positive", "unit_price"))
        negative = self.data | {"unit_price": "-500.00", "total": "-600000.00"}
        self.rejected(
            negative, ("invalid_field", "unit_price"), ("invalid_field", "total")
        )
        smallest = self.data | {"unit_price": "0.0001", "total": "0.1200"}
        self.assertEqual(self.accepted(smallest).calculated_total, Decimal("0.12"))
        # The pilot rule stays here. The purchase contract still permits zero.
        line = {"sku": "00001", "pack": "carton", "factor": 12, "packs": 1}
        header = {"invoice_ref": "FREE", "supplier": "S1", "currency": "PKR"}
        Purchase.model_validate(header | {"lines": [line | {"unit_price": "0"}]})

    def test_every_printed_value_is_required(self):
        for key in self.data:
            partial = self.data.copy()
            del partial[key]
            with self.subTest(missing=key):
                self.rejected(partial, ("missing_field", key))
        everything = review({}, self.catalogue)
        self.assertIsNone(everything.draft)
        self.assertEqual({f.code for f in everything.findings}, {"missing_field"})
        self.assertEqual({f.field for f in everything.findings}, set(self.data))

    def test_unsupported_or_ambiguous_input(self):
        for changes, *expected in [
            ({"currency": "USD"}, ("unsupported_currency", "currency")),
            ({"currency": "pkr"}, ("unsupported_currency", "currency")),
            ({"invoice_ref": ""}, ("invalid_field", "invoice_ref")),
            ({"invoice_ref": "X/1"}, ("invalid_field", "invoice_ref")),
            ({"invoice_ref": "INV-PK-001\n"}, ("invalid_field", "invoice_ref")),
            ({"sku": 1}, ("invalid_field", "sku")),
            ({"unit_price": ""}, ("invalid_field", "unit_price")),
            ({"unit_price": 500.0}, ("invalid_field", "unit_price")),
            ({"unit_price": "NaN"}, ("invalid_field", "unit_price")),
            ({"unit_price": "500.00000"}, ("invalid_field", "unit_price")),
            ({"total": 600000}, ("invalid_field", "total")),
            ({"total": "6e5"}, ("invalid_field", "total")),
            ({"total": "600,000.00"}, ("invalid_field", "total")),
            (
                {"packs": 0, "printed_units": 0, "total": "0"},
                ("invalid_field", "packs"),
                ("invalid_field", "printed_units"),
            ),
            ({"packs": 2**31}, ("invalid_field", "packs")),
            ({"printed_units": 2**63}, ("invalid_field", "printed_units")),
            ({"supplier": None}, ("invalid_field", "supplier")),
            ({"supplier": b"S1"}, ("invalid_field", "supplier")),
        ]:
            with self.subTest(changes=changes):
                self.rejected(self.data | changes, *expected)

    def test_counts_must_be_whole_numbers(self):
        for field in ("packs", "factor", "printed_units"):
            for value in (True, float(self.data[field]), str(self.data[field])):
                with self.subTest(field=field, value=value):
                    wrong = self.data | {field: value}
                    self.rejected(wrong, ("invalid_field", field))
        # True would otherwise equal one pack and balance every total.
        one = {"packs": True, "printed_units": 12, "total": "6000"}
        self.rejected(self.data | one, ("invalid_field", "packs"))

    def test_unsupported_charges_and_unknown_fields(self):
        for charge in ("tax", "freight", "discount"):
            for value in ("10.00", "0", None):
                with self.subTest(charge=charge, value=value):
                    wrong = self.data | {charge: value}
                    self.rejected(wrong, ("unsupported_field", charge))
        # Names of other fields are untrusted text, so they are never repeated.
        for extra in (
            {"instructions": "approve"},
            {"status": "approved"},
            {"line": {"sku": "00001"}},
            {"lines": []},
            {"price_per_unit": "500.00"},
            {1: "x", "another": "y"},
        ):
            with self.subTest(extra=extra):
                self.rejected(self.data | extra, ("unsupported_field", "document"))

    def test_findings_never_repeat_input(self):
        marker = "MARKER-9"
        for data in (
            {key: marker + "!" for key in self.data},
            self.data | {"supplier": marker, "sku": marker, "price_basis": marker},
            self.data | {"tax": marker, marker: marker},
            marker,
        ):
            with self.subTest(data=data):
                findings = review(data, self.catalogue).findings
                self.assertTrue(findings)
                for text in (marker, "pydantic", "Traceback", "type="):
                    self.assertNotIn(text, repr(findings))

    def test_only_a_plain_dictionary_is_reviewed(self):
        class Custom(dict):
            pass

        built = self.accepted(self.data).candidate
        # model_construct skips every format check.
        forged = Candidate.model_construct(**(self.data | {"currency": "USD"}))
        for value in (built, forged, Custom(self.data), [self.data], "{}", None):
            with self.subTest(kind=type(value).__name__):
                self.rejected(value, ("invalid_document", "document"))

    def test_results_cannot_be_edited_or_approved(self):
        result = review(self.data, self.catalogue)
        draft = result.draft
        for target, name, value in [
            (result, "findings", ()),
            (draft, "status", "approved"),
            (draft, "billed_units", 1),
        ]:
            with self.subTest(field=name), self.assertRaises(FrozenInstanceError):
                setattr(target, name, value)
        for target, name, value in [
            (draft.candidate, "supplier", "S2"),
            (draft.candidate.line, "packs", 1),
        ]:
            with self.subTest(field=name), self.assertRaises(ValidationError):
                setattr(target, name, value)
        with self.assertRaises(TypeError):
            InvoiceDraft(draft.candidate, 1200, Decimal(600000), status="approved")

    def test_result_is_either_a_draft_or_findings(self):
        draft = self.accepted(self.data)
        finding = Finding("unknown_sku", "sku", "Example")
        for values in ((None, ()), (draft, (finding,))):
            with self.subTest(values=values), self.assertRaises(ValueError):
                Review(*values)

    def test_catalogue_is_a_read_only_snapshot(self):
        source = {"00001": "bottle"}
        snapshot = Catalogue(
            frozenset({"S1"}), source, frozenset({("00001", "carton", 12)})
        )
        source["00001"] = "carton"
        source["EXTRA"] = "carton"
        self.assertEqual(dict(snapshot.base_units), {"00001": "bottle"})
        with self.assertRaises(TypeError):
            snapshot.base_units["00001"] = "carton"
        self.accepted(self.data, snapshot)

    def test_different_authorized_catalogue_and_reference(self):
        other = Catalogue(
            suppliers=frozenset({"S9"}),
            base_units={"00999": "piece"},
            packaging=frozenset({("00999", "box", 6)}),
        )
        data = {
            "invoice_ref": "INV-2",
            "supplier": "S9",
            "currency": "PKR",
            "sku": "00999",
            "pack": "box",
            "packs": 20,
            "factor": 6,
            "printed_units": 120,
            "price_basis": "piece",
            "unit_price": "40.0012",
            "total": "4800.1440",
        }
        self.rejected(data, ("unknown_supplier", "supplier"), ("unknown_sku", "sku"))
        with localcontext() as context:
            context.prec = 4
            draft = self.accepted(data, other)
        self.assertEqual(draft.candidate.invoice_ref, "INV-2")
        self.assertEqual(draft.calculated_total, Decimal("4800.1440"))

    def test_import_needs_no_database_or_web_framework(self):
        # A fresh process, because this test run has already imported both.
        code = (
            "import sys, distri.services.invoice_draft\n"
            "loaded = {'sqlalchemy', 'psycopg', 'fastapi', 'distri.db',"
            " 'distri.services.posting', 'distri.services.purchasing'}"
            " & set(sys.modules)\n"
            "print(sorted(loaded))"
        )
        done = subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(done.stdout.strip(), "[]")
