# Local PostgreSQL

[compose.yaml](../../compose.yaml) defines one development database for DistriSuite v0.2.0.
The receiving engine, public dashboard and API liveness remain independent of
PostgreSQL. [API readiness](#api-readiness) checks application access on demand.
Use only synthetic data.

For [offline Python development](#python-database-development), skip the Docker setup.

## Prerequisites

On Windows, use Docker Desktop with WSL 2 and Linux containers, a recent
`docker compose` with file secrets and `up --wait`, and Python 3.12 with the
`py` launcher. The optional host authentication check uses `psql` 18 on PATH.
Run the PowerShell examples from the repository root.

Project `distrisuite-local` runs service `db` on its default Compose network.
The host publishes only `127.0.0.1:5433`, leaving the usual host port 5432
available for another PostgreSQL installation. The container listens on 5432.
Automatic restarts are disabled.

## First start and access

For a **new database only**, prepare a private `secrets/` directory first.
Verify the owner, effective access and future file inheritance before writing
anything. A directory created under a broadly writable checkout can inherit
unsafe permissions. Skip generation if the file already exists. Exclusive
creation prevents overwrites. The example writes ASCII without a BOM or newline
and never prints the password.

```powershell
@'
import secrets
from pathlib import Path

path = Path("secrets/postgres_password.txt")
with path.open("x", encoding="ascii") as output:
    output.write(secrets.token_hex(32))
'@ | py -3.12 -I -
if ($LASTEXITCODE -ne 0) { throw "Password creation failed. Stop here." }
```

Verify the new file's permissions before startup. The file remains plaintext
on the host. Compose mounts it read-only at `/run/secrets/postgres_password`
for `db` and provides no encryption or automatic rotation.

The image uses the initial settings to create database `distrisuite` and
bootstrap superuser `postgres` only when the data directory is empty.
Changing the file alone does **not** rotate an existing password. Change the
role password in PostgreSQL and keep the local secret in sync. Reserve
`postgres` for administration. The [provisioning controller](#local-role-provisioning)
creates separate application and migration roles with login disabled.

```powershell
docker compose config --quiet
docker compose pull db
docker compose up -d --wait db
docker compose ps db
```

Look for `healthy`. The TCP probe uses `pg_isready` on the container's
loopback interface to skip the temporary initialization server. A healthy
status means PostgreSQL accepts connections. It does not verify the password.

The verified local setup uses `trust` for Unix sockets and loopback inside
the container. Anyone able to use those connections can act as `postgres`
without a password. Restrict Docker access to trusted developers. This
bundled client uses the socket. Use `\q` to exit.

```powershell
docker compose exec db psql -U postgres -d distrisuite
```

The published Windows port uses the `scram-sha-256` host rule. To require
SCRAM during a host-side check, run this from PowerShell and enter the
password at the prompt.

```powershell
psql -W -d "host=127.0.0.1 port=5433 dbname=distrisuite user=postgres require_auth=scram-sha-256"
```

## Local role provisioning

Use the [controller](../../scripts/provision_local_db.py) from the repository
root after starting the dedicated local database and syncing the
[Python dependencies](#python-database-development). Verify the Docker context
is local and the intended project is `distrisuite-local`, service `db`.
Use a trusted checkout and run one controller at a time. The
[bootstrap SQL](bootstrap_roles.sql) is part of the controller's guarded
transaction. Never run it directly.

### Roles and schemas

| Role | Access in `distrisuite` |
| --- | --- |
| `postgres` | Bootstrap administrator and database owner. |
| `distrisuite_owner` | Permanent `NOLOGIN` owner of `distri` (business objects) and `distri_meta` (migration metadata). |
| `distrisuite_migrator` | `CONNECT`, with permission to explicitly `SET ROLE distrisuite_owner`. No automatic inheritance or membership administration. |
| `distrisuite_app` | `CONNECT` and `USAGE` on `distri` only among the managed schemas. No owner membership or schema creation. See [specific read and posting permissions](business-model.md#access-and-isolation). |

Bootstrap revokes `PUBLIC` connect and temporary privileges on this database
and all `PUBLIC` privileges on the two managed schemas. Roles are cluster-wide.
Use a dedicated development cluster. Schema usage alone grants no access to
table data. Keep each new grant specific to reviewed objects in its migration.

### Before enabling logins

Keep logins disabled until the developer has reviewed the following decisions.
Treat every login rehearsal as privileged work.

1. Establish a trusted execution path. Review the exact controller, SQL,
   Compose file, Git ignore rules, Python environment and executables. Prevent
   concurrent changes by other writers during administrative use. Check Docker
   socket access and use the intended local context. A protected password file
   cannot protect against modified code run by its owner. Container socket
   trust also allows administration without the host password.
2. Review prior access to the administrator file. If broad grants previously
   allowed reads, treat the old password as potentially exposed. Arrange a
   separately authorized rotation, keeping the server, protected file and
   mount in sync. Verify SCRAM with the replacement and rejection of the old
   password. Preserve the recovery record. Restoring old permissions can
   reintroduce exposure.
3. Audit effective access across the cluster. [PostgreSQL PUBLIC grants](https://www.postgresql.org/docs/18/ddl-priv.html)
   apply to both logins. On the dedicated cluster, plan to remove unnecessary
   PUBLIC `CONNECT` on `postgres` and `template1` and `TEMP` on `postgres`
   after identifying any legitimate maintenance clients. Preserve their
   required access and verify the restricted roles cannot connect there.
   Review shared clusters separately. The controller only manages grants in
   `distrisuite`.
4. Inspect the target, rehearse and verify rollback to `ROLES_DISABLED`.
   Require separate approval for permanent activation. Then verify each
   login over TCP, test effective permissions and check readiness. The
   disposable suite exercises the design on a different cluster.

Longer-term improvements include a dedicated administrative checkout and
runtime, narrower repository write access and periodic checks for privilege
drift. Keep normal development independent of privileged execution.

### Modes and expected states

Start with inspection. It uses container-side `psql` in a read-only transaction.

```powershell
uv run --locked --no-sync python scripts/provision_local_db.py
```

Append **one** flag to that command for a deliberate operation. Rehearsals
execute real SQL against the local database and roll it back. They are
separate from the offline tests.

| Flag | Starting state | Effect on success |
| --- | --- | --- |
| None | Any | Report the observed state. |
| `--rehearse` | `ABSENT` or `ROLES_DISABLED` | Verify disabled roles inside the transaction, then restore the starting state. |
| `--apply-disabled` | `ABSENT` or `ROLES_DISABLED` | Commit bootstrap once or verify the existing disabled installation. |
| `--rehearse-logins` | `ROLES_DISABLED` | Assign temporary in-memory passwords and enable both logins inside the transaction. Roll back to `ROLES_DISABLED` without creating files. |
| `--activate-logins` | `ROLES_DISABLED` | Preserve or create role credentials and commit both logins together. Expect `ROLES_ENABLED`. |

For an existing disabled installation, inspect and rehearse logins before
considering permanent activation. No mode rotates active passwords. Both
write paths take the same transaction advisory lock and recheck state.
The lock coordinates cooperating controllers only. Bootstrap compares the
cluster identifier from inspection with the target under the lock and checks
the result again in a read-only transaction. Unexpected default privileges
for managed roles or schemas cause `GRANT_DRIFT`. A future change to default
grants needs a corresponding policy review.

Login operations authenticate as `postgres` over `127.0.0.1:5433` with SCRAM
required. They compare the TCP cluster identifier with Compose, require the
expected database, administrator and owner, and use libpq password assignment
with SCRAM-SHA-256 encryption. The controller verifies state before transaction
exit and checks the Compose cluster and state again afterward. An enabled state
checks catalog attributes and the verifier prefix. It does not prove that the
files authenticate successfully.

### Credentials and recovery

The controller requires three distinct values for permanent activation.
Each file contains exactly 64 lowercase hexadecimal ASCII characters without
a BOM or newline. The existing `secrets/postgres_password.txt` is mandatory
for login operations. Only permanent activation creates missing role files,
`secrets/distrisuite_app_password.txt` and
`secrets/distrisuite_migrator_password.txt`, after checking Git ignores all
three paths. Valid existing files are reused. Rehearsal leaves role files
untouched and does not validate them.

Keep the directory private. On Windows verify protected ACLs separately.
The developer needs directory listing and file creation, read-only access to
the administrator file, and read, write and delete on newly inherited role
files. Keep execution disabled on these files. Preserve authorized recovery
access. The controller does not certify Windows ACLs. If the initial
administrator file read fails, login operations stop before contacting the
database. If a role file cannot be read during activation, the transaction
rolls back before password assignment. Keep the sandbox restricted and use
synthetic fixtures for development.

On POSIX use an owner-controlled directory and
owner-only files (for example, modes `0700` and `0600`). The controller rejects
linked files and directory symlinks or junctions. Keep credentials, connection
parameters and server diagnostics out of logs and source control.

**After an error, timeout or interruption, inspect again before retrying.**
File creation is outside PostgreSQL rollback. An interrupted commit may have
succeeded even if the controller reported a failure.

- `ABSENT` means none of the managed roles or schemas exists. Confirm the target
  and rehearse bootstrap before an initial installation.
- `ROLES_DISABLED` means the installation is present with logins off. Preserve
  valid role files. Resolve invalid, duplicate or incomplete files privately,
  then rehearse again. An approved activation can fill a missing file.
- `ROLES_ENABLED` means stop provisioning. Preserve the files and verify both
  identities and effective privileges separately. Missing or mismatched files
  require an administrator-led recovery.
- For `WRONG_TARGET`, `PARTIAL`, `ROLE_DRIFT`, `MEMBERSHIP_DRIFT`,
  `SCHEMA_DRIFT`, `GRANT_DRIFT` or unknown output, stop and investigate the
  target, role attributes, memberships, ownership and grants. The controller
  does not repair drift. Do not delete the volume to recover access.

## Stop, restart and verify persistence

Stop and start the existing container as needed. Use `docker compose restart db`
to restart a running service.

```powershell
docker compose stop db
docker compose start db
docker compose ps db
```

PostgreSQL 18 uses a version-specific data directory. The project-scoped
`postgres_data` volume mounts at `/var/lib/postgresql`, leaving the image's
default `PGDATA` of `/var/lib/postgresql/18/docker` intact.

Once the service is healthy, compare the cluster identifier before and after
recreating the container. Both queries should return the same identifier.
`docker compose down` removes the container and default network but retains
the named volume.

```powershell
docker compose exec db psql -U postgres -d distrisuite -Atc 'SELECT system_identifier FROM pg_control_system()'
docker compose down
docker compose up -d --wait db
docker compose exec db psql -U postgres -d distrisuite -Atc 'SELECT system_identifier FROM pg_control_system()'
```

**Warning:** `docker compose down -v` also deletes the named volume and
destroys its database data. Persistence across container recreation provides
no backup. Keep separate backups of any data you need to recover.

## Image updates

The official PostgreSQL 18 Debian Trixie image is pinned by multi-platform
digest so a moving tag cannot silently change the build. For an intentional
update, review release notes and security fixes, inspect the official image
index and target platforms with Docker Buildx, then update the digest in
`compose.yaml`. Validate the configuration and test startup and persistence
with disposable data before adopting it. Plan a separate database upgrade
for any major version change.

## Python database development

Run these PowerShell commands from the repository root with Python 3.12 and uv.
The `migrations` dependency group includes Alembic.

```powershell
uv sync --locked --group migrations
uv pip check
```

| File or directory | Responsibility |
| --- | --- |
| [distri/db/config.py](../../distri/db/config.py) | Validate role-specific settings and build SQLAlchemy URLs. |
| [distri/db/base.py](../../distri/db/base.py) | Share metadata and constraint names across business models. |
| [distri/db/session.py](../../distri/db/session.py) | Create the synchronous application engine and session factory. |
| [distri/db/readiness.py](../../distri/db/readiness.py) | Probe PostgreSQL using short-lived application connections. |
| [alembic.ini](../../alembic.ini) | Locate migration scripts and project imports relative to the INI file. |
| [migrations/env.py](../../migrations/env.py) | Generate SQL offline or use the dedicated migration role online. |
| [migrations/script.py.mako](../../migrations/script.py.mako) | Generate typed upgrade and downgrade functions. |
| [migrations/versions/](../../migrations/versions/) | Starts with [b001](../../migrations/versions/b001_business_model.py). [b002](../../migrations/versions/b002_restrict_runtime_writes.py) restricts runtime writes and adds [separate onboarding](purchasing.md). |

### Settings and credentials

Prefix each field with `DISTRI_DB_` for the application or `DISTRI_MIGRATION_DB_`
for migrations. For example, the two user variables are `DISTRI_DB_USER` and
`DISTRI_MIGRATION_DB_USER`.

| Field | Default or requirement |
| --- | --- |
| `HOST` | `127.0.0.1` |
| `PORT` | `5433` (1–65535) |
| `NAME` | `distrisuite` |
| `USER` | Required. Only `distrisuite_app` for the application or `distrisuite_migrator` for migrations. |
| `PASSWORD_FILE` | Required. Explicit path to the role's own UTF-8 password file. |
| `CONNECT_TIMEOUT` | 5 seconds (1–60) |

Pydantic Settings validates the role names independently of database state.
Both connection URLs require SCRAM-SHA-256. Use separate credentials and
never reuse the bootstrap account or its password. Login activation alone
does not grant business data access.

Settings do not load `.env` automatically. In the settings layer, `build_url()` reads the password
file. SQLAlchemy masks the password in ordinary URL output, but the object
retains it in memory. Keep URLs and connection parameters out of logs.

### API readiness

With logins disabled or settings absent, expect readiness to return 503 and
liveness to return 200. After approved activation, start the API from a shell
that can read the application file. Supply only application settings to the API.

```powershell
$env:DISTRI_DB_USER = "distrisuite_app"
$env:DISTRI_DB_PASSWORD_FILE = (Resolve-Path "secrets/distrisuite_app_password.txt").Path
uv run --locked --no-sync uvicorn distri.main:app --host 127.0.0.1 --port 8000
```

Use the [health commands](../../README.md#local-api-development) in a second
shell. `GET /health/live` never loads database settings. Each
`GET /health/ready` checks the configured database, authenticated and effective
application roles and `USAGE` on `distri`. It checks neither business tables
nor migration currency. A fresh worker-thread probe reads the file, uses
SCRAM with a two-second connection timeout cap and a one-second server
statement timeout, closes the connection and disposes its `NullPool` engine.
This lets the next request pick up a corrected file or a restarted server.

The HTTP deadline is four seconds. A timed-out driver call can finish later.
Each process admits up to four simultaneous probes, counting workers until
cleanup finishes. Timeouts, saturation and configuration or connection errors
return the same generic 503 response. Use liveness for process checks to avoid
restart loops during database outages.

### Engines and transactions

The SQLAlchemy 2.x application engine uses Psycopg 3 and connects on first checkout.
Each engine in each application process can retain five pooled connections and
open five more during peaks. The API builds its engine with operational limits
and waits up to three seconds for a pooled connection. An engine built without
them waits up to 10 seconds, the general default in `create_app_engine`.
Reused connections are checked before checkout. The engine owner must dispose
of the engine at shutdown.

Use a fresh session per operation. `with session_factory.begin() as session:`
commits on success, rolls back on failure and closes the session. Online
migrations use a separate `NullPool` engine and dispose of it even on failure.
Both engines hide SQL parameters and disable SQL echo.

In a separate migration shell, use `DISTRI_MIGRATION_DB_USER=distrisuite_migrator`
and point `DISTRI_MIGRATION_DB_PASSWORD_FILE` at its own file. Online execution
and offline SQL use `SET LOCAL ROLE distrisuite_owner` and a transaction-local
`search_path` of `distri`. Unqualified objects belong to the owner in that schema.
Alembic uses `distri_meta.alembic_version` for its history. Keep migrations
transactional. Review any future autocommit operations separately because
they can end the transaction that supplies the role and schema.

### Offline inspection and tests

These commands need no running database or credentials. Expect a single head
at `b002` and a history starting at `b001`.

```powershell
uv run --locked --no-sync alembic heads
uv run --locked --no-sync alembic history
uv run --locked --no-sync alembic upgrade head --sql
uv run --locked --no-sync python -W error -m unittest discover -s tests -p "test_db*.py" -v
uv run --locked --no-sync python -W error -m unittest discover -s tests -p "test_migrations.py" -v
```

The database suite includes offline provisioning tests using temporary
fixtures and mocked Docker, Git and PostgreSQL calls. It never provisions
a live cluster. In-memory SQLite tests verify commit and rollback. Migration tests generate
temporary revisions and generate SQL for PostgreSQL without executing it. Mocked
connections exercise online transaction handling and cleanup. Offline model
tests also verify tenant keys, revision SQL and the two receiving scenarios.

### Isolated PostgreSQL tests

Use Node.js 26 on PATH and a trusted local PostgreSQL 18 installation with `initdb`, `pg_ctl` and
`postgres`, a writable private temporary directory and a non-root account
that can start a local server. The [suite](../../integration/test_postgres.py)
runs separately from offline discovery. On Windows, set the binary directory
in PowerShell before running the suite.

```powershell
$env:DISTRI_TEST_PG_BIN = "C:\Program Files\PostgreSQL\18\bin"
uv run --locked --no-sync python -W error -m unittest discover -s integration -v
```

Without the binary directory setting the suite skips. It accepts no existing
database URL. It clears inherited PostgreSQL and project connection settings,
generates synthetic credentials, and starts a temporary SCRAM cluster on a
dynamic loopback port excluding 5432 and 5433. Administrative connections
verify the actual data directory before modifying anything. No Docker
service, existing volume or project credential is involved.

The tests exercise bootstrap rollback and repeat execution, login assignment,
both restricted identities, denied operations, commit and rollback, role
switching, and an isolated Alembic revision applied twice. They also check
privilege drift, PostgreSQL query cancellation, and API failure and recovery
across a real stop and restart. [Business tests](../../integration/test_business_model.py)
use a separate fresh cluster for the actual revision, including a destructive
downgrade, model comparison, authorization checks, concurrent transactions
and recovery after restart. Teardown stops each temporary server before
removing its directory. The suite does not exercise the Compose CLI or real
credential ACLs. The [purchasing suite](../../integration/test_purchasing_api.py)
starts a third temporary cluster, drives FastAPI through its lifespan, verifies
onboarding and permission denials, races duplicate invoices and exercises
commit failure and server recovery. CI treats skipped live coverage as failure.

The [receiving suite](../../integration/test_receiving_api.py) uses a fourth
disposable cluster for receipt races, closure, stock history, authorization
and filtered supplier reports. It exercises non-origin sessions and unexpected
table and column grants only on that temporary cluster, then verifies recovery
and unchanged stock. It also checks movement bounds at microsecond precision.
See the [workflow and API examples](receiving.md).

The [sales suite](../../integration/test_sales_api.py) uses a fifth temporary
cluster to test [dispatch, inspections and replay](sales.md), including both
invoice scenarios, concurrent requests and Node.js parsing of raw HTTP output.
CI enforces minimum test counts for both suites and fails if any test is skipped.
The [workflow](../../.github/workflows/checks.yml) holds the current minimums.
