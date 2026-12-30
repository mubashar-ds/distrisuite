# Authorized purchasing and onboarding

C1 records supplier bills. **Posting an invoice never changes physical stock.**
Opening inventory belongs to initial setup. See [receiving and reconciliation](receiving.md) for physical deliveries, closure and stock, and [sales and inspected returns](sales.md) for dispatch and restocking.

## Running the application

Use the [locked development environment](../../README.md#run-and-test-locally)
and the separate [application database settings](README.md#settings-and-credentials).
The web process must have only the application database identity. Never supply
onboarding, migration or administrator credentials to it. Run on loopback
during local development. Protect bearer traffic with TLS outside a trusted
local test. Do not expose the documentation or operational API publicly.

The existing liveness and readiness contracts are unchanged. Readiness checks
application connectivity, identity and schema usage. Independently verify
revision `b002` in an authorized migration context before accepting traffic.
After authorization the application also checks each actual business transaction,
including retries and reconciliation. It verifies the database and role, the
owner-defined onboarding function, protected fingerprint, generated units,
catalogue reads, purchasing and receiving grants, projection access, posting
triggers and absence of administrative writes or setup execution rights.

Business transactions require `READ COMMITTED` and
`session_replication_role = origin`. A trigger can be enabled in the catalogue
while a session bypasses it. The application checks the active session on
each attempt and rejects both `replica` and `local`. It never changes the
setting or repairs grants. Missing capabilities and drift return HTTP 503
with `DATABASE_UNAVAILABLE`.

The application rejects effective `UPDATE` or `REFERENCES` on any column
and `DELETE`, `TRUNCATE` or `TRIGGER` on purchase invoices, receipts,
sales, their lines, delivery closures and customer returns. This includes
rights obtained through other roles or `PUBLIC`. PostgreSQL supplies
`posted_at`. Even a table-wide insert grant on a posting header would let
the application choose that time and fails the check. Line inserts remain
permitted. Opening stock stays read-only after setup.

This check uses effective privileges without reading Alembic history. It
does not certify a particular cluster or inspect all DDL. Health checks remain
independent and startup never runs migrations.
Startup, liveness and OpenAPI do not load database credentials or contact an
identity provider. Inspect the OpenAPI contract at `/openapi.json`.

## Identity configuration

Set `DISTRI_AUTH_JSON` in trusted server configuration. Keep the authorization
mapping outside source control. The following is a structural example with a
placeholder public key. It cannot authenticate requests as written.

```json
{
  "issuer": "https://issuer.invalid",
  "audience": "purchasing",
  "profile": "at+jwt",
  "keys": {"key-1": "<trusted RSA public key in PEM format>"},
  "subjects": {
    "operator-subject": {
      "actor": "buyer-1",
      "businesses": {
        "f276bf60-0637-4aa5-8dbc-2c19525f0563": {
          "operations": [
            "warehouses:read", "suppliers:read", "skus:read", "packaging:read",
            "invoices:read", "invoices:post"
          ],
          "warehouses": ["A"]
        }
      }
    }
  }
}
```

- One trusted issuer per configuration. Map verified subjects to unique,
  stable internal actor codes. Never reassign an actor to another operator.
  Trust the configuration only from an authorized operator. Access is denied
  by default. Token role claims, actor headers and body fields cannot grant access.
- Use one `Authorization: Bearer <access-token>` header. PyJWT verifies RS256
  using a pinned RSA public key of at least 2048 bits. Only `alg`, `kid` and
  `typ` are accepted header fields. The key ID must select a local key.
  No discovery, key URL, external fetch or private signing material is needed.
- Require exact issuer, configured audience membership, nonempty subject and
  integer `iat`, `nbf`, `exp` with a positive lifetime of at most one hour.
  Keep clocks synchronized. Tokens are limited to 8192 characters.
  The `at+jwt` profile requires `typ` of `at+jwt` or `application/at+jwt`.
  The alternative `token_use` profile requires `typ` of `JWT` and a signed
  `token_use` of `access`. Choose only a profile the provider guarantees
  distinguishes API access tokens from ID tokens. See [RFC 9068](https://www.rfc-editor.org/rfc/rfc9068.html)
  and [PyJWT verification](https://pyjwt.readthedocs.io/en/stable/api.html).
- Pin new public keys alongside current keys before issuer rotation. Reload
  service configuration, verify the new key, then remove retired keys.
  Removing a subject or grant and reloading revokes its local authorization.
  There is no provider revocation feed or per-token denylist. Limit the token
  lifetime to match the deployment's risk. No runtime test bypass exists.
- Warehouse lists apply the business and assigned-code predicates inside SQL.
  Supplier, SKU, packaging and invoice permissions cover the entire business.
  Invoice read permission includes other operators' invoices within that business.
  Posting alone permits the operator's own matching retry. A shared database
  login still has cross-business visibility. Review independent database-level
  tenant isolation before hosting mutually untrusted customers.

## Separate, controlled onboarding

[The command](../../scripts/onboard_business.py) imports a complete new business
through one [owner-defined function](../../migrations/versions/b002_restrict_runtime_writes.py).
The function has a fixed search path, qualified table references, no dynamic
SQL and no PUBLIC execute permission. It checks the original session identity.
The signed-in web role cannot invoke it or insert catalogue or opening records.

Only an independently authorized administrator may arrange a setup window.
The Alembic revision creates no login. Use a dedicated `distrisuite_onboard`
SCRAM login with NOINHERIT, no memberships, no elevated role attributes,
no table grants and only these explicit permissions in the target database.

| Object | Privilege |
| --- | --- |
| Database `distrisuite` | CONNECT |
| Schema `distri` | USAGE |
| Function `pg_catalog.pg_control_system()` | EXECUTE to verify cluster identity |
| Function `distri.onboard(jsonb)` | EXECUTE for initial setup |

Provision the login and its protected file through a separately reviewed
administrative procedure. The function is a trusted initialization capability
for new business IDs. Keep it unavailable outside a supervised window. Extra
grants intentionally trip the existing bootstrap drift checks. Do not rerun
activation or relax those checks. When finished, disable login, close setup
sessions, revoke the four grants and verify the original role policy. Login
disablement alone does not disconnect existing sessions. The disposable
[harness](../../integration/onboarding.py) demonstrates the role separation.

In a separate setup process set `DISTRI_ONBOARD_DB_HOST` to `127.0.0.1`,
`DISTRI_ONBOARD_DB_PORT` to the verified local port, `DISTRI_ONBOARD_DB_NAME`
to `distrisuite`, `DISTRI_ONBOARD_DB_USER` to `distrisuite_onboard` and
`DISTRI_ONBOARD_DB_PASSWORD_FILE` to that login's protected file.
Do not use an application or migration identity. Obtain the expected
PostgreSQL system identifier independently. The command checks it alongside
the session role, effective role and database before invoking the function.

A synthetic initial manifest follows. Approve a stable UUID once per actual
business. An unrelated new UUID creates a different business.

```json
{
  "business_id": "f276bf60-0637-4aa5-8dbc-2c19525f0563",
  "name": "Synthetic Distribution",
  "time_zone": "Asia/Karachi",
  "currency": "PKR",
  "warehouses": [{"warehouse": "A", "name": "Main"}],
  "suppliers": [{"supplier": "S1", "name": "Synthetic Supplier"}],
  "skus": [
    {"sku": "00001", "product_name": "Bottled drink", "base_unit": "bottle"},
    {"sku": "S12", "product_name": "Soap", "base_unit": "bar"}
  ],
  "packaging": [
    {"sku": "00001", "pack": "carton", "factor": 12},
    {"sku": "S12", "pack": "each", "factor": 1}
  ],
  "openings": [
    {"opening_ref": "INIT", "warehouse": "A", "sku": "S12", "units": 40}
  ]
}
```

Both the command and database function validate the input, unique codes and opening references,
pack conversions, IANA zone and catalogue links. Omit `openings` for zero stock.
Each opening uses positive base units and represents one warehouse, SKU and
optional batch and expiry combination. Use an ISO calendar date for `expires_on`.

```powershell
uv run --locked --no-sync python -m scripts.onboard_business initial.json --cluster <verified-system-identifier>
uv run --locked --no-sync python -m scripts.onboard_business initial.json --cluster <verified-system-identifier> --approve <reviewed-fingerprint>
```

The first invocation validates locally and prints a review fingerprint.
Review the target, business identifier and original counts before approval.
The fingerprint binds the target and validated manifest. Database permissions
authorize the import. No automatic grant or login change occurs.

All records commit together. The database records a separate fingerprint of
the validated JSON content, excluding optional null fields. Direct callers must
use the same fields and collection limits as the CLI. Both the Python and database
time zone catalogues must recognize the selected zone. Retry the same input and cluster after a lost response.
An identical submission returns already onboarded. A changed input, including
reordered arrays, or an existing business without a matching fingerprint fails.
There is no append or replace mode. Any correction requires separate review.

## HTTP contract

Use the prefix `/api/v1/businesses/{business_id}` with a business UUID.

| Method and suffix | Required operation | Result |
| --- | --- | --- |
| GET `/warehouses` | `warehouses:read` | Assigned warehouses. Optional `warehouse` exact filter |
| GET `/suppliers` | `suppliers:read` | Supplier codes and names |
| GET `/skus` | `skus:read` | SKU, product name and base unit |
| GET `/skus/{sku}/packaging` | `packaging:read` | Allowed pack and factor pairs |
| POST `/purchase-invoices` | `invoices:post` | Complete committed invoice |
| GET `/purchase-invoices` | `invoices:read` | Invoice summaries |
| GET `/purchase-invoices/{ref}` | `invoices:read` | Header, numbered lines, generated units and total |

Identifiers are case-sensitive, 1–80 ASCII characters, starting with a letter
or digit and continuing with letters, digits, dot, underscore or hyphen.
Preserve leading zeros. Validate after path decoding. Slashes, reserved
characters, whitespace and literal percent escapes are unsupported even when
encoded. A decoded slash may fail routing. The invoice reference is unique
across the whole business. Assign an internal reference for supplier numbers
that repeat or contain reserved characters. There is no separate external
supplier invoice number or automatic commercial duplicate detection yet.

Lists return `items` and `next_cursor`. Pass the cursor unchanged as `after`.
Use `limit` from 1 to 200, default 50. Ordering is by code or invoice reference,
and by pack then factor for packaging, whose cursor is `pack~factor`. A null
cursor ends the page sequence. Each request rechecks permissions. Pages do
not freeze a snapshot across multiple requests.
Packaging checks the business-scoped SKU even with a cursor. A missing SKU
returns 404. An exhausted page on an existing SKU returns 200 with no items.

### Record a purchase

Send JSON with one `Idempotency-Key` header containing 1–128 ASCII letters,
digits, dots, underscores, hyphens or colons. Example key `purchase-inv-pk-001`.

```json
{
  "invoice_ref": "INV-PK-001",
  "supplier": "S1",
  "currency": "PKR",
  "lines": [
    {"sku": "00001", "pack": "carton", "factor": 12, "packs": 100, "unit_price": "500.0000"}
  ]
}
```

**Pre-release C1 contract correction.** The response field `lines[].units` now
always uses a decimal integer string, including ordinary quantities. Convert
with `BigInt` in JavaScript. Input packs and factors remain JSON integers.
The result has one line with `"units": "1200"` and a total of
`"600000.0000"` PKR. It creates zero physical movements. Missing quantities
remain pending until a future explicit closure. No supplier claim is created.

Use 1–200 lines and a body of at most 128 KiB. Only existing suppliers and
exact SKU, pack and factor versions are accepted. Counts are positive signed
32-bit integers. Prices are nonnegative decimal strings below 10¹² per base
unit, with up to four fractional places and no exponent. Supported document
currencies are USD, PKR, EUR, GBP, AED, SAR, QAR, OMR, KWD and BHD. The
document currency can differ from the business default. No FX, tax, discount
or settlement calculation is performed.

The service generates line numbers in request order and canonicalizes
validated business data under `purchase.v1`. The SHA-256 digest covers the
business, document reference, supplier, currency and ordered lines with
four-place prices. The server sets the actor. PostgreSQL supplies the
timestamp and base quantities. The original document is immutable.

- A first commit returns 201. An authorized equivalent replay returns 200,
  including after a lost response. Reuse the original key and payload.
- A changed payload for the same business and key, or a duplicate reference
  under a new key, returns 409. Another actor cannot replay the key.
- Concurrent duplicates contend on database uniqueness. Only invoice primary
  key and request-key violations qualify for reconciliation after rollback.
  A fresh transaction reads the authorized winner. Unrecognized uniqueness
  failures return a generic 500 without exposing the constraint.
- Only deadlock and serialization rollbacks receive up to two automatic
  full retries with jitter and a 12-second retry admission budget. The
  operational engine limits pool checkout to three seconds and sets lock,
  statement and transaction limits of 1.5, four and ten seconds respectively.
  Connection establishment defaults to five seconds (configurable from one to
  sixty). The service checks remaining time before reconciliation, before
  backoff and again before each retry. Exhaustion returns 503. The 12 seconds
  limit admission of additional work. Already admitted synchronous transactions,
  connection setup, pool checks and reconciliation can extend total HTTP time
  beyond this window. An ambiguous commit returns 503 with
  `COMMIT_UNKNOWN`. Resolve it with the same key. Do not generate a new key.

### Errors, diagnostics and verification

Business responses include `X-Request-ID` and `Cache-Control: no-store`.
Errors have the shape `{"error":{"code":"INVALID_INPUT","request_id":"..."}}`.
Expect 400 for malformed JSON or repeated keys in headers, 401 for invalid
authentication, 403 for denied operations, 404 for missing or out-of-scope
resources, 409 for conflicts, 413 for oversized bodies, 422 for invalid input,
500 for unexpected failures and 503 for unavailable configuration or database.
Keep tokens out of URLs and logs. The application emits allowlisted logging
fields with correlation, verified scope, operation, status and elapsed time.

The [disposable test workflow](README.md#isolated-postgresql-tests) exercises
real synthetic signatures, both restricted database roles, temporary setup,
the live ASGI lifespan, commit failures and concurrent requests. Upgrade from
`b001` to `b002` only in an independently approved context. Downgrade removes
the setup function and fingerprints and restores broader runtime grants.
A subsequent upgrade cannot reconstruct a lost seal. Existing businesses
remain closed to onboarding. Exercise reversal only on disposable clusters.
Never run these tests against a persistent development database.
