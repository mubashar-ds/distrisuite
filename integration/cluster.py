"""Disposable SCRAM cluster shared by local demo and integration tests."""

import os
import socket
import subprocess
from contextlib import contextmanager
from pathlib import Path
from secrets import token_hex

import psycopg

from scripts import provision_local_db as db

BIN = os.getenv("DISTRI_TEST_PG_BIN")
HOST = "127.0.0.1"


class Cluster:
    def __init__(self, root: Path):
        self.root = root
        self.data = root / "data"
        self.admin_file = root / "postgres_password.txt"
        self.admin_file.write_text(token_hex(32), encoding="ascii")
        self.admin_file.chmod(0o600)
        with socket.socket() as sock:
            sock.bind((HOST, 0))
            self.port = sock.getsockname()[1]
        if self.port in (5432, 5433):
            raise RuntimeError("Refusing a development port")

    def run(self, tool: str, *args: str):
        executable = Path(BIN).resolve(strict=True) / tool
        subprocess.run(
            [str(executable), "-D", str(self.data), *args],
            cwd=self.root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            check=True,
            timeout=45,
        )

    def start(self):
        self.run(
            "pg_ctl",
            "-w",
            "-t",
            "30",
            "-l",
            str(self.root / "server.log"),
            "-o",
            f"-h {HOST} -p {self.port}" + (" -k ''" if os.name != "nt" else ""),
            "start",
        )

    def stop(self):
        pid = self.data / "postmaster.pid"
        lines = pid.read_text(encoding="utf-8").splitlines()
        if (
            len(lines) < 4
            or not lines[0].isdecimal()
            or Path(lines[1]).resolve() != self.data.resolve()
            or lines[3] != str(self.port)
            or self.data.resolve().parent != self.root.resolve()
        ):
            raise RuntimeError("Cannot verify ownership of temporary server")
        self.run("pg_ctl", "-w", "-t", "30", "-m", "fast", "stop")

    @contextmanager
    def admin(self, database="distrisuite"):
        with psycopg.connect(
            host=HOST,
            hostaddr=HOST,
            port=self.port,
            user="postgres",
            dbname=database,
            password=self.admin_file.read_text(encoding="ascii"),
            require_auth="scram-sha-256",
            connect_timeout=3,
            autocommit=True,
        ) as conn:
            actual = conn.execute("SHOW data_directory").fetchone()[0]
            if not self.data.samefile(actual):
                raise RuntimeError("Refusing an unrelated database cluster")
            yield conn

    def initialize(self):
        self.run(
            "initdb",
            "-U",
            "postgres",
            "-A",
            "scram-sha-256",
            "--no-locale",
            "-E",
            "UTF8",
            f"--pwfile={self.admin_file}",
        )
        self.start()
        with self.admin("postgres") as conn:
            conn.execute("CREATE DATABASE distrisuite")
        with self.admin() as conn:
            cluster = conn.execute(db.CLUSTER_SQL).fetchone()[0]
            for apply, expected in [
                (False, "ABSENT"),
                (True, "ROLES_DISABLED"),
                (True, "ROLES_DISABLED"),
            ]:
                conn.execute(db.bootstrap_sql(expected_cluster=cluster, apply=apply))
                if conn.execute(db.STATE_SQL).fetchone() != (expected,):
                    raise RuntimeError("Unexpected bootstrap state")
            for apply in (False, True):
                with conn.transaction(force_rollback=not apply):
                    passwords = db.ensure_passwords(self.root, rehearse=not apply)
                    db.assign_logins(conn, passwords)
                state = "ROLES_ENABLED" if apply else "ROLES_DISABLED"
                if conn.execute(db.STATE_SQL).fetchone() != (state,):
                    raise RuntimeError("Unexpected activation state")
        for prefix, role in zip(
            ("DISTRI_DB_", "DISTRI_MIGRATION_DB_"), db.ROLES, strict=True
        ):
            os.environ.update(
                {
                    prefix + "HOST": HOST,
                    prefix + "PORT": str(self.port),
                    prefix + "NAME": "distrisuite",
                    prefix + "USER": role,
                    prefix + "PASSWORD_FILE": str(self.root / f"{role}_password.txt"),
                }
            )
