# Local PostgreSQL

[compose.yaml](../../compose.yaml) defines one development database for DistriSuite v0.2.0.
The receiving application and public dashboard remain independent of PostgreSQL.
Use only synthetic data.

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
