# DistriSuite

**Every delivery accounted for. Every discrepancy explained.**

A supplier bills 1,200 bottles. Two trucks deliver 1,176. Sixteen arrive damaged. How many can the warehouse dispatch, and what should purchasing raise with the supplier?

DistriSuite connects purchase invoices to physical receipts, sales and inspected returns. In this synthetic example, **1,160 bottles are ready to sell** after receiving. Once the delivery closes, purchasing can review **PKR 20,000** in damage and shortages. Each quantity traces back to a document.

**[Run the local interactive operations demo](demo/README.md)** · **[View the public read-only INV-104 demo](https://distrisuite.mubashar.tech/)**

The interactive application runs on your machine with disposable PostgreSQL. The public website serves a separate static example. Both use fictional data.

![Populated operations dashboard showing 9,124 sellable units, 15 held and PKR 4,128 potential supplier exposure](docs/images/operations-overview.png)

## Follow one delivery

Start the [five-minute walkthrough](demo/README.md#five-minute-customer-walkthrough) as manager. Follow **INV-PK-001** from an empty warehouse in Karachi.

| Decision | What the operator sees |
| --- | --- |
| Record the bill | 100 cartons × 12 bottles × PKR 500 per bottle. The PKR 600,000 invoice adds zero stock. |
| [Count the delivery](docs/images/receiving-preview.png) | The first 720 bottles include 12 damaged. The second 456 include four damaged. Held goods stay on site and unavailable for dispatch. |
| [Close the delivery](docs/images/supplier-reconciliation.png) | The last 24 bottles change from pending to confirmed missing. Stock stays unchanged. |
| Dispatch a sale | 240 bottles leave sellable stock. The gross sale value is PKR 144,000. |
| [Inspect a return](docs/images/customer-returns.png) | Of ten returned, eight go back on sale and two go on hold. The supplier amount stays unchanged. |

The [final balance](docs/images/mobile-overview.png) is **928 sellable + 18 held = 946 on site**. The [business case](docs/business-case.md) shows the arithmetic and distinguishes potential supplier exposure from approved compensation.

### Explore a populated business

Start with `--populated` for three suppliers, 12 products, [two warehouses](docs/images/warehouse-inventory.png) and 219 stock movements. Compare 240 pending units with 48 confirmed missing. Trace any balance to its source documents. Add `--viewer` for a read-only Karachi observer with no prices or supplier reports.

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

See the [architecture and engineering evidence](docs/architecture.md), [data model](infra/postgres/business-model.md), [receiving rules](infra/postgres/receiving.md) and [sales and returns](infra/postgres/sales.md).

## Verification

Use Node.js 26 and the environment above. Run the two Python suites in separate processes. The integration suite creates its own disposable clusters.

```sh
uv run --locked --no-sync ruff check .
uv run --locked --no-sync ruff format --check .
uv run --locked --no-sync python -m unittest discover -s tests -v
uv run --locked --no-sync python -W error -m unittest discover -s integration -v
node --test tests/operations.test.mjs
node --test infra/cloudflare/worker.test.mjs
uv run --locked --no-sync python build_demo.py
```

[GitHub Actions](.github/workflows/checks.yml) checks dependencies, Python, PostgreSQL, the operational client, the Worker, the static build and Bicep on pushes and pull requests targeting `main`. [Chrome and Edge acceptance](demo/README.md#verify-locally) runs separately.

## Follow invoice INV-104

The [public static dashboard](https://distrisuite.mubashar.tech/) follows 120 bars of soap billed by Orchard Wholesale at USD 2.50 each. Open the generated `dist/index.html` offline and use the event buttons or arrow keys to compare the six states.

| Event | Sellable | Held | On site |
| --- | ---: | ---: | ---: |
| Opening stock and USD 300 invoice | 40 | 0 | 40 |
| GR-1 · 72 received, 3 damaged | 109 | 3 | 112 |
| GR-2 · 44 received, 1 damaged | 152 | 4 | 156 |
| CL-1 · 4 missing confirmed | 152 | 4 | 156 |
| SO-1 · 70 sold | 82 | 4 | 86 |
| RT-1 · 2 restocked, 1 held | 84 | 5 | 89 |

Four inbound damages plus four missing units represent **USD 20** or 6.67% of billed units by quantity. The fifth held bar came from a customer. The [offline engine](distri/receiving.py) replays a single SKU, deduplicates identical events and checks returns against cumulative sales. The interactive application links returns to individual sale lines.

## Deployment and limits

[Azure Storage](infra/README.md) and a [Cloudflare Worker](infra/cloudflare/README.md) serve only the generated HTML. No operational service is publicly hosted.

The local launcher supports one temporary operator per run. Interactive entry is single-line. You can inspect multiline documents. Posting corrections, held-stock release, transfers, write-offs, claim settlement, accounting and refunds are outside this version. See the [release notes](docs/releases/v0.2.0.md) for further limits and upgrade guidance.

The [hosted demo plan](docs/hosted-demo-plan.md) describes proposed visitor isolation and operating controls. Invoice extraction and forecasting remain future ideas. Only validated business operations can post stock.

[Changelog](CHANGELOG.md) · [Local demo guide](demo/README.md) · [Engineering overview](docs/architecture.md)
