# Dispatch and inspected customer returns

A completed sale records goods leaving a warehouse. An inspection records
what physically came back against one sold line. Neither document changes
a supplier invoice or creates a financial settlement.

## Two warehouse demonstrations

The [signed HTTP tests](../../integration/test_sales_api.py) use synthetic
businesses and disposable PostgreSQL. All stock columns count base units.
The two selling prices below are invented for the demonstration. The
[reference fixtures](../../distri/scenarios.py) supply purchase prices.

| Step | Sellable | Held | On site | What the operator can verify |
| --- | ---: | ---: | ---: | --- |
| INV-104 billed | 40 | 0 | 40 | Opening bars of soap stay in place. 120 billed at USD 2.5000 total USD 300.0000. |
| GR-1 | 109 | 3 | 112 | Receive 72, hold three. |
| GR-2 | 152 | 4 | 156 | Receive 44, hold one more. |
| CL-1 | 152 | 4 | 156 | Confirm four missing. Four inbound damaged plus four missing give USD 20.0000 potential exposure. |
| SO-1 | 82 | 4 | 86 | Sell 70 at USD 3.7500 each for USD 262.5000. |
| RT-1 | 84 | 5 | 89 | Inspect three, restock two and hold one. Another 67 can be returned. |

The movement history contains the opening, two receipts, one withdrawal
and one inspection. Billing and closure have no physical movement. Supplier
exposure stays USD 20.0000. The independent [replay engine](../../distri/receiving.py)
agrees on final stock, inbound damage and shortage. The API also enforces
eligibility separately for each original line.

| Step | Sellable | Held | On site | Bottles and prices in PKR |
| --- | ---: | ---: | ---: | --- |
| INV-PK-001 billed | 0 | 0 | 0 | 100 cartons of 12 at 500.0000 per bottle total 600000.0000. |
| GR-1 | 708 | 12 | 720 | Receive 60 cartons, hold 12 bottles. |
| GR-2 | 1160 | 16 | 1176 | Receive 38 cartons, hold four more bottles. |
| CL-1 | 1160 | 16 | 1176 | Confirm 24 missing. Potential exposure is (24 + 16) × 500.0000 = 20000.0000. |
| Synthetic sale | 920 | 16 | 936 | Sell 20 cartons of 12 at 600.0000 per bottle for 144000.0000. |
| Synthetic inspection | 928 | 18 | 946 | Ten returned, eight restocked, two held. Another 230 can be returned. |

The PKR fixture ends at closure. Only the HTTP demonstration extends it.
Both tests compare the original invoice, its reconciliation and the supplier
discrepancy report before and after sale and inspection. A damaged customer
return adds to held inventory without charging the supplier.

## Access and HTTP contract

Use the [operator policy](purchasing.md#identity-configuration) and bearer authentication.
Every route is relative to `/api/v1/businesses/{business_id}`. Give each operator
only the necessary operations and warehouse codes. No operation implies another.

| Method and path | Required operation | Assigned warehouse and result |
| --- | --- | --- |
| POST `/sales` | `sales:post` | Dispatch from the requested warehouse and receive immutable sale evidence |
| GET `/sales` | `sales:read` | List summaries in assigned warehouses |
| GET `/sales/{ref}` | `sales:read` | Retrieve the original sale with selling prices |
| GET `/sales/{ref}/returnable-lines` | `returns:post` | Inspect physical lines in the original warehouse without prices |
| POST `/sales/{ref}/returns` | `returns:post` | Record one inspection at the original warehouse |
| GET `/returns/{ref}` | `returns:read` | Retrieve inspection evidence by return reference |

Scope is applied in SQL before paging and aggregation. An inspection grant
alone gives no access to selling prices, purchase prices or supplier exposure.
Use `GET /sales?warehouse=A&limit=50` with optional exact `sale_ref`
and [strict timestamp bounds](receiving.md) `start` inclusive and `end`
exclusive. Include seconds and Z or an explicit offset, with at most six
fractional digits. URL-encode plus signs. Results use ascending posting time
and sale reference. Pass the URL-encoded `next_cursor` as `after` with the
same filters until null. Limits are 1–200, default 50.

### Record the sale

Send JSON to `POST /sales` with one `Idempotency-Key` such as `dispatch.SO-1`.
Keep requests within 128 KiB and each sale within 1–200 lines.

```json
{
  "sale_ref": "SO-1", "warehouse": "A", "currency": "USD",
  "lines": [
    {"sku": "S12", "pack": "each", "factor": 1, "packs": 70, "unit_price": "3.7500"}
  ]
}
```

Example 201 response with an illustrative database timestamp

```json
{
  "sale_ref": "SO-1", "warehouse": "A", "currency": "USD",
  "posted_at": "2026-12-01T10:00:00Z", "line_count": 1,
  "lines": [
    {"line_no": 1, "sku": "S12", "pack": "each", "factor": 1, "packs": 70,
     "units": "70", "unit_price": "3.7500", "line_value": "262.5000",
     "batch": null, "expires_on": null}
  ],
  "total": "262.5000"
}
```

Each SKU, pack and factor must match a registered packaging version.
PostgreSQL generates units as packs × factor. Packs and factors are positive
JSON integers up to 2147483647. A SKU may repeat with different prices or
packaging. Line numbers follow input order. Optional `batch` and
`expires_on` (YYYY-MM-DD) preserve evidence. Availability is by business,
warehouse and SKU. There is no lot reservation or expiry enforcement.

Use one supported [currency](../../distri/api/contracts.py) and decimal text
with up to 12 whole and four fractional digits. The price is per base unit,
including for cartons. Zero is allowed for promotions. Each line value is
generated units × selling price. The total sums these values using 48-digit
Decimal precision and renders four places. Keep currencies separate.

Gross sale value represents the original selling value of dispatched
goods. It does not establish collected cash, accounting revenue
recognition or profit. A later return updates stock and leaves the sale value
unchanged. No refund is calculated or paid.

### Inspect goods against the sale

Before RT-1, `GET /sales/SO-1/returnable-lines` returns

```json
{"sale_ref":"SO-1","warehouse":"A","lines":[
  {"line_no":1,"sku":"S12","pack":"each","factor":1,"packs":70,
   "batch":null,"expires_on":null,"sold_units":"70",
   "previously_returned_units":"0","remaining_returnable_units":"70"}
]}
```

Send `POST /sales/SO-1/returns` with `Idempotency-Key: inspection.RT-1`

```json
{"return_ref":"RT-1","line_no":1,"returned_units":"3","damaged_units":"1"}
```

Example 201 response

```json
{"return_ref":"RT-1","posted_at":"2026-12-02T10:00:00Z",
 "sale_ref":"SO-1","line_no":1,"warehouse":"A","sku":"S12",
 "batch":null,"expires_on":null,"returned_units":"3","damaged_units":"1",
 "good_returned_units":"2"}
```

Returned units must be positive. Damage ranges from zero through all returned
units. Good units increase sellable inventory, damage increases held inventory
and both increase on-site stock. The sale fixes the warehouse, SKU and lot.
The next eligibility read shows 70 − 3 = 67. A fully returned line remains
visible with zero available. This read reserves nothing. Each inspection
checks cumulative returns again in its transaction.

Use canonical decimal integer strings for all generated units, inspection
quantities, eligibility, balances and movement deltas. Use `BigInt` on these
strings in JavaScript. Only signed deltas may be negative. Keep line numbers,
line counts, packs and factors as bounded JSON numbers. Never use floating
point for money.

## Failure and recovery

- The server supplies actor, posting time, generated quantities and totals.
  A committed request returns 201. A matching retry returns 200 with the
  original evidence even after stock or eligibility reaches zero. Current
  operator, operation and warehouse grants are checked again.
- Keys are scoped by business and operation. Keep the original key and
  payload after a timeout or 503 `COMMIT_UNKNOWN`. The versioned digest
  preserves input order, normalizes selling prices and includes the return
  path and line. A changed request gives 409 `IDEMPOTENCY_CONFLICT`.
  Reusing a reference under another key gives 409 `DUPLICATE_REFERENCE`.
- Missing or invalid authentication gives 401. A missing operation or a
  different replay actor gives 403. Missing or inaccessible resources give
  404. Invalid fields, packaging, sold lines and damage give 422
  `INVALID_INPUT`, `INVALID_PACKAGING`, `INVALID_SALE_LINE` or `EXCESS_DAMAGE`.
  Overselling or over-returning gives 409 `INSUFFICIENT_SELLABLE_STOCK` or
  `EXCESS_RETURN`. No partial movement survives rejection.
- Use `error.request_id` or `X-Request-ID` for investigation. Unexpected
  constraints can produce 500 `PERSISTENCE_FAILURE`. Database incompatibility
  or temporary unavailability gives 503. Readiness remains independent.
- Under READ COMMITTED the existing PostgreSQL guards serialize withdrawals
  per business, warehouse and SKU and inspections per business and sale.
  Lines are inserted in SKU order to reduce deadlocks. Only sellable stock
  can be withdrawn. A concurrent inflow may require a later sale attempt
  if it has yet to commit. The shared service rolls back before resolving
  uniqueness races, retries known deadlocks or serialization failures at
  most twice and retains the 12-second admission budget.

## Verify locally

Use Python 3.12, the locked environment with migrations, Node.js 26 and
[disposable PostgreSQL 18](README.md#isolated-postgresql-tests). Run from
the project root in PowerShell with trusted binaries.

```powershell
$env:DISTRI_TEST_PG_BIN = "C:\Program Files\PostgreSQL\18\bin"
uv run --locked --no-sync python -m unittest discover -s tests -v
uv run --locked --no-sync python -W error -m unittest discover -s integration -v
```

Sales and returns need no migration beyond `b002`, and the application never
migrates at startup. The operational check
verifies effective grants, database-owned timestamps, generated conversions,
request uniqueness and enabled posting and completeness triggers. The tests
use fresh synthetic clusters and signed requests. The maximum case compares
raw HTTP JSON with Node.js BigInt for 200 sale lines, three inspections and
404 physical movements. Each eligibility, balance and movement request uses
one capability probe and one data query. In one local PostgreSQL 18.1 run,
EXPLAIN ANALYZE reported 1.333 ms for all 200 eligibility rows, 2.469 ms
for the SKU balance and 0.400 ms for one sale movement plus lookahead.
These are individual data query times. They exclude authentication, the
capability probe and HTTP processing and do not predict production throughput.
View costs grow with history and the shared database login relies on
application scoping. Independent tenant isolation and deployment sizing
need review before hosting. Refunds, credits, supplier claims, taxes,
customer accounts and payment settlement remain outside this workflow.
