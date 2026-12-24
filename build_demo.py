"""Build an offline HTML report from the fixed synthetic case."""

from decimal import Decimal
from html import escape
from pathlib import Path

from distri.receiving import Balance
from distri.sample import BILLED, EVENTS, NET_LINE_PKR, OPENING, snapshot

ROOT = Path(__file__).resolve().parent
TITLES = ["Opening", "Delivery 1", "Delivery 2", "Closure", "Sale", "Return"]


def pieces(count: int) -> str:
    return f"{count} piece" if count == 1 else f"{count} pieces"


def explain(step: int, stock: Balance) -> str:
    if not step:
        return (
            f"The supplier billed {pieces(BILLED)}. "
            f"Opening stock is {pieces(stock.sellable)}."
        )
    event = EVENTS[step - 1]
    quantity = pieces(event.units)
    good = event.units - event.damaged
    if event.kind == "receipt":
        return (
            f"Received {quantity}. Added {good} to sellable stock "
            f"and quarantined {pieces(event.damaged)} for damage."
        )
    if event.kind == "close":
        if not stock.short:
            return f"Supplier confirmed full delivery of {pieces(stock.received)}."
        return (
            f"Supplier confirmed a shortage of {pieces(stock.short)}. "
            f"Stock on site stays at {pieces(stock.sellable + stock.held)}."
        )
    if event.kind == "sale":
        return f"Sold {quantity}, leaving {pieces(stock.sellable)} available for sale."
    return (
        f"Customer returned {quantity}. Restocked {good} and held "
        f"{event.damaged} damaged for inspection. The supplier review stays the same."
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
    affected = stock.inbound_damage + stock.short
    if not stock.closed:
        status = f"{stock.pending} pending"
        if stock.pending:
            note = "The supplier may still deliver the outstanding pieces."
        else:
            note = "All billed pieces received. Awaiting supplier confirmation."
        basis = "Awaiting closure"
    else:
        unit_value = Decimal(NET_LINE_PKR) / BILLED
        status = "Delivery closed"
        note = f"{pieces(affected)} × PKR {unit_value:,.0f} per piece"
        basis = f"PKR {affected * unit_value:,.0f}"

    ref = escape(EVENTS[step - 1].ref) if step else "INV-104"
    checked = "checked" if step == len(EVENTS) else ""
    return f"""
    <input id="s{step}" type="radio" name="step" {checked} aria-controls="view{step}">
    <label for="s{step}">{TITLES[step]} <small>{ref}</small></label>
    <article id="view{step}" aria-label="{TITLES[step]} {ref}">
      <p class="event">{explain(step, stock)}</p>
      <div class="stats">
        <div>Sellable<strong>{stock.sellable}</strong></div>
        <div>In quarantine<strong>{stock.held}</strong></div>
        <div>On site<strong>{stock.sellable + stock.held}</strong></div>
        <div>Received<strong>{stock.received}<span> / {BILLED}</span></strong></div>
      </div>
      {delivery_breakdown(stock)}
      <div class="panels">
        <section>
          <h2>Stock movements</h2>
          <table aria-label="Stock movements in pieces">
            <thead><tr>
              <th scope="col">Record</th><th scope="col">Sellable ±</th>
              <th scope="col">Held ±</th><th scope="col">On site</th>
            </tr></thead>
            <tbody>{rows}</tbody>
          </table>
        </section>
        <aside>
          <h2>Supplier review</h2><b>{status}</b>
          <div class="basis">Provisional discrepancy value<strong>{basis}</strong>{note}</div>
          <p class="credit">No credit issued</p>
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
    return template.replace("<!-- views -->", "".join(views))


if __name__ == "__main__":
    output = ROOT / "dist" / "index.html"
    output.parent.mkdir(exist_ok=True)
    output.write_text(render(), encoding="utf-8", newline="\n")
    print("Open dist/index.html in a browser.")
