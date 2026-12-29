"""Read the existing invoker views. One statement per report or inventory page."""

from decimal import Decimal, localcontext

from pydantic import AwareDatetime, TypeAdapter, ValidationError
from sqlalchemy import and_, func, select, tuple_

from distri.api import receiving_contracts as c
from distri.api.contracts import Code, Count, Page
from distri.api.errors import Problem
from distri.db.models import SKU, InventoryMovement, StockBalance, SupplierDiscrepancy


def page(session, query, keys, codec, after, limit, convert):
    if after:
        try:
            position = codec.validate_json(after, strict=True)
        except ValidationError:
            raise Problem(422, "INVALID_CURSOR") from None
        query = query.where(tuple_(*keys) > position)
    rows = session.execute(query.order_by(*keys).limit(limit + 1)).all()
    items = [convert(row) for row in rows[:limit]]
    cursor = None
    if len(rows) > limit:
        cursor = codec.dump_json(
            tuple(getattr(items[-1], k.key) for k in keys)
        ).decode()
    return Page(items=items, next_cursor=cursor)


def scoped(query, view, access, warehouse, sku):
    assigned = access.grant.warehouses
    if warehouse is not None and warehouse not in assigned:
        raise Problem(404, "NOT_FOUND")
    query = query.where(
        view.business_id == access.business_id, view.warehouse.in_(assigned)
    )
    if warehouse:
        query = query.where(view.warehouse == warehouse)
    if sku:
        query = query.where(view.sku == sku)
    return query


balance_cursor = TypeAdapter(tuple[Code, Code])
movement_cursor = TypeAdapter(tuple[AwareDatetime, c.Kind, Code, Count])
report_cursor = TypeAdapter(tuple[Code, Count])


def balances(session, access, warehouse, sku, after, limit):
    b = StockBalance
    query = select(b, SKU.product_name, SKU.base_unit).join(
        SKU, and_(SKU.business_id == b.business_id, SKU.sku == b.sku)
    )
    query = scoped(query, b, access, warehouse, sku)

    def balance(row):
        stock, name, unit = row
        if int(stock.sellable) + int(stock.held) != stock.on_site:
            raise Problem(503, "INCONSISTENT_BALANCE")
        return c.Balance(
            warehouse=stock.warehouse,
            sku=stock.sku,
            product_name=name,
            base_unit=unit,
            sellable=str(stock.sellable),
            held=str(stock.held),
            on_site=str(stock.on_site),
        )

    return page(
        session, query, (b.warehouse, b.sku), balance_cursor, after, limit, balance
    )


def movements(session, access, warehouse, sku, kind, start, end, after, limit):
    m = InventoryMovement
    query = select(
        m.posted_at,
        m.kind,
        m.source_ref,
        m.line_no,
        m.warehouse,
        m.sku,
        m.batch,
        m.expires_on,
        m.sellable_delta,
        m.held_delta,
    )
    query = scoped(query, m, access, warehouse, sku)
    if kind:
        query = query.where(m.kind == kind)
    if start and end and start >= end:
        raise Problem(422, "INVALID_INTERVAL")
    if start:
        query = query.where(m.posted_at >= start)
    if end:
        query = query.where(m.posted_at < end)

    def movement(row):
        return c.Movement(
            **(
                row._asdict()
                | {
                    "sellable_delta": str(row.sellable_delta),
                    "held_delta": str(row.held_delta),
                }
            )
        )

    return page(
        session,
        query,
        (m.posted_at, m.kind, m.source_ref, m.line_no),
        movement_cursor,
        after,
        limit,
        movement,
    )


def money(value):
    return format(value, ".4f")


def exposure(row):
    with localcontext() as ctx:
        ctx.prec = 48
        return c.ExposureLine(
            invoice_ref=row.invoice_ref,
            line_no=row.line_no,
            sku=row.sku,
            supplier=row.supplier,
            currency=row.currency,
            closed=row.closed,
            unit_price=money(row.unit_price),
            billed=str(row.billed),
            received=str(row.received),
            damaged=str(row.damaged),
            outstanding=str(0 if row.closed else row.billed - int(row.received)),
            confirmed_shortage=str(row.shortage),
            damage_value=money(row.damaged * row.unit_price),
            shortage_value=money(row.shortage * row.unit_price),
            potential_exposure=money(row.amount),
        )


def reconciliation(session, access, ref):
    d = SupplierDiscrepancy
    lines = [
        exposure(row)
        for row in session.scalars(
            select(d)
            .where(d.business_id == access.business_id, d.invoice_ref == ref)
            .order_by(d.line_no)
        )
    ]
    if not lines:
        raise Problem(404, "NOT_FOUND")
    first = lines[0]
    quantities = {
        k: str(sum(int(getattr(line, k)) for line in lines))
        for k in ("billed", "received", "damaged", "outstanding", "confirmed_shortage")
    }
    with localcontext() as ctx:
        ctx.prec = 48
        totals = {
            k: money(sum(Decimal(getattr(line, k)) for line in lines))
            for k in ("damage_value", "shortage_value", "potential_exposure")
        }
    return c.Reconciliation(
        invoice_ref=ref,
        supplier=first.supplier,
        currency=first.currency,
        closed=first.closed,
        lines=lines,
        **quantities,
        **totals,
    )


def discrepancies(
    session,
    access,
    supplier,
    invoice_ref,
    sku,
    closed,
    currency,
    positive,
    after,
    limit,
):
    d = SupplierDiscrepancy
    # Window precedes the outer cursor so summaries never shrink across pages.
    query = select(
        d,
        func.sum(d.amount)
        .over(partition_by=(d.supplier, d.currency))
        .label("group_total"),
    ).where(d.business_id == access.business_id)
    for column, value in (
        (d.supplier, supplier),
        (d.invoice_ref, invoice_ref),
        (d.sku, sku),
        (d.closed, closed),
        (d.currency, currency),
        (d.amount > 0, positive),
    ):
        if value is not None:
            query = query.where(column == value)
    filtered = query.subquery()
    return page(
        session,
        select(filtered),
        (filtered.c.invoice_ref, filtered.c.line_no),
        report_cursor,
        after,
        limit,
        lambda row: c.ReportLine(
            **exposure(row).model_dump(),
            supplier_currency_exposure=money(row.group_total),
        ),
    )
