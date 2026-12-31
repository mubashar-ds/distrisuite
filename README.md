# DistriSuite

**Know what arrived, what you can sell and what to raise with your supplier.**

A supplier bills 1,200 bottles. Two trucks deliver 1,176, and sixteen of those are damaged. The invoice says 1,200, but the warehouse can sell only 1,160.

DistriSuite helps distributors and wholesalers keep the supplier's bill separate from the physical count. Staff record each delivery, close it once the supplier has finished, then dispatch goods and inspect returns. In this example purchasing has 40 bottles to raise with the supplier, worth **PKR 20,000** at the invoice price. That amount is a starting point for review. No claim has been approved and no money recovered. Every quantity traces back to a recorded document.

**[Try the interactive demo](https://distrisuite.mubashar.tech/)** · **[View the read-only example](https://distrisuite.mubashar.tech/index.html)** · **[Run it locally](demo/README.md)** · **[Read the business case](docs/business-case.md)**

![Closed invoice INV-PK-001 with 1,200 billed, 1,176 received, 16 damaged, 24 missing and PKR 20,000 potential exposure](docs/images/supplier-reconciliation.png)

Built with Python, FastAPI, PostgreSQL and plain JavaScript. The [public demonstration](docs/hosted-demo.md) gives each visitor a temporary workspace with fictional data. The same application also runs on your own machine.

## Follow one delivery

The [five-minute walkthrough](demo/README.md#five-minute-customer-walkthrough) follows **INV-PK-001** from an empty warehouse in Karachi.

| Decision | What the operator sees |
| --- | --- |
| Record the bill | 100 cartons × 12 bottles × PKR 500 per bottle. The PKR 600,000 invoice adds no stock. |
| [Count the delivery](docs/images/receiving-preview.png) | The first 720 bottles include 12 damaged. The second 456 include four damaged. Damaged goods stay on site, held and unavailable for dispatch. |
| Close the delivery | The last 24 bottles change from outstanding to confirmed missing. Stock stays unchanged. |
| Dispatch a sale | 240 bottles leave sellable stock. The gross sale value is PKR 144,000. |
| [Inspect a return](docs/images/customer-returns.png) | Of ten returned, eight go back on sale and two go on hold. The supplier amount stays unchanged. |

The [final balance](docs/images/mobile-overview.png) is **928 sellable + 18 held = 946 on site**. The [business case](docs/business-case.md) shows the arithmetic and explains what the amounts do and do not mean.

## Three separate examples

Each example has its own fictional data and prices. Their figures do not add up to one business.

| Example | Where | What it shows |
| --- | --- | --- |
| [INV-104](#follow-invoice-inv-104) | Public website, read-only | One soap invoice in USD, from opening stock to a customer return |
| INV-PK-001 | Public demo or local, guided | The delivery above, entered step by step from an empty warehouse |
| Populated workspace | Public demo, or local with `--populated` | Three suppliers, 12 products, [two warehouses](docs/images/warehouse-inventory.png) and 219 stock movements in PKR |

![Populated workspace overview with 9,124 sellable units, 15 held and PKR 4,128 potential supplier exposure](docs/images/operations-overview.png)

*The populated workspace. These totals are unrelated to INV-PK-001.*

Add `--viewer` for a read-only Karachi observer who sees stock without prices or supplier reports.

## Run and test locally

Use Python 3.12, uv (CI uses 0.14.0), native PostgreSQL 18 tools and a browser with JavaScript and session storage. Run from the repository root in PowerShell with a regular account.

```powershell
uv lock --check
uv sync --locked --group migrations
uv pip check
$env:DISTRI_TEST_PG_BIN = "C:\Program Files\PostgreSQL\18\bin"
uv run --locked --no-sync python -m demo
```

Choose a fresh temporary code of 8–64 visible ASCII characters, without spaces. After the launcher announces the address, open [the local workspace](http://127.0.0.1:8071/) and enter that code. Use **Purchasing → Load sample invoice** to begin. Close the tab and press Ctrl+C once in the terminal to stop and discard the run. See the [operator guide](demo/README.md) for alternate modes, recovery and cleanup.

### Local API development

The standalone API has 21 protected operations under `/api/v1/businesses/{business_id}`. It uses separate [database settings](infra/postgres/README.md) and [identity configuration](infra/postgres/purchasing.md). It has no demo sign-in. Keep the server on loopback.

```powershell
uv run --locked --no-sync uvicorn distri.main:app --host 127.0.0.1 --port 8000
```

In a second terminal, check the probes or open the unauthenticated [API docs](http://127.0.0.1:8000/docs) and [OpenAPI schema](http://127.0.0.1:8000/openapi.json).

```powershell
curl.exe -i http://127.0.0.1:8000/health/live
curl.exe -i http://127.0.0.1:8000/health/ready
```

Liveness needs no database. Readiness returns 200 for a usable application connection and schema, otherwise 503. Verify migration history and operational privileges separately.

## Architecture and reliability

The [browser modules](web/operations/) use native JavaScript. FastAPI validates requests and checks business, action and warehouse permissions. Synchronous SQLAlchemy services use Psycopg to post whole documents to PostgreSQL 18.

- **Stock follows physical events.** Database views rebuild balances from opening counts, receipts, dispatches and inspections. A separate view values supplier discrepancies by invoice line and currency.
- **Concurrent sales share a limit.** PostgreSQL serializes withdrawals for each warehouse and product, then checks sellable stock. A failed line rolls back the document.
- **A lost response can be recovered.** Sign back in on the same tab and retry the original request. A matching authorized replay returns the committed document without another movement.

See the [key design decisions](docs/architecture.md#key-design-decisions) and their trade-offs, the [data model](infra/postgres/business-model.md), [receiving rules](infra/postgres/receiving.md) and [sales and returns](infra/postgres/sales.md).

## Verification

Use Node.js 26 and the environment above. Run the two Python suites in separate processes. The integration suite creates its own disposable clusters.

```sh
uv run --locked --no-sync ruff check .
uv run --locked --no-sync ruff format --check .
uv run --locked --no-sync python -m unittest discover -s tests -v
uv run --locked --no-sync python -W error -m unittest discover -s integration -v
node --test tests/operations.test.mjs
node --test tests/hosted.test.mjs
node --test infra/cloudflare/worker.test.mjs infra/cloudflare/application.test.mjs
uv run --locked --no-sync python build_demo.py
```

[GitHub Actions](.github/workflows/checks.yml) checks dependencies, Python, PostgreSQL, the operational client, the Worker, the static build and Bicep on pushes and pull requests targeting `main`. [Chrome and Edge acceptance](demo/README.md#verify-locally) runs separately.

## Follow invoice INV-104

The [public static dashboard](https://distrisuite.mubashar.tech/index.html) follows 120 bars of soap billed by Orchard Wholesale at USD 2.50 each. The warehouse opens with 40 bars, receives 116 including four damaged, confirms four missing, sells 70 and inspects three returns. It ends with **84 sellable + 5 held = 89 on site**.

Four damaged and four missing bars give a discrepancy of **USD 20**. The fifth held bar came from a customer and is excluded. This page shows the amount only after the delivery closes. The interactive application counts damage as soon as a receipt is recorded and adds shortages at closure. Both reach the same closing amount.

To view the page offline, run `build_demo.py` and open `dist/index.html`. The [replay engine](distri/receiving.py) behind it is separate from the interactive application.

## Deployment and limits

The interactive demonstration runs on [Azure Container Apps](docs/hosted-demo-deployment.md). The INV-104 report is served separately from [Azure Storage](infra/README.md). A [Cloudflare Worker](infra/cloudflare/README.md) puts both behind one address, as described in [branded hosting](docs/branded-hosting.md).

The local launcher supports one temporary operator per run. The interface creates single-line documents and displays multiline ones. These capabilities are outside this version:

- Receiving more than was billed, or receiving goods that are not on an invoice
- Correcting posted documents, releasing held stock, transfers and write-offs
- Approving or settling supplier claims
- Tax, accounting, customer payments and refunds

See the [release notes](docs/releases/v0.2.0.md) for further limits and upgrade guidance.

The [hosted demonstration](docs/hosted-demo.md) keeps nothing after a visit and is not a service for customer data. Invoice extraction and forecasting remain future ideas. Only validated business operations can post stock.

[Changelog](CHANGELOG.md) · [Local demo guide](demo/README.md) · [Engineering overview](docs/architecture.md)
