"""Offline checks for a single invoice line. No extraction, approval or posting."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from types import MappingProxyType
from typing import Literal

from pydantic import ConfigDict, Field, ValidationError

from distri.api.contracts import Code, Contract, Count, Price

HEADER = {
    "invoice_ref": "invoice reference",
    "supplier": "supplier code",
    "currency": "currency",
    "total": "invoice total",
}
LINE = {
    "sku": "SKU",
    "pack": "pack",
    "packs": "number of packs",
    "factor": "units per pack",
    "printed_units": "printed total units",
    "price_basis": "price basis",
    "unit_price": "unit price",
}
LABELS = HEADER | LINE
CHARGES = ("tax", "freight", "discount")


@dataclass(frozen=True)
class Catalogue:
    """Facts supplied separately by the caller for one authorized business."""

    suppliers: frozenset[str]
    base_units: Mapping[str, str]
    packaging: frozenset[tuple[str, str, int]]

    def __post_init__(self):
        # Copy first, so later changes to the caller's dictionary have no effect.
        snapshot = MappingProxyType(dict(self.base_units))
        object.__setattr__(self, "base_units", snapshot)


class CandidateLine(Contract):
    """Purchase.lines reads attributes, so this must never offer unit_price."""

    model_config = ConfigDict(strict=True, frozen=True)
    sku: Code
    pack: Code
    packs: Count
    factor: Count
    printed_units: int = Field(gt=0, le=2**63 - 1)
    price_basis: Code
    price_per_unit: Price = Field(validation_alias="unit_price")


class Candidate(Contract):
    """Normalized fields from the first supported digital layout."""

    model_config = ConfigDict(strict=True, frozen=True)
    invoice_ref: Code
    supplier: Code
    currency: Literal["PKR"]
    line: CandidateLine
    total: Price


@dataclass(frozen=True)
class InvoiceDraft:
    candidate: Candidate
    billed_units: int
    calculated_total: Decimal
    status: Literal["needs_review"] = field(default="needs_review", init=False)


@dataclass(frozen=True)
class Finding:
    """Code and field are stable for programs. The message is for people."""

    code: str
    field: str
    message: str


@dataclass(frozen=True)
class Review:
    """Either a draft for a person to review, or the reasons there is none."""

    draft: InvoiceDraft | None
    findings: tuple[Finding, ...] = ()

    def __post_init__(self):
        if (self.draft is None) != bool(self.findings):
            raise ValueError("A review has either a draft or findings")


def amount(units: int, price: str) -> Decimal:
    # Match the precision used by purchasing.document, independent of the caller.
    with localcontext() as context:
        context.prec = 48
        return units * Decimal(price)


def read_fields(data: dict) -> tuple[Candidate | None, list[Finding]]:
    """Check each field by itself. Never copy input or Pydantic text into a finding."""
    known = {key: data[key] for key in HEADER if key in data}
    known["line"] = {key: data[key] for key in LINE if key in data}
    candidate, findings = None, []
    try:
        candidate = Candidate.model_validate(known)
    except ValidationError as error:
        for problem in error.errors():
            name = problem["loc"][-1]
            if problem["type"] == "missing":
                code, message = "missing_field", f"Add the {LABELS[name]}."
            elif name == "currency":
                code, message = "unsupported_currency", "Only PKR is supported."
            else:
                code = "invalid_field"
                message = f"Check the format of the {LABELS[name]}."
            findings.append(Finding(code, name, message))
    for charge in CHARGES:
        if charge in data:
            message = f"Invoices with {charge} are not supported."
            findings.append(Finding("unsupported_field", charge, message))
    if data.keys() - LABELS.keys() - set(CHARGES):
        message = "The invoice contains fields that are not supported."
        findings.append(Finding("unsupported_field", "document", message))
    return candidate, findings


def compare(values: dict, catalogue: Catalogue) -> list[Finding]:
    """Compare readable values with the catalogue and with each other."""
    findings = []

    def report(code, name, message):
        findings.append(Finding(code, name, message))

    if "supplier" in values and values["supplier"] not in catalogue.suppliers:
        report("unknown_supplier", "supplier", "The supplier is not in the catalogue.")

    price_usable = {"unit_price", "price_basis"} <= values.keys()
    sku = values.get("sku")
    if sku is not None and sku not in catalogue.base_units:
        report("unknown_sku", "sku", "The SKU is not in the catalogue.")
    elif sku is not None:
        if {"pack", "factor"} <= values.keys() and (
            (sku, values["pack"], values["factor"]) not in catalogue.packaging
        ):
            message = "This pack and units per pack are not registered for the SKU."
            report("unknown_packaging", "pack", message)
        base_unit = catalogue.base_units[sku]
        if "price_basis" in values and values["price_basis"] != base_unit:
            message = "The price must be for one base unit of the product."
            report("price_basis_mismatch", "price_basis", message)
            price_usable = False

    # A price for a whole pack cannot be multiplied by its individual units.
    if (
        sku not in catalogue.base_units
        and values.get("factor", 1) > 1
        and values.get("price_basis") == values.get("pack")
    ):
        price_usable = False

    if "unit_price" in values and Decimal(values["unit_price"]) <= 0:
        message = "The unit price must be greater than zero."
        report("price_not_positive", "unit_price", message)
        price_usable = False

    if {"packs", "factor"} <= values.keys():
        units = values["packs"] * values["factor"]
        if "printed_units" in values and values["printed_units"] != units:
            message = "The printed units do not equal packs times units per pack."
            report("units_mismatch", "printed_units", message)
        if (
            price_usable
            and "total" in values
            and amount(units, values["unit_price"]) != Decimal(values["total"])
        ):
            message = "The printed total does not equal units times unit price."
            report("total_mismatch", "total", message)
    return findings


def review(data: dict, catalogue: Catalogue) -> Review:
    """Check consistency only. Even a balanced draft needs source comparison."""
    # An exact type check. Prebuilt models and subclasses could skip the checks.
    if type(data) is not dict:
        message = "The invoice must be a plain dictionary of fields."
        return Review(None, (Finding("invalid_document", "document", message),))

    candidate, findings = read_fields(data)
    unreadable = {finding.field for finding in findings}
    values = {key: data[key] for key in LABELS if key not in unreadable}
    findings += compare(values, catalogue)
    if candidate is None or findings:
        return Review(None, tuple(findings))

    line = candidate.line
    units = line.packs * line.factor
    draft = InvoiceDraft(candidate, units, amount(units, line.price_per_unit))
    return Review(draft)
