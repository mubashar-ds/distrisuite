# Persistent business model

The invoice says what the supplier billed. Only an opening count, a physical
receipt, a sale or an inspected customer return changes stock. A separate
delivery closure confirms what never arrived. Damage on receipt belongs in
supplier review. Damage on return belongs in the warehouse's held quantity.

## Relationships

Solid lines show stored relationships. Dotted lines lead to read-only views.
All keys include the business, even when two businesses use the same labels.

```mermaid
erDiagram
    business ||--o{ warehouse : operates
    business ||--o{ supplier : registers
    business ||--o{ sku : stocks
    sku ||--o{ packaging : defines
    supplier ||--o{ purchase_invoice : bills
    purchase_invoice ||--|{ invoice_line : itemizes
    packaging ||--o{ invoice_line : prices
    purchase_invoice ||--o{ receipt : fulfills
    purchase_invoice ||--o| delivery_closure : closes
    warehouse ||--o{ receipt : receives
    receipt ||--|{ receipt_line : contains
    invoice_line ||--o{ receipt_line : matches
    packaging ||--o{ receipt_line : converts
    warehouse ||--o{ opening_stock : counts
    sku ||--o{ opening_stock : identifies
    warehouse ||--o{ sale : dispatches
    sale ||--|{ sale_line : contains
    packaging ||--o{ sale_line : converts
    sale_line ||--o{ customer_return : limits
    opening_stock ||..|| inventory_movement : opens
    receipt_line ||..|| inventory_movement : adds
    sale_line ||..|| inventory_movement : withdraws
    customer_return ||..|| inventory_movement : restores
    inventory_movement }|..|| stock_balance : aggregates
    invoice_line ||..|| supplier_discrepancy : values
    receipt_line }o..|| supplier_discrepancy : reconciles
    delivery_closure |o..|{ supplier_discrepancy : confirms
```

A movement has **one** source from the four alternatives. The diagram shows
each possible source separately. [Typed models](../../distri/db/models.py)
use the project's metadata for tables. View mappings have separate metadata
so Alembic never proposes creating a projection as a table.

## Data dictionary

| Object in `distri` | Grain and meaning |
| --- | --- |
| `business` | UUID, Unicode name, local time zone and default three-letter currency. A controlled setup operation creates a business. |
| `warehouse`, `supplier` | One code and display name per business for each location or vendor. |
| `sku` | One stocked product variant. Text code preserves leading zeros. Product name and base unit live here until a separate product family has a use case. |
| `packaging` | SKU, pack label and positive conversion factor form a version. Use `each` for one base unit. A case or carton may vary by SKU. |
| `purchase_invoice`, `invoice_line` | Business-wide invoice reference, supplier and currency. Numbered lines snapshot SKU, pack, factor, count and price per base unit. |
| `receipt`, `receipt_line` | One delivery to one warehouse against one invoice. Each physical line identifies the billed line and SKU, actual packaging, received quantity and damaged base units. Multiple deliveries and lots can refer to one billed line. |
| `delivery_closure` | At most one explicit close per invoice. A fully received invoice can still be open. |
| `opening_stock` | One positive opening count of sellable base units per opening reference. Omit zero counts. |
| `sale`, `sale_line` | One warehouse and currency per sale. Each line records the sold SKU, packaging, quantity and actual unit price. |
| `customer_return` | One inspected return against a specific sold line. The actor inspects it at posting. Good units return to sellable stock, damaged units to held stock, at the original warehouse and lot. Partial returns can repeat up to units sold. |
| `inventory_movement` | One signed pair of sellable and held changes per immutable physical source. Keyed by business, kind, source reference and line number. Opening counts use line 1 and returns retain the sold line number. |
| `stock_balance` | Sum of movement deltas by business, warehouse and SKU. On site equals sellable plus held. No movement rows means zero inventory. |
| `supplier_discrepancy` | One reconciliation per billed line, including zero discrepancies. Damage is immediately visible. Only a closed invoice recognizes missing units. Amount equals (inbound damage + confirmed shortage) × original unit price. This is potential exposure, with no settlement implied. |

### Quantities, value and time

- Quantities are whole base units. Positive 32-bit pack counts and factors
  multiply into a stored 64-bit generated column. The conversion foreign key
  includes the exact factor. Introduce a new version to change a carton size.
  Older purchases, receipts and sales keep their own conversion. An invoice
  can be received in different packs if the SKU matches.
- PostgreSQL `NUMERIC` and Python `Decimal` avoid floating point. Unit prices
  range from zero to below 10¹² with at most four fractional places. A check
  rejects excess precision before database rounding. Aggregate unit sums use
  PostgreSQL numeric to avoid 64-bit overflow. Keep document currencies separate.
- Store posting time as database-supplied `timestamptz`. Keep the business
  time zone for local reporting and expiry as a calendar date. Batch and expiry
  are optional on opening, receipt and sale lines. Availability is checked at
  warehouse and SKU level. Lot allocation and expiry blocking are not implemented.
- Onboarding checks the business currency against the supported list and the time
  zone against the IANA names known to both Python and PostgreSQL. The API applies
  the same currency list to invoices and sales. The base table constraint only
  checks for a three-letter code.

### Posting, retries and contention

Insert each document header and its numbered lines in one transaction.
A positive line count, bounded unique line numbers and a deferred completeness
check force exactly lines 1 through N by commit. A failed commit rolls back
all facts. This also prevents adding lines to an old request. No separate
writable ledger, balance cache, discrepancy table or audit queue is required.
The views rebuild from source records on every query, including after restart.

Opening, purchase, receipt, closure, sale and inspection records each carry
an actor, posting time, request key and 64-character lowercase hexadecimal
payload digest. Unique keys are scoped by business and operation (the table).
A duplicate key fails even if the document reference changes. The API
[authenticates the actor](../../distri/api/auth.py) and computes a canonical
digest. An identical retry by the same actor returns the committed document.
A changed payload is rejected. After a uniqueness failure the
[posting service](../../distri/services/posting.py) rolls back and looks up the
earlier request in a fresh transaction, because an aborted one cannot supply
a reliable result.

The [revision](../../migrations/versions/b001_business_model.py) uses two
invoker-rights trigger functions. One checks document completeness. The other
serializes competing operations with transaction-scoped advisory locks and
rechecks totals after waiting. Use **READ COMMITTED** for posting. The guard
rejects fixed snapshots. The lock scopes are business plus invoice for
receipts and closure, business plus warehouse and SKU for withdrawals, and
business plus sale for returns. A hash collision can cause extra waiting.
Only sales reduce stock. They cannot reduce the held bucket. The API inserts
sale lines in SKU order to reduce deadlocks. It retries a deadlock or
serialization rollback at most twice.

Primary and unique constraints index business-scoped references, document
lines, conversions and request keys. Two composite unique keys allow receipt
lines to prove both the correct invoice and its exact billed SKU. Seven
secondary indexes support supplier invoices, receipts per invoice, deliveries
per billed line, openings by warehouse and SKU, sales by warehouse, sold lines
by SKU and returns per sold line. Measure view costs on representative data
before adding a materialized balance or additional indexes.

## Access and isolation

- `distrisuite_owner` owns tables, views, functions and migration history.
  The migrator explicitly switches to this non-login owner for the transaction.
  Only `distri_meta` holds Alembic history.
- At `b002`, `distrisuite_app` reads operational data in all 14 tables
  and three invoker-rights views. The onboarding fingerprint is private.
  The role may insert invoice, receipt and sale lines and specified posting
  columns excluding timestamps. It cannot insert opening stock, catalogue
  or business rows, update, delete, truncate, create schemas, read migration
  metadata or write to projections. There are no future-table grants.
  See the [purchasing and onboarding guide](purchasing.md) for the narrowly
  authorized setup function and its separate login.
- Every foreign key carries `business_id`. This protects reference integrity.
  The shared database role can still read across businesses and select a tenant
  on insert. The API verifies the actor and limits catalogue and invoice requests
  to the permitted business. It limits [receipts and stock](receiving.md),
  [sales and returns](sales.md) to assigned warehouses. Delivery closure and
  supplier reconciliation need business-wide grants. Evaluate row security
  before hosting mutually untrusted tenants. Database owners remain
  privileged. The audit evidence is append-only under the application role.

## Migration and verification

Start with the [PostgreSQL guide](README.md#isolated-postgresql-tests).
Run from the repository root with the locked migration dependencies.
Inspect the history and SQL offline first.

```powershell
uv run --locked --no-sync alembic history
uv run --locked --no-sync alembic upgrade head --sql
```

For live verification use the disposable workflow in the guide. It creates
a fresh SCRAM cluster with both schemas and restricted roles, configures the
migration identity, runs `alembic upgrade head` twice through the Python API,
and runs `alembic check`. It also validates the views and guards that metadata
comparison alone cannot verify. It uses a separate cluster from the foundation
tests. No application startup DDL is needed.

**Downgrade to base destroys every business record.** The test exercises
`alembic downgrade base` only inside that disposable cluster, verifies empty
business objects and version rows, then reapplies the revision. Keep existing
development and customer databases out of this exercise. A future persistent
rollout requires independent target verification, a backup and recovery plan,
authorized migration settings and separate approval.

## Worked examples and limits

The [fixtures](../../distri/scenarios.py) use the existing receiving replay as
the reference for every step. Values are per base unit.

| Invoice | Opening | Billed | Received | Sellable | Held | On site | Supplier damage | Short | Exposure |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| INV-104 | 40 | 120 | 116 | 84 | 5 | 89 | 4 | 4 | USD 20 |
| INV-PK-001 | 0 | 1,200 | 1,176 | 1,160 | 16 | 1,176 | 16 | 24 | PKR 20,000 |

The INV-104 row includes a sale of 70 and a return of three with one damaged.
The INV-PK-001 row stops at delivery closure. The
[business case](../../docs/business-case.md) continues it through a sale and return.
INV-PK-001 bills 100 cartons of 12 bottles at PKR 500 per bottle. The two
receipts contain 60 and 38 cartons with 12 and four damaged bottles.

The packaging, currency, warehouse and supplier claim assumptions have not yet
been validated with distributors. The invoice line provides a stable reference
if claims are added. Pending inspections, corrections, releases from hold,
transfers, fractional stock, tax, exchange rates, settlement and accounting
integrations are not modeled. The [purchasing](purchasing.md),
[receiving](receiving.md) and [sales and returns](sales.md) guides describe the
workflows built on these tables.
