"""Local PostgreSQL provisioning for DistriSuite."""

import argparse
import os
import stat
import subprocess
from pathlib import Path
from secrets import token_hex

import psycopg

ROOT = Path(__file__).resolve().parents[1]
ROLES = ("distrisuite_app", "distrisuite_migrator")
CLUSTER_SQL = "SELECT system_identifier::text FROM pg_catalog.pg_control_system()"


def _read_credential(path: Path) -> bytes:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.is_junction():
        raise ValueError("Expected a private, regular password file.")
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("Password files must be private to the current user.")

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as reader:
        opened = os.fstat(reader.fileno())
        if not os.path.samestat(info, opened) or opened.st_nlink != 1:
            raise ValueError("Password file changed during validation.")
        value = reader.read(65)

    if len(value) != 64 or value.strip(b"0123456789abcdef"):
        raise ValueError("Invalid local credential.")
    return value


def _read_admin(directory: Path) -> bytes:
    if not directory.is_dir() or directory.is_symlink() or directory.is_junction():
        raise ValueError("Expected a local secrets directory.")
    if os.name == "posix":
        info = directory.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("Expected a protected secrets directory.")
    try:
        return _read_credential(directory / "postgres_password.txt")
    except FileNotFoundError:
        raise ValueError("Missing administrator credential.") from None


def ensure_passwords(
    directory: Path, *, rehearse: bool = False, expected_admin: bytes | None = None
) -> dict[str, bytes]:
    """Validate all values before writing. Rehearsal uses memory only."""
    admin = _read_admin(directory)
    if expected_admin is not None and admin != expected_admin:
        raise ValueError("Administrator credential changed.")
    values: dict[str, bytes] = {}
    missing: dict[str, Path] = {}
    used = {admin}
    if not rehearse:
        for role in ROLES:
            path = directory / f"{role}_password.txt"
            try:
                value = _read_credential(path)
            except FileNotFoundError:
                missing[role] = path
                continue
            if value in used:
                raise ValueError("Duplicate local credential.")
            used.add(value)
            values[role] = value

    for role in ROLES:
        if role not in values:
            value = token_hex(32).encode("ascii")
            if value in used:
                raise ValueError("Duplicate generated credential.")
            used.add(value)
            values[role] = value

    for role, path in missing.items():
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags, 0o600), "wb") as output:
            output.write(values[role])
            output.flush()
            os.fsync(output.fileno())

    return values


STATE_SQL = """
WITH roles AS (
    SELECT *, rolname = 'distrisuite_owner' AS owns,
           rolname = 'distrisuite_app' AS app
    FROM pg_catalog.pg_roles
    WHERE rolname IN (
        'distrisuite_owner',
        'distrisuite_app',
        'distrisuite_migrator'
    )
), schemas AS (
    SELECT * FROM pg_catalog.pg_namespace
    WHERE nspname IN ('distri','distri_meta')
), memberships AS (
    SELECT * FROM pg_catalog.pg_auth_members
    WHERE member IN (SELECT oid FROM roles)
       OR roleid IN (SELECT oid FROM roles)
)
SELECT CASE
    WHEN current_database() <> 'distrisuite'
      OR session_user <> 'postgres'
      OR current_user <> 'postgres'
      OR pg_get_userbyid(datdba) <> 'postgres'
      OR pg_is_in_recovery()
      THEN 'WRONG_TARGET'

    WHEN NOT EXISTS (SELECT FROM roles)
      AND NOT EXISTS (SELECT FROM schemas)
      THEN 'ABSENT'

    WHEN (SELECT count(*) FROM roles) <> 3
      OR (SELECT count(*) FROM schemas) <> 2
      THEN 'PARTIAL'

    WHEN EXISTS (
        SELECT FROM roles
        WHERE rolsuper
           OR rolcreatedb
           OR rolcreaterole
           OR rolreplication
           OR rolbypassrls
           OR rolconnlimit <> -1
           OR rolvaliduntil IS NOT NULL
           OR rolinherit <> owns
           OR (owns AND rolcanlogin)
           OR rolconfig IS NOT NULL
    ) OR EXISTS (
        SELECT FROM pg_db_role_setting
        WHERE setrole IN (SELECT oid FROM roles)
    ) OR EXISTS (
        SELECT FROM pg_catalog.pg_authid a JOIN roles r USING (oid)
        WHERE (NOT r.rolcanlogin AND a.rolpassword IS NOT NULL)
           OR (r.rolcanlogin AND COALESCE(a.rolpassword, '') NOT LIKE 'SCRAM-SHA-256$%')
    ) THEN 'ROLE_DRIFT'

    WHEN (SELECT count(*) FROM memberships) <> 1
      OR NOT EXISTS (
        SELECT FROM memberships
        WHERE member = (
            SELECT oid FROM roles
            WHERE rolname = 'distrisuite_migrator'
        )
        AND roleid = (
            SELECT oid FROM roles WHERE owns
        )
        AND set_option
        AND NOT inherit_option
        AND NOT admin_option
    ) THEN 'MEMBERSHIP_DRIFT'

    WHEN EXISTS (
        SELECT FROM schemas
        WHERE nspowner <> (SELECT oid FROM roles WHERE owns)
    ) OR EXISTS (
        SELECT FROM schemas s CROSS JOIN LATERAL aclexplode(s.nspacl) acl
        WHERE acl.grantee <> s.nspowner
          AND NOT (s.nspname = 'distri'
                   AND acl.grantee = (SELECT oid FROM roles WHERE app)
                   AND acl.privilege_type = 'USAGE' AND NOT acl.is_grantable)
    ) OR EXISTS (
        SELECT FROM roles r CROSS JOIN schemas s
        WHERE has_schema_privilege(
            r.oid, s.oid, 'CREATE'
        ) <> owns
        OR has_schema_privilege(
            r.oid, s.oid, 'USAGE'
        ) <> (owns OR (app AND s.nspname = 'distri'))
        OR (
            NOT owns AND has_schema_privilege(
                r.oid, s.oid, 'USAGE WITH GRANT OPTION'
            )
        )
    ) THEN 'SCHEMA_DRIFT'

    WHEN EXISTS (
        SELECT FROM pg_catalog.pg_default_acl
        WHERE defaclrole IN (SELECT oid FROM roles)
           OR defaclnamespace IN (SELECT oid FROM schemas)
    ) OR EXISTS (
        SELECT FROM aclexplode(d.datacl) acl
        WHERE acl.grantee <> d.datdba
          AND acl.grantee NOT IN (SELECT oid FROM roles WHERE NOT owns)
    ) OR EXISTS (
        SELECT FROM roles r
        WHERE has_database_privilege(
            r.oid, d.oid, 'CONNECT'
        ) <> (NOT owns)
        OR has_database_privilege(
            r.oid, d.oid, 'TEMP, CREATE, CONNECT WITH GRANT OPTION'
        )
        OR EXISTS (
            SELECT FROM pg_catalog.pg_namespace n
            WHERE n.oid NOT IN (SELECT oid FROM schemas)
              AND has_schema_privilege(r.oid, n.oid, 'CREATE')
        )
    ) THEN 'GRANT_DRIFT'

    WHEN (SELECT count(*) FROM roles WHERE rolcanlogin) = 0
      THEN 'ROLES_DISABLED'

    WHEN (SELECT count(*) FROM roles WHERE rolcanlogin) = 2
      THEN 'ROLES_ENABLED'

    ELSE 'PARTIAL'
END
FROM pg_catalog.pg_database d
WHERE datname = current_database();
"""

KNOWN_STATES = frozenset(
    {
        "ABSENT",
        "PARTIAL",
        "WRONG_TARGET",
        "ROLE_DRIFT",
        "MEMBERSHIP_DRIFT",
        "SCHEMA_DRIFT",
        "GRANT_DRIFT",
        "ROLES_DISABLED",
        "ROLES_ENABLED",
    }
)


def run_sql(sql: str) -> list[str]:
    command = (
        "docker compose -f compose.yaml -p distrisuite-local exec -T db "
        "psql -X -w -qAt -v ON_ERROR_STOP=1 "
        "-U postgres -d distrisuite"
    )
    result = subprocess.run(
        command.split(),
        cwd=ROOT,
        input=sql,
        text=True,
        capture_output=True,
        check=True,
        timeout=40,
    )
    return result.stdout.strip().splitlines()


def inspect_cluster() -> tuple[str, str]:
    rows = run_sql(
        "BEGIN READ ONLY;\nSET LOCAL search_path = pg_catalog;\n"
        + CLUSTER_SQL
        + ";\n"
        + STATE_SQL
        + "\nROLLBACK;\n"
    )
    if (
        len(rows) != 2
        or not rows[0].isascii()
        or not rows[0].isdecimal()
        or rows[1] not in KNOWN_STATES
    ):
        raise RuntimeError("Unexpected inspection result.")
    return rows[0], rows[1]


def inspect_state(*, expected_cluster: str | None = None) -> str:
    cluster, state = inspect_cluster()
    if expected_cluster is not None and cluster != expected_cluster:
        raise RuntimeError("Cluster mismatch.")
    return state


def bootstrap_sql(*, expected_cluster: str, apply: bool = False) -> str:
    if not expected_cluster.isascii() or not expected_cluster.isdecimal():
        raise ValueError("Invalid cluster identifier.")
    ddl = (ROOT / "infra/postgres/bootstrap_roles.sql").read_text(encoding="utf-8")
    if "$ddl$" in ddl or "$guard$" in ddl:
        raise ValueError("Unexpected SQL delimiter.")
    state = STATE_SQL.strip().removesuffix(";")
    finish = "COMMIT" if apply else "ROLLBACK"
    return f"""
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '15s';
SET LOCAL search_path = pg_catalog;
DO $guard$
DECLARE
    observed text;
BEGIN
    PERFORM pg_advisory_xact_lock(20468, 264);
    IF ({CLUSTER_SQL}) IS DISTINCT FROM '{expected_cluster}' THEN
        RAISE EXCEPTION 'Cluster mismatch';
    END IF;
    observed := ({state});
    IF observed = 'ABSENT' THEN
        EXECUTE $ddl$ {ddl} $ddl$;
    ELSIF observed IS DISTINCT FROM 'ROLES_DISABLED' THEN
        RAISE EXCEPTION 'Refusing bootstrap: %', observed;
    END IF;
    observed := ({state});
    IF observed IS DISTINCT FROM 'ROLES_DISABLED' THEN
        RAISE EXCEPTION 'Bootstrap verification failed: %', observed;
    END IF;
END
$guard$;
{STATE_SQL}
{finish};
BEGIN READ ONLY;
SET LOCAL search_path = pg_catalog;
{STATE_SQL}
ROLLBACK;
"""


def assign_logins(conn: psycopg.Connection, passwords: dict[str, bytes]) -> None:
    """Assign both credentials within the caller's guarded transaction."""
    if conn.info.transaction_status != psycopg.pq.TransactionStatus.INTRANS:
        raise RuntimeError("Login assignment requires an active transaction.")
    conn.execute("SET LOCAL password_encryption = 'scram-sha-256'")
    for role in ROLES:
        conn.pgconn.change_password(role.encode("ascii"), passwords[role])
    conn.execute("ALTER ROLE distrisuite_app LOGIN")
    conn.execute("ALTER ROLE distrisuite_migrator LOGIN")
    if conn.execute(STATE_SQL).fetchone() != ("ROLES_ENABLED",):
        raise RuntimeError("Login validation failed.")


def activate(*, apply: bool = False) -> None:
    directory = ROOT / "secrets"
    admin = _read_admin(directory)
    expected = run_sql(CLUSTER_SQL + ";")

    if len(expected) != 1 or not expected[0].isdigit():
        raise RuntimeError("Cannot identify Compose cluster.")

    with (
        psycopg.connect(
            host="127.0.0.1",
            hostaddr="127.0.0.1",
            port=5433,
            dbname="distrisuite",
            user="postgres",
            password=admin.decode("ascii"),
            require_auth="scram-sha-256",
            connect_timeout=5,
            autocommit=True,
        ) as conn,
        conn.transaction(force_rollback=not apply),
    ):
        conn.execute("SET LOCAL search_path = pg_catalog")
        conn.execute("SET LOCAL lock_timeout = '5s'")
        conn.execute("SET LOCAL statement_timeout = '15s'")

        if conn.execute(CLUSTER_SQL).fetchone() != (expected[0],):
            raise RuntimeError("Cluster mismatch.")

        conn.execute("SELECT pg_advisory_xact_lock(20468, 264)")

        if conn.execute(STATE_SQL).fetchone() != ("ROLES_DISABLED",):
            raise RuntimeError("Expected disabled roles.")

        if apply:
            for role in ("postgres", *ROLES):
                subprocess.run(
                    [
                        "git",
                        "check-ignore",
                        "-q",
                        "--",
                        f"secrets/{role}_password.txt",
                    ],
                    cwd=ROOT,
                    check=True,
                    stderr=subprocess.PIPE,
                    timeout=5,
                )

        passwords = ensure_passwords(
            directory, rehearse=not apply, expected_admin=admin
        )
        assign_logins(conn, passwords)

        print("Inside transaction: ROLES_ENABLED")

    final = inspect_state(expected_cluster=expected[0])

    print(f"After {'commit' if apply else 'rollback'}: {final}")

    if final != ("ROLES_ENABLED" if apply else "ROLES_DISABLED"):
        raise RuntimeError("Unexpected final state.")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.print_usage()
        self.exit(2, "Invalid arguments. Supply at most one provisioning mode.\n")


def main() -> None:
    parser = _Parser(allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rehearse", action="store_true")
    mode.add_argument("--apply-disabled", action="store_true")
    mode.add_argument("--rehearse-logins", action="store_true")
    mode.add_argument("--activate-logins", action="store_true")
    args = parser.parse_args()

    try:
        if args.rehearse_logins or args.activate_logins:
            activate(apply=args.activate_logins)
        else:
            bootstrap(rehearse=args.rehearse, apply=args.apply_disabled)
    except (
        OSError,
        ValueError,
        RuntimeError,
        subprocess.SubprocessError,
        psycopg.Error,
    ) as exc:
        raise SystemExit(
            f"Provisioning stopped ({type(exc).__name__}). "
            "Inspect state before retrying."
        ) from None


def bootstrap(*, rehearse: bool, apply: bool) -> None:
    cluster, before = inspect_cluster()
    print(f"Database state: {before}")
    if not (rehearse or apply):
        return
    if before not in {"ABSENT", "ROLES_DISABLED"}:
        raise SystemExit("Unsafe starting state. No changes made.")
    rows = run_sql(bootstrap_sql(expected_cluster=cluster, apply=apply))
    expected = "ROLES_DISABLED" if apply else before
    if rows != ["ROLES_DISABLED", expected]:
        raise SystemExit("Unexpected result. Inspect the database before retrying.")
    print(f"Inside transaction: {rows[0]}")
    print(f"After {'commit' if apply else 'rollback'}: {rows[1]}")


if __name__ == "__main__":
    main()
