# DistriSuite

**[Open the live receiving dashboard](https://distrisuite.mubashar.tech/)**

DistriSuite helps a receiving team reconcile a supplier invoice with partial deliveries. The dashboard shows which units are ready to sell, which are held for inspection and which discrepancies need supplier review.

## Follow invoice INV-104

The read-only demo uses a fictional invoice from Orchard Wholesale for 120 units of S12 bar soap at $2.50 each, totaling **$300.00 USD**. Billing alone adds no stock.

| Dashboard state | Record | What happened | Sellable | Held | On site |
| --- | --- | --- | ---: | ---: | ---: |
| Opening | INV-104 | 40 units already in stock | 40 | 0 | 40 |
| Delivery 1 | GR-1 | 72 received, 3 damaged | 109 | 3 | 112 |
| Delivery 2 | GR-2 | 44 received, 1 damaged | 152 | 4 | 156 |
| Closure | CL-1 | Supplier confirms 4 units short | 152 | 4 | 156 |
| Sale | SO-1 | 70 sold | 82 | 4 | 86 |
| Return | RT-1 | 3 returned, 2 restocked and 1 held | 84 | 5 | 89 |

Compare **Delivery 2** and **Closure**. The warehouse received 116 of 120 units. Closure turns the four pending units into a confirmed shortage without moving any stock. Even a fully received delivery stays open until the supplier confirms completion.

The supplier review counts four units damaged on arrival and four missing. That puts the provisional discrepancy at **$20.00** (8 × $2.50), or **6.67%** of billed units. No credit has been issued.

Sales and customer returns change warehouse stock only. The damaged return raises the held count to five while the supplier discrepancy stays at eight units.

## How the dashboard is served

```mermaid
flowchart LR
    P["Python build"] -->|Generates| H["index.html"]
    H -->|Upload| A["Azure Storage"]
    A -->|HTML| W["Cloudflare Worker"]
    W -->|HTTPS| B["Browser"]
```

The [Python generator](build_demo.py) replays the events and produces one HTML file that works offline without JavaScript. Publishing is a separate step. The [Azure Storage website](infra/README.md) is publicly accessible, so the demo contains only synthetic data.

The [Cloudflare Worker](infra/cloudflare/README.md) redirects HTTP to HTTPS and accepts only GET and HEAD on `/` and `/index.html`. It fetches a fixed origin without forwarding visitor credentials or query strings. It rejects redirects and non-HTML responses, limits reads to 256 KiB and times out after five seconds. Its security headers block scripts and framing.

## Run and test locally

Use Python 3.12 and uv (CI uses 0.14.0). The generator uses only the standard library, including `Decimal` for money. Ruff is the sole Python development dependency. Run from the repository root.

```sh
uv lock --check
uv sync --locked
uv run --locked python -m unittest discover -s tests -v
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked python build_demo.py
```

Open `dist/index.html` in a browser. Use the event buttons or arrow keys to compare states.

Run the Worker tests with Node.js 26. They use mocked requests and require no package installation.

```sh
node --test infra/cloudflare/worker.test.mjs
```

[GitHub Actions](.github/workflows/checks.yml) tests inventory balances, closure, HTML escaping and Worker request handling on pushes and pull requests targeting `main`. It also runs Ruff, builds the demo and checks the Bicep template by linting and compiling it.

## Current limits

The [receiving engine](distri/receiving.py) replays one invoice line for one SKU in memory. It rejects excess receipts and sales beyond sellable stock. It checks returns against cumulative sales without linking them to individual sale lines.

Identical event retries count once within a replay. Reusing an ID with different data raises an error. The dashboard has no database, sign-in or ability to post stock.

## Planned work

Document AI for invoice extraction, discrepancy analytics, demand forecasting and controlled agents that propose actions for human review are planned for future releases.
