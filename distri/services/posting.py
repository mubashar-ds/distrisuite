"""Atomic document writes with bounded retry and fresh authorized reconciliation."""

import hashlib
import json
import logging
import random
import time
from collections.abc import Callable
from uuid import UUID

from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from distri.api.errors import Problem

log = logging.getLogger("distri.operations")


def digest(version: str, business: UUID, payload: dict) -> str:
    canonical = json.dumps(
        [version, str(business), payload], sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def post[T](
    factory: sessionmaker,
    request_id: str,
    *,
    table: str,
    replay: Callable[[Session], T | None],
    write: Callable[[Session], T],
) -> tuple[T, bool]:
    references = {f"pk_{table}"}
    if table == "receipt":
        references.add("uq_receipt_business_id_receipt_ref_invoice_ref")
    key_constraint = f"uq_{table}_business_id_request_key"
    deadline = time.monotonic() + 12
    for attempt in range(1, 4):
        if attempt > 1 and time.monotonic() >= deadline:
            raise Problem(503, "RETRY_EXHAUSTED")
        committing = False
        try:
            with factory.begin() as session:
                result = replay(session)
                if result is not None:
                    return result, False
                result = write(session)
                committing = True
            return result, True
        except DBAPIError as error:
            state = getattr(error.orig, "sqlstate", None)
            diag = getattr(error.orig, "diag", None)
            physical = table in ("sale", "customer_return")
            if state == "23505":
                constraint = getattr(diag, "constraint_name", None)
                if physical and (
                    getattr(diag, "schema_name", None) != "distri"
                    or getattr(diag, "table_name", None) != table
                ):
                    raise Problem(500, "PERSISTENCE_FAILURE") from None
                if constraint not in references and constraint != key_constraint:
                    raise Problem(500, "PERSISTENCE_FAILURE") from None
                if time.monotonic() >= deadline:
                    raise Problem(503, "RETRY_EXHAUSTED") from None
                # The failed transaction has already been rolled back and closed.
                try:
                    with factory.begin() as fresh:
                        winner = replay(fresh)
                        if winner is not None:
                            return winner, False
                except SQLAlchemyError:
                    raise Problem(503, "DATABASE_UNAVAILABLE") from None
                if (table == "receipt" or physical) and constraint == key_constraint:
                    # A previous destination may be outside the current grant.
                    raise Problem(409, "IDEMPOTENCY_CONFLICT") from None
                if constraint in references:
                    if table == "delivery_closure":
                        raise Problem(409, "DELIVERY_CLOSED") from None
                    raise Problem(409, "DUPLICATE_REFERENCE") from None
                raise Problem(500, "PERSISTENCE_FAILURE") from None
            if state in ("23503", "23514") and physical:
                # b001 raises unnamed violations. Only these two guard failures
                # are expected after catalogue and sold-line validation.
                code = {
                    (
                        "sale",
                        "Insufficient sellable stock",
                    ): "INSUFFICIENT_SELLABLE_STOCK",
                    ("customer_return", "Return exceeds sale"): "EXCESS_RETURN",
                }.get((table, getattr(diag, "message_primary", None)))
                context = getattr(diag, "context", None) or ""
                if (
                    state == "23514"
                    and code
                    and context.startswith(
                        (
                            "PL/pgSQL function distri.guard_posting() ",
                            "PL/pgSQL function guard_posting() ",
                        )
                    )
                ):
                    raise Problem(409, code) from None
                raise Problem(500, "PERSISTENCE_FAILURE") from None
            if state == "23514" and table == "receipt":
                # b001 guard_posting raises unnamed check violations.
                message = getattr(
                    getattr(error.orig, "diag", None), "message_primary", None
                )
                if message == "Delivery closed":
                    raise Problem(409, "DELIVERY_CLOSED") from None
                if message == "Receipt exceeds billing":
                    raise Problem(409, "EXCESS_RECEIPT") from None
            if state in ("23503", "23514"):
                raise Problem(409, "DOCUMENT_REJECTED") from None
            if state in ("40P01", "40001"):
                delay = random.uniform(0.01, 0.05) * attempt
                if attempt < 3 and time.monotonic() + delay < deadline:
                    log.info(
                        "retry_transaction",
                        extra={"request_id": request_id, "attempt": attempt},
                    )
                    time.sleep(delay)
                    continue
                raise Problem(503, "RETRY_EXHAUSTED") from None
            if committing and (
                not state or state.startswith("08") or error.connection_invalidated
            ):
                raise Problem(503, "COMMIT_UNKNOWN") from None
            raise Problem(503, "DATABASE_UNAVAILABLE") from None
        except SQLAlchemyError:
            raise Problem(
                503, "COMMIT_UNKNOWN" if committing else "DATABASE_UNAVAILABLE"
            ) from None
    raise AssertionError("Unreachable")
