"""Build an offline HTML report from the fixed synthetic case."""

from decimal import ROUND_HALF_UP, Decimal
from html import escape
from pathlib import Path

from distri.receiving import Balance
from distri.sample import (
    BILLED,
    CURRENCY,
    CURRENCY_SYMBOL,
    EVENTS,
    INVOICE_VALUE,
    OPENING,
    UNIT_PRICE,
    snapshot,
)

ROOT = Path(__file__).resolve().parent
TITLES = ["Opening", "Delivery 1", "Delivery 2", "Closure", "Sale", "Return"]


def units(count: int) -> str:
    return f"{count} unit" if count == 1 else f"{count} units"


def money(amount: Decimal) -> str:
    return f"{escape(CURRENCY_SYMBOL)}{amount:,.2f}"


def explain(step: int, stock: Balance) -> str:
    if not step:
        return (
            f"The invoice lists {units(BILLED)}. "
            f"Opening stock remains at {units(stock.sellable)}."
        )
    event = EVENTS[step - 1]
    quantity = units(event.units)
    good = event.units - event.damaged
    if event.kind == "receipt":
        return (
            f"Received {quantity}. Added {good} to sellable stock "
            f"and held {event.damaged} for inspection."
        )
    if event.kind == "close":
        if not stock.short:
            return f"The supplier confirmed delivery of all {units(stock.received)}."
        return (
            f"The supplier confirmed a shortage of {units(stock.short)}. "
            f"Stock on site remains at {units(stock.sellable + stock.held)}."
        )
    if event.kind == "sale":
        return f"Sold {quantity}, leaving {units(stock.sellable)} available for sale."
    damaged = "unit" if event.damaged == 1 else "units"
    return (
        f"The customer returned {quantity}. Restocked {good} and held "
        f"{event.damaged} damaged {damaged} for inspection."
    )


def delivery_breakdown(stock: Balance) -> str:
    segments = (
        ("good", "Good receipts", stock.received - stock.inbound_damage),
        ("damage", "Inbound damage", stock.inbound_damage),
        ("pending", "Pending delivery", stock.pending),
        ("short", "Confirmed shortage", stock.short),
    )
    bar = "".join(
        f'<span class="{color}" style="flex-grow: {count}"></span>'
        for color, _, count in segments
    )
    labels = "".join(
        f'<div class="{color}"><dt>{label}</dt><dd>{count}</dd></div>'
        for color, label, count in segments
    )
    return f"""
      <section class="delivery">
        <h2>Supplier delivery <span>{BILLED} billed</span></h2>
        <div class="bar" aria-hidden="true">{bar}</div>
        <dl>{labels}</dl>
      </section>"""


def render_step(step: int, rows: str) -> str:
    stock = snapshot(step)
    rate_row = ""
    if not stock.closed:
        status = f"{stock.pending} pending"
        if stock.pending:
            note = "The supplier may still deliver the outstanding units."
        else:
            note = "All units received. Supplier confirmation is pending."
        basis = "Awaiting closure"
    else:
        affected = stock.inbound_damage + stock.short
        rate = (Decimal(affected) * 100 / BILLED).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        status = "Delivery closed"
        note = f"{units(affected)} × {money(UNIT_PRICE)} per unit"
        basis = money(affected * UNIT_PRICE)
        rate_row = f'<p class="detail">Discrepancy rate <b>{rate}%</b></p>'

    ref = escape(EVENTS[step - 1].ref) if step else "INV-104"
    checked = "checked" if step == len(EVENTS) else ""
    return f"""
    <input id="s{step}" type="radio" name="step" {checked} aria-controls="view{step}">
    <label for="s{step}">{TITLES[step]} <small>{ref}</small></label>
    <article id="view{step}" aria-label="{TITLES[step]} {ref}">
      <p class="event">{explain(step, stock)}</p>
      <div class="stats">
        <div>Sellable<strong>{stock.sellable}</strong></div>
        <div>Held<strong>{stock.held}</strong></div>
        <div>On site<strong>{stock.sellable + stock.held}</strong></div>
        <div>Received<strong>{stock.received}<span> / {BILLED}</span></strong></div>
      </div>
      {delivery_breakdown(stock)}
      <div class="panels">
        <section>
          <h2>Stock movements</h2>
          <table aria-label="Stock movements in units">
            <thead><tr>
              <th scope="col">Record</th><th scope="col">Sellable ±</th>
              <th scope="col">Held ±</th><th scope="col">On site</th>
            </tr></thead>
            <tbody>{rows}</tbody>
          </table>
        </section>
        <aside>
          <h2>Supplier review <span>{status}</span></h2>
          <div class="basis">Provisional discrepancy<strong>{basis}</strong>{note}</div>
          {rate_row}
          <p class="detail">Credit status <b>No credit issued</b></p>
        </aside>
      </div>
    </article>"""


def change(delta: int) -> str:
    return f"{delta:+d}" if delta else "0"


def render() -> str:
    template = (ROOT / "web" / "report.html").read_text(encoding="utf-8")
    rows = (
        f'<tr><th scope="row">Opening</th><td>—</td><td>—</td><td>{OPENING}</td></tr>'
    )
    views = [render_step(0, rows)]
    for step, event in enumerate(EVENTS, start=1):
        before, after = snapshot(step - 1), snapshot(step)
        rows += (
            f'<tr><th scope="row">{escape(event.ref)}</th>'
            f"<td>{change(after.sellable - before.sellable)}</td>"
            f"<td>{change(after.held - before.held)}</td>"
            f"<td>{after.sellable + after.held}</td></tr>"
        )
        views.append(render_step(step, rows))
    invoice = f"""
      <div class="invoice">
        <span>Invoice value · {escape(CURRENCY)}</span>
        <strong>{money(INVOICE_VALUE)}</strong>
        <span>{units(BILLED)} × {money(UNIT_PRICE)}</span>
      </div>"""
    return template.replace("<!-- invoice -->", invoice).replace(
        "<!-- views -->", "".join(views)
    )


if __name__ == "__main__":
    output = ROOT / "dist" / "index.html"
    output.parent.mkdir(exist_ok=True)
    output.write_text(render(), encoding="utf-8", newline="\n")
    print("Open dist/index.html in a browser.")
