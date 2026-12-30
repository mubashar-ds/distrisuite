# DistriSuite

**[Open the live receiving dashboard](https://distrisuite.mubashar.tech/)**

DistriSuite helps a receiving team reconcile a supplier invoice with partial deliveries. The dashboard shows which units are ready to sell, which are held for inspection and which discrepancies need supplier review.

**[Run the interactive operations demo](demo/README.md)** on your own machine. Follow INV-PK-001 from billing to inspection using the signed FastAPI operations and disposable PostgreSQL 18. Use `--populated` to explore 12 products in two warehouses or add `--viewer` to inspect only Karachi stock. The public link above continues to serve the independent, read-only INV-104 example.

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

Use Python 3.12 and uv (CI uses 0.14.0). The static dashboard generator uses only the standard library, including `Decimal` for money. The local API uses FastAPI, Pydantic and Uvicorn. HTTPX and Ruff are development dependencies.

From the repository root, sync the locked dependencies, including Alembic for the migration tests.

```sh
uv lock --check
uv sync --locked --group migrations
uv pip check
```

### Local API development

The public dashboard is static, read-only and independent of the local API and PostgreSQL. FastAPI provides two health checks, standard documentation and a [protected purchasing API](infra/postgres/purchasing.md). Startup and liveness need no database or identity-provider settings. Business operations require both.

```powershell
uv run --locked --no-sync uvicorn distri.main:app --host 127.0.0.1 --port 8000
```

Check both endpoints from a second PowerShell window.

```powershell
curl.exe -i http://127.0.0.1:8000/health/live
curl.exe -i http://127.0.0.1:8000/health/ready
```

| Endpoint | Expected result |
| --- | --- |
| `GET /health/live` | HTTP 200 with `{"status":"ok"}` whenever the API can respond. No database access. |
| `GET /health/ready` | HTTP 200 with `{"status":"ready"}` when the application can authenticate and use the business schema. HTTP 503 with `{"status":"unavailable"}` otherwise, including when settings are missing or logins are disabled. |

Open the local [interactive docs](http://127.0.0.1:8000/docs) or [OpenAPI schema](http://127.0.0.1:8000/openapi.json) during development. These endpoints have no authentication. Keep the server on loopback. Press Ctrl+C in the server window to stop Uvicorn.

### Local database development

The [PostgreSQL 18 development guide](infra/postgres/README.md) covers the optional Docker Compose database and the tools for backend persistence. SQLAlchemy 2.x and Psycopg 3 provide synchronous database access. Pydantic Settings separates application and migration configuration. Alembic manages schema revisions.

The [provisioning controller](scripts/provision_local_db.py) can install disabled application and migration roles. Login activation requires separate review. Alembic switches to the non-login owner inside each migration transaction and keeps its version table in `distri_meta`. See the [readiness workflow](infra/postgres/README.md#api-readiness) and [isolated PostgreSQL tests](infra/postgres/README.md#isolated-postgresql-tests).

Release 2 is in progress. The [persistent business model](infra/postgres/business-model.md) reconstructs stock and supplier discrepancies from posted facts. The local API has 21 authenticated operations under `/api/v1/businesses/{business_id}`.

- [Purchasing](infra/postgres/purchasing.md) covers catalogue reads and atomic purchase invoices. A separate administrative command handles onboarding. Billing never adds physical stock.
- [Receiving and reconciliation](infra/postgres/receiving.md) covers receipts, delivery closure, stock history and supplier exposure.
- [Sales and inspected returns](infra/postgres/sales.md) completes the INV-104 sequence above. It also follows a synthetic sale of 20 cartons through inspection of 10 returned bottles. Eight go back on sale, two are held and supplier exposure stays at PKR 20000.0000.

The public dashboard uses the independent offline receiving engine. The [local walkthrough](demo/README.md#five-minute-customer-walkthrough) includes a separate launcher, temporary operator access, browser checks and cleanup instructions.

### Tests and dashboard build

Install Node.js 26 on PATH for the browser quantity contract test and Worker suite. The default Python suite runs offline without Docker or a running server. It exercises the API in memory, checks provisioning with synthetic files and mocked external calls, verifies commit and rollback with SQLite, and checks the SQL Alembic generates for PostgreSQL. Live PostgreSQL tests run separately.

```sh
uv run --locked --no-sync python -m unittest discover -s tests -v
uv run --locked --no-sync ruff check .
uv run --locked --no-sync ruff format --check .
uv run --locked --no-sync python build_demo.py
```

Open `dist/index.html` in a browser. Use the event buttons or arrow keys to compare states.

Run the Worker tests with Node.js 26. They use mocked requests and require no package installation.

```sh
node --test infra/cloudflare/worker.test.mjs
node --test tests/operations.test.mjs
```

[GitHub Actions](.github/workflows/checks.yml) runs offline Python, disposable PostgreSQL 18 and Worker tests on pushes and pull requests targeting `main`. It also checks installed dependencies, runs Ruff, builds the demo, and lints and compiles the Bicep template.

## Current limits

The [receiving engine](distri/receiving.py) replays one invoice line for one SKU in memory. It rejects excess receipts and sales beyond sellable stock. It checks returns against cumulative sales without linking them to individual sale lines.

Identical event retries count once within a replay. Reusing an ID with different data raises an error. The public dashboard has no database, sign-in or ability to post stock.

## Planned work

Document AI for invoice extraction, discrepancy analytics, demand forecasting and controlled agents that propose actions for human review are planned for future releases.
