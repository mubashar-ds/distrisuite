# Receiving, stock and supplier follow-up

## From a PKR 600,000 invoice to PKR 20,000 of potential exposure

A distributor buys 100 cartons of 12 bottles at PKR 500 per **bottle**.
The [purchase invoice](purchasing.md#record-a-purchase) records 1,200 billed
bottles. The warehouse has received none. At the first delivery the operator
holds 12 damaged bottles for inspection. At the second delivery four more go
on hold. Purchasing confirms that no further delivery will arrive.

| INV-PK-001 stage | Received to date | Sellable | Held | Expected | Confirmed missing | Potential exposure (PKR) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Invoice only | 0 | 0 | 0 | 1,200 | 0 | 0 |
| GR-1, 60 cartons | 720 | 708 | 12 | 480 | 0 | 6,000 |
| GR-2, 38 cartons | 1,176 | 1,160 | 16 | 24 | 0 | 8,000 |
| Explicit closure | 1,176 | 1,160 | 16 | 0 | 24 | 20,000 |

The warehouse can sell 1,160 bottles. It has 1,176 on site. The buyer can
follow up with the supplier about PKR 8,000 of damage and PKR 12,000 of
missing goods. These figures estimate exposure only. No claim, credit,
receivable or recovery has been recorded.

## Access and operations

Use the [bearer identity and server-side policy](purchasing.md#identity-configuration).
Every suffix follows `/api/v1/businesses/{business_id}`. Add only the listed
operations needed by each actor to the business grant. A warehouse assignment
alone grants no operations. A purchase grant alone grants no receipt rights.

| Method and suffix | Operation | Scope |
| --- | --- | --- |
| GET `/purchase-invoices/{ref}/receiving-lines` | `receipts:post` | Known business invoice and a warehouse assignment. Billed line numbers, SKU, packs, factor and units without prices |
| POST `/purchase-invoices/{ref}/receipts` | `receipts:post` | One assigned destination per document |
| GET `/receipts/{ref}` | `receipts:read` | Receipt reference and current destination assignment |
| POST `/purchase-invoices/{ref}/closure` | `deliveries:close` | Whole business invoice across all destinations |
| GET `/purchase-invoices/{ref}/reconciliation` | `reconciliation:read` | Whole business invoice with prices and line detail |
| GET `/inventory/balances` | `inventory:read` | Assigned warehouses |
| GET `/inventory/movements` | `movements:read` | Assigned warehouses |
| GET `/supplier-discrepancies` | `reconciliation:read` | Business-wide supplier exposure |

Invoices have no predetermined warehouse. The additional receiving-lines
lookup lets a receiver distinguish repeated SKUs without purchase-price
access. Use `packaging:read` separately to discover alternative packs.
Only grant closure and reconciliation to trusted business-wide staff.

## Record a delivery

Send one `Idempotency-Key` header per POST using the [purchasing rules](purchasing.md#record-a-purchase).
For the first POST to `/purchase-invoices/INV-PK-001/receipts`, use key
`receive-gr-1` and the following JSON.

```json
{
  "receipt_ref": "GR-1",
  "warehouse": "A",
  "lines": [
    {"invoice_line_no": 1, "sku": "00001", "pack": "carton", "factor": 12,
     "packs": 60, "damaged": "12", "batch": "L1", "expires_on": "2028-01-01"}
  ]
}
```

The response includes immutable evidence. An illustrative timestamp appears below.

```json
{
  "invoice_ref": "INV-PK-001", "receipt_ref": "GR-1", "warehouse": "A",
  "posted_at": "2026-12-30T09:00:00Z",
  "lines": [
    {"line_no": 1, "invoice_line_no": 1, "sku": "00001", "pack": "carton",
     "factor": 12, "packs": 60, "units": "720", "damaged": "12",
     "sellable": "708", "held": "12", "batch": "L1", "expires_on": "2028-01-01"}
  ]
}
```

For GR-2 use a fresh key, receipt reference GR-2, 38 packs and `"damaged":"4"`.
Batch and expiry are optional evidence. Expiry is a calendar date. No lot
allocation, expiry enforcement or availability by lot is provided.

- Use 1 to 200 lines within 128 KiB. References, SKU and batch follow the
  [identifier rules](purchasing.md#http-contract). Preserve leading zeros. No client actor, supplier or tenant fields.
- Match the exact invoice line and SKU. Each physical pack and factor must be
  an existing version for that SKU. For individual bottles use a registered
  pack such as `each` with factor 1. A line may be split across lots, receipts,
  packs and warehouses. The cumulative limit applies per billed line.
- A receipt that would take a line above its billed quantity is rejected with
  409 `EXCESS_RECEIPT` and records nothing. Extra, substituted or promotional
  goods missing from the invoice cannot be received. Goods billed at a zero
  price can.
- PostgreSQL generates base units as packs times factor. Damage is a required
  nonnegative decimal integer string in base units, at most the generated
  units. All damage is held. The remainder is sellable.
- Send `{}` to `/purchase-invoices/INV-PK-001/closure` with a fresh key.
  The result contains the invoice reference and posting time. Even full
  delivery stays open until closure. Closing with no deliveries confirms
  all units missing, matching the replay engine. Closure is irreversible
  through this API and creates no movement.

## Reading stock and supplier figures

Use `limit` from 1 to 200 (default 50). URL-encode the returned `next_cursor`
unchanged as `after` and retain the filters. Stop on null. Pages are live
reads and there is no cross-request snapshot.

- Balances use warehouse then SKU order. Filter by `warehouse` and/or `sku`.
  No movements means no row. An authorized empty result returns 200 with
  empty items. An explicitly unassigned warehouse gives 404. On-site stock
  is sellable plus held, including openings and all relevant movements.
- Movement history accepts the same filters plus `kind` (opening, receipt,
  sale or return), `start` inclusive and `end` exclusive. Use an ISO date-time
  in the form `YYYY-MM-DDTHH:MM:SS`, optionally followed by a decimal point
  and one to six fractional digits, then `Z` or `±HH:MM`. For example,
  `2026-12-30T00:00:00Z` and `2026-12-30T05:30:00+05:30` name the same instant.
  Encode the plus sign as `%2B` in a URL. Epoch numbers, compact dates,
  missing offsets and invalid dates or times return 422 `INVALID_INPUT`.
  When both bounds are present, the end must be later than the start
  or the API returns 422 `INVALID_INTERVAL`. Posting times are database
  transaction timestamps returned in UTC. Ordering uses timestamp, kind,
  source reference and source line. This identifies evidence even for tied
  timestamps. It does not establish commit order. Deltas are signed changes.
  [Sales and inspected returns](sales.md) use these same movements.
- Reconciliation gives invoice totals and one row per original billed line.
  While open, outstanding equals billed less received and confirmed shortage
  is zero. After closure, outstanding is zero and the gap is confirmed.
  Potential exposure is (inbound damage + confirmed shortage) times that
  line's original base price. Customer damage and opening stock never enter
  this calculation. Mixed-product unit totals are counts across base units.
  Use individual lines for product decisions.
- The supplier report defaults to all billed lines in invoice-reference and
  line-number order. Filter with `supplier`, `invoice_ref`, `sku`, `closed`,
  `currency` and `positive`. Try `?positive=true&closed=true&currency=PKR`.
  False for positive selects zero exposure. Each row's `potential_exposure`
  is line-specific. `supplier_currency_exposure` repeats the full matching
  supplier and currency sum across pages. Never add repeated totals together.
  An SKU filter excludes other lines even from the group sum. No conversion
  or addition across currencies occurs.

**Number formats.** All generated quantities, cumulative counts, balances and signed
deltas are decimal integer strings at every magnitude. Parse with `BigInt`
when needed. Line numbers, packs and factors remain bounded integers.
Money is always decimal text with four fractional digits in responses.

## Failures, replay and verification

A committed POST returns 201. Replay with the same business, operation, actor,
key, invoice and normalized ordered payload returns the same document with
200 after current permission checks. Warehouse changes affect the digest.
Replay excludes mutable reconciliation totals. After a lost response or
`COMMIT_UNKNOWN`, retry the original request with its original key.

Expect 401 for invalid credentials, 403 for missing operations or a different
actor's replay, 404 for unavailable scope or missing resources, 422 for invalid
data including `INVALID_INVOICE_LINE`, `INVALID_PACKAGING` and `EXCESS_DAMAGE`,
and 409 for `EXCESS_RECEIPT`, `DELIVERY_CLOSED`, duplicate references or
idempotency conflicts. Use the correlation ID to investigate failures.
Transient failures and capability drift return 503. The shared 12-second
retry budget governs admission, without cancelling in-flight transactions.

Use the [disposable PostgreSQL workflow](README.md#isolated-postgresql-tests).
No migration beyond b002 is required. Existing triggers serialize by invoice
under READ COMMITTED. The [transaction checks](purchasing.md#running-the-application)
require the origin replication role, immutable facts, database-owned posting
times, generated quantities and enabled guards. Tenant isolation still relies on
application predicates with a shared database identity.

The [HTTP tests](../../integration/test_receiving_api.py) include synchronized
races and a 24-invoice, 96-line report with 192 receipt lines. A page uses
one capability query and one report query with one lookahead row. Full
filtered supplier totals require processing all matching lines before
pagination. Recheck plans on representative production volumes before sizing
a deployment. No balance cache or separate financial ledger is maintained.
