# Local PostgreSQL

[compose.yaml](../../compose.yaml) defines one development database for DistriSuite v0.2.0.
The receiving application and public dashboard remain independent of PostgreSQL.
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

For a **new database only**, generate a local password once. Skip this step
if the file already exists. Exclusive creation prevents overwrites. The
example writes ASCII without a BOM or newline and never prints the password.

```powershell
@'
import secrets
from pathlib import Path

path = Path("secrets/postgres_password.txt")
path.parent.mkdir(exist_ok=True)
with path.open("x", encoding="ascii") as output:
    output.write(secrets.token_hex(32))
'@ | py -3.12 -I -
if ($LASTEXITCODE -ne 0) { throw "Password creation failed. Stop here." }
```

Restrict access to the ignored `secrets/` directory. The file remains plaintext
on the host. Compose mounts it read-only at `/run/secrets/postgres_password`
for `db` and provides no encryption or automatic rotation.

The image uses the initial settings to create database `distrisuite` and
bootstrap superuser `postgres` only when the data directory is empty.
Changing the file alone does **not** rotate an existing password. Change the
role password in PostgreSQL and keep the local secret in sync. Reserve
`postgres` for administration. Separate least-privileged application and
migration roles are planned.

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
| [distri/db/base.py](../../distri/db/base.py) | Share metadata and constraint names across future ORM models. |
| [distri/db/session.py](../../distri/db/session.py) | Create the synchronous application engine and session factory. |
| [alembic.ini](../../alembic.ini) | Locate migration scripts and project imports relative to the INI file. |
| [migrations/env.py](../../migrations/env.py) | Generate SQL offline or use the dedicated migration role online. |
| [migrations/script.py.mako](../../migrations/script.py.mako) | Generate typed upgrade and downgrade functions. |
| [migrations/versions/](../../migrations/versions/) | Hold reviewed revisions. History is currently empty. |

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

Pydantic Settings validates these identities. Neither restricted role has been
provisioned. Each will need separate credentials. Never reuse the bootstrap
`postgres` account or its password. Do not run online migrations until the
roles and grants are in place.

Settings do not load `.env` automatically. Only `build_url()` reads the password
file. SQLAlchemy masks the password in ordinary URL output, but the object
retains it in memory. Keep URLs and connection parameters out of logs.

### Engines and transactions

The SQLAlchemy 2.x application engine uses Psycopg 3 and connects on first checkout.
Each engine in each application process can retain five pooled connections and
open five more during peaks. The pool waits up to 10 seconds for a connection
and checks reused connections before checkout. The engine owner must dispose
of it at shutdown.

Use a fresh session per operation. `with session_factory.begin() as session:`
commits on success, rolls back on failure and closes the session. Online
migrations use a separate `NullPool` engine and dispose of it even on failure.
Both engines hide SQL parameters and disable SQL echo.

### Offline inspection and tests

These commands need no running database or credentials. Both Alembic commands
currently print nothing because there are no revisions or heads.

```powershell
uv run --locked --no-sync alembic heads
uv run --locked --no-sync alembic history
uv run --locked --no-sync python -W error -m unittest discover -s tests -p "test_db*.py" -v
uv run --locked --no-sync python -W error -m unittest discover -s tests -p "test_migrations.py" -v
```

In-memory SQLite tests verify commit and rollback. Migration tests generate
temporary revisions and generate SQL for PostgreSQL without executing it. Mocked
connections exercise online transaction handling and cleanup. Live PostgreSQL
authentication, privileges and transaction behavior still need integration
tests. There are no business models or tables yet.
