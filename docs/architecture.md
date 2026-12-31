# How DistriSuite accounts for stock

The operational application keeps the documents that explain a balance. A receipt records a count, a sale records a withdrawal and a return records an inspection. PostgreSQL calculates the balance from those facts. A supplier bill never enters the stock ledger.

## Key design decisions

### PostgreSQL enforces the stock rules

**Problem.** A check made in application code can be out of date by the time the document is saved.

**Approach.** Constraints and triggers check billed limits, sellable stock and returned quantities inside the posting transaction. A deferred check confirms at commit that every line is present.

**Benefit.** The rules apply to every write made by the application role. A failed rule rolls back the whole document.

**Trade-off.** Some rules live in PL/pgSQL, so they need tests against a real PostgreSQL server. The API recognizes several of these failures by their message text, so the [migration](../migrations/versions/b001_business_model.py) and [posting service](../distri/services/posting.py) must change together.

**Evidence.** [Database model tests](../integration/test_business_model.py) cover incomplete documents, excess receipts and rollback.

### Balances are rebuilt from posted documents

**Problem.** A separately stored balance can drift from the documents that explain it.

**Approach.** Receipts, sales, returns and opening counts are the only stock records. Views calculate movements, balances and supplier discrepancies from them.

**Benefit.** Each balance can be traced to its source documents, and there is no second total to repair.

**Trade-off.** Reads cost more as history grows. The sale check also reads the balance while holding its lock, so long histories can lengthen waits between competing sales. This has not been measured at production volume.

**Evidence.** The [restart test](../integration/test_business_model.py) rebuilds the same position from stored records.

### Competing sales wait for each other

**Problem.** Two sales can each see enough stock when only one can be filled.

**Approach.** A sale line takes a transaction lock for its business, warehouse and SKU, then rechecks the balance. An advisory lock provides this because no stored balance row exists to lock.

**Benefit.** Sellable stock cannot go negative, while sales of other products or from other warehouses can normally proceed.

**Trade-off.** Receipts and returns skip this lock because they only add sellable stock. A sale can therefore be refused when the goods it needs are in a receipt that has not yet committed.

**Evidence.** [Sales tests](../integration/test_sales_api.py) race final units, opposite product orders and a simultaneous return. [Competing transactions](#competing-transactions) lists every lock.

### A repeated request cannot post twice

**Problem.** A connection can fail after the database commits, leaving the operator unsure whether to enter the document again.

**Approach.** Each posting carries a unique key and a digest of its content. The browser keeps the pending request and blocks new entries until its result is known.

**Benefit.** Repeating the original request returns the saved document without another stock movement.

**Trade-off.** Recovery depends on the original key, the same operator and current permissions. If the browser tab's storage is lost, someone must check the records by reference.

**Evidence.** The [browser test](../integration/browser.mjs) drops a successful response, reloads and retries. [One posting](#one-posting-including-a-lost-response) follows each step.

### The public page is separate from the application

**Problem.** A public example should not expose an application designed for one trusted local operator.

**Approach.** The website serves one generated HTML file with no scripts, database or link to the application.

**Benefit.** Visitors can see the idea without setup, and the public page has no operational data or write access.

**Trade-off.** The page uses its own [replay engine](../distri/receiving.py) and cannot show live workflows. It also shows the supplier amount only after closure, while the application counts inbound damage as soon as it is received.

**Evidence.** [Sales tests](../integration/test_sales_api.py) run INV-104 through the application and compare its final stock, damage and shortage with the replay engine.

## Two paths to the browser

```mermaid
flowchart TB
    subgraph Local["Interactive demo on loopback"]
        L["python -m demo"] -->|setup and migrations| DB[(Disposable PostgreSQL 18)]
        L -->|starts| API["FastAPI demo server"]
        UI["Browser ES modules"] -->|same origin session and API| API
        API -->|verified actor and scope| S["Business services"]
        S --> Q["SQLAlchemy and Psycopg"]
        Q --> DB
    end
    subgraph Public["Public address"]
        P["Python replay"] --> H["index.html"]
        H -->|separate upload| A["Azure Storage static site"]
        A -->|/index.html| W["Cloudflare Worker"]
        C["Hosted demonstration<br>Azure Container Apps"] -->|listed paths only| W
        W --> B["Public browser"]
    end
```

[The launcher](../demo/__main__.py) reserves the loopback port. [Setup](../demo/setup.py) creates a fresh cluster, applies Alembic, imports a synthetic business through a temporary setup login and closes setup access. [Populated mode](../demo/populated.py) then posts through the signed API in process. Normal shutdown stops and removes that run's database. Persistence across transactions and reconnects within the run does not make the demo permanent.

[The demo server](../demo/server.py) serves the [frontend](../web/operations/), a same-origin session endpoint and two extra reads for overview and recent activity. It shares purchasing, receiving and sales routers with [the normal application](../distri/main.py). The latter has separate database and identity settings and no demo issuer. The project runs from source, so FastAPI reads the software version from [pyproject.toml](../pyproject.toml). The routing contract remains `/api/v1`.

[The static generator](../build_demo.py) uses a separate in-memory engine and produces script-free HTML. The [Worker](../infra/cloudflare/worker.mjs) accepts GET and HEAD for it on `/index.html`, enforces HTTPS and fetches a fixed HTML origin without forwarding visitor credentials or queries. It rejects redirects, limits the response to 256 KiB and uses a five-second deadline. The [Azure website](../infra/README.md) is independently public. Only reviewed synthetic HTML belongs there. The same Worker forwards a fixed list of paths to the [hosted demonstration](hosted-demo.md), which shares no code path or origin with the report. [Branded hosting](branded-hosting.md) explains the boundary.

## Stored facts and derived quantities

```mermaid
erDiagram
    business ||--o{ warehouse : operates
    business ||--o{ supplier : registers
    business ||--o{ sku : stocks
    sku ||--o{ packaging : defines
    supplier ||--o{ purchase_invoice : bills
    purchase_invoice ||--|{ invoice_line : lists
    packaging ||--o{ invoice_line : converts
    purchase_invoice ||--o{ receipt : fulfills
    purchase_invoice ||--o| delivery_closure : closes
    warehouse ||--o{ receipt : receives
    receipt ||--|{ receipt_line : contains
    invoice_line ||--o{ receipt_line : matches
    packaging ||--o{ receipt_line : converts
    warehouse ||--o{ sale : dispatches
    sale ||--|{ sale_line : contains
    packaging ||--o{ sale_line : converts
    sale_line ||--o{ customer_return : limits
    warehouse ||--o{ opening_stock : counts
    sku ||--o{ opening_stock : identifies
```

Composite foreign keys include the business. A SKU identifies a product variant and its base unit. Each packaging version fixes the SKU, pack label and factor. A receipt can use a different registered pack from the bill while still matching the original line and SKU. Each inspection derives its product and warehouse from the sold line and sale.

| Read-only view | Inputs and rule |
| --- | --- |
| `inventory_movement` | Opening stock adds sellable units. A receipt or inspection splits physical units between sellable and held. A sale subtracts only sellable units. Each movement retains its source and line. |
| `stock_balance` | Sum signed changes by business, warehouse and SKU. Physical stock equals sellable plus held. |
| `supplier_discrepancy` | Per billed line, sum receipt damage immediately. On closure add billed less received as shortage. Multiply the affected quantity by the original unit price. Customer returns never enter this calculation. |

The [models](../distri/db/models.py), [initial migration](../migrations/versions/b001_business_model.py) and [data dictionary](../infra/postgres/business-model.md) describe the stored keys and the three invoker-rights views. Whole pack counts and factors produce generated integer units. PostgreSQL numeric prices and Python Decimal calculations preserve up to four price decimals. The API transmits financial amounts and potentially large unit totals as strings. [Browser formatting](../web/operations/format.mjs) preserves decimal digits and uses BigInt for counts.

The overview aggregates movements and supplier lines independently within one SQL statement. This avoids multiplying rows and keeps currency groups separate. Warehouse or product filters suppress the business-wide financial report. Separate requests, including recent activity, can observe different commits. The client still retrieves complete matching registers even when it renders just 25 movements at a time.

## One posting, including a lost response

1. The operator reviews a [form](../web/operations/forms.mjs) and confirms. The [client](../web/operations/api.mjs) snapshots the path and body, creates an `Idempotency-Key` and journals them in tab session storage before sending. A per-request correlation ID identifies one HTTP attempt. The idempotency key identifies the operation across attempts.
2. FastAPI validates the request contract and [verifies the signed identity](../distri/api/auth.py). The [receipt route](../distri/api/receiving.py) requires one key and a permitted action. The [service](../distri/services/receiving.py) checks scope and computes a digest over the versioned business request, including its target. Actor identity is checked separately.
3. A fresh SQLAlchemy transaction checks [runtime capabilities](../distri/api/runtime.py) and looks for an authorized prior result. A new receipt inserts its header and numbered lines. Database checks guard conversions, billed limits and completeness. The service builds the response from stored facts. The [posting transaction](../distri/services/posting.py) must commit before HTTP 201. A failed commit cannot leave a partial document.
4. If the commit succeeds but the response is lost, the browser blocks new submissions. Reload the same tab, sign back in to the same run and choose **Review retry**. The dialog summarizes the pending document and **Retry original** resends it unchanged. The journal is scoped to run, business, actor and warehouse assignments. The bearer stays in memory.
5. The server reauthorizes the operation. A unique key per business and posting table, the stored actor and the matching digest allow HTTP 200 with the original document. No second receipt or movement is inserted. Changed requests or unauthorized actors cannot recover that document. A uniqueness race is resolved in a fresh transaction after rollback.

A denied retry cannot establish whether the original committed. If the journal is lost, inspect the original reference and ledger before doing anything else. A failed dashboard refresh after a confirmed response calls for a new read. [Browser acceptance](../integration/browser.mjs) drops a successful GR-1 response, reloads and checks that both deliveries, sale and return leave exactly four movements.

## Competing transactions

Posting requires PostgreSQL **READ COMMITTED** and `session_replication_role = origin`. The application checks capabilities on each business transaction. The volatile posting trigger takes transaction-scoped advisory locks and rechecks aggregates after waiting.

| Competitors | Lock scope within a business | Invariant |
| --- | --- | --- |
| Receipt lines and delivery closure | Invoice reference | No receipt after closure or beyond the billed line |
| Competing sale lines | Warehouse and SKU | Sellable stock cannot go negative |
| Inspections of the same sale | Sale reference | Cumulative returns cannot exceed units sold on each line |

[Sales](../distri/services/sales.py) number lines in input order, then insert in stable SKU order to reduce deadlocks across products. Deferred checks enforce complete documents at commit. Hash collisions can add waiting. Deadlock and serialization rollbacks allow at most two retries with jitter and a 12-second admission budget. This budget does not cap end-to-end latency. Unknown commits require reconciliation. Stock availability is per warehouse and SKU, with no lot reservation or expiry blocking.

## Who can do what

- **Migration and setup.** `distrisuite_migrator` explicitly switches to the non-login `distrisuite_owner` inside migration transactions. Migration history lives in `distri_meta`. [Revision b002](../migrations/versions/b002_restrict_runtime_writes.py) restricts runtime writes and provides the controlled onboarding function. The temporary setup login is separate.
- **Runtime.** `distrisuite_app` can read operational data and insert allowed posting fields. It cannot update or delete facts, choose posting timestamps, administer catalogues, add opening stock or invoke onboarding. Append-only guarantees apply to this role. Owners remain privileged.
- **Operators.** The demo checks a temporary code and issues a one-hour signed bearer for one fixed operator. The verifier checks the pinned key, algorithm, issuer, audience, subject and times. Server policy assigns business, actions and warehouses. The manager can post across both demo warehouses. The observer sees Karachi stock and movements without prices. Closing and reconciling a supplier invoice require business-wide authority.
- **Isolation limit.** Queries enforce business and warehouse scope, including on replay. Composite keys prevent mismatched references. The shared login can still read across businesses. Independent tenant isolation remains unverified. [Hosted access](hosted-demo-plan.md) requires separate design and testing.

## Engineering evidence

| Question | Where to look |
| --- | --- |
| Can a restart reconstruct balances, or a failed commit leak lines? | [Database model tests](../integration/test_business_model.py) and [purchasing tests](../integration/test_purchasing_api.py) |
| Can competing requests oversell, overreceive or overreturn? | [Sales races](../integration/test_sales_api.py) and [receipt races](../integration/test_receiving_api.py) |
| Do permissions, exact quantities and retry identities survive failures? | [Access and posting tests](../tests/test_access_and_posting.py), [client tests](../tests/operations.test.mjs) and [signed demo tests](../integration/test_operational_demo.py) |
| Are results repeatable on a real database? | [Disposable PostgreSQL harness](../integration/cluster.py), [browser runner](../integration/browser.py) and [CI workflow](../.github/workflows/checks.yml) |

CI checks minimum discovery and rejects skipped Python coverage. Browser journeys run separately on local installations. These checks exercise specific workflows and contention cases. They do not establish production throughput, disaster recovery or accessibility conformance.
