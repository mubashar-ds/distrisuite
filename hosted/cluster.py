"""One disposable PostgreSQL cluster per workspace. Seal it before visitors arrive."""

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

from integration.cluster import Cluster

APP_ROLE = "distrisuite_app"
# Small, disposable clusters. Durability across a host crash is worthless here
# because the whole replica, and every session, disappears with it.
SETTINGS = {
    "shared_buffers": "16MB",
    "max_connections": "16",
    "superuser_reserved_connections": "1",
    "wal_level": "minimal",
    "max_wal_senders": "0",
    "min_wal_size": "2MB",
    "max_wal_size": "32MB",
    "fsync": "off",
    "io_method": "sync",
    "max_worker_processes": "2",
    "max_parallel_workers": "0",
    "max_parallel_workers_per_gather": "0",
    "autovacuum_max_workers": "1",
    "jit": "off",
    # Statements and rejected values never reach a log.
    "log_min_messages": "fatal",
    "log_min_error_statement": "panic",
}


class WorkspaceCluster(Cluster):
    def run(self, tool, *args):
        if tool == "initdb":
            settings = dict(SETTINGS)
            if os.name == "posix":
                # Container runtimes often provide a very small /dev/shm.
                settings["dynamic_shared_memory_type"] = "mmap"
            args += ("--no-sync", "--wal-segsize=1")
            for name, value in settings.items():
                args += ("-c", f"{name}={value}")
        super().run(tool, *args)

    def seal(self):
        """Remove every privileged way in. Only the application login remains."""
        with self.admin() as conn:
            (self.data / "pg_hba.conf").write_text(
                f"host distrisuite {APP_ROLE} 127.0.0.1/32 scram-sha-256\n",
                encoding="ascii",
            )
            conn.execute("SELECT pg_reload_conf()")
            with conn.transaction():
                for role in ("distrisuite_migrator", "distrisuite_onboard", "postgres"):
                    conn.execute(f"ALTER ROLE {role} NOLOGIN PASSWORD NULL")
                logins = conn.execute(
                    "SELECT rolname FROM pg_roles WHERE rolcanlogin"
                ).fetchall()
                if logins != [(APP_ROLE,)]:
                    raise RuntimeError("Unexpected login after sealing")
        for path in self.root.glob("*.txt"):
            if path.name != f"{APP_ROLE}_password.txt":
                path.unlink()


def _owners(data: Path) -> list[int]:
    """Find server processes started with exactly this data directory (Linux)."""
    found = []
    for entry in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            command = entry.read_bytes().split(b"\0")
        except OSError:
            continue
        if str(data).encode() in command:
            found.append(int(entry.parent.name))
    return found


def _stop(data: Path, bin_dir: Path):
    pid_file = data / "postmaster.pid"
    if os.path.isdir("/proc/self"):
        # A recorded PID may belong to someone else after a container restart.
        # Signal only a process whose command line names this workspace.
        for number in (signal.SIGQUIT, signal.SIGKILL):
            deadline = time.monotonic() + 5
            while owners := _owners(data):
                for pid in owners:
                    try:
                        os.kill(pid, number)
                    except ProcessLookupError:
                        pass
                if time.monotonic() > deadline:
                    break
                time.sleep(0.05)
            else:
                return
        raise RuntimeError("Workspace database is still running")
    if not pid_file.exists():
        return
    lines = pid_file.read_text(encoding="utf-8").splitlines()
    if len(lines) < 2 or Path(lines[1]).resolve() != data:
        raise RuntimeError("Cannot verify ownership of workspace database")
    subprocess.run(
        [str(bin_dir / "pg_ctl"), "-D", str(data), "-m", "immediate", "-w", "stop"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=30,
        # The remaining PID file decides the outcome, not the exit status.
        check=False,
    )
    if pid_file.exists():
        raise RuntimeError("Workspace database is still running")


def discard(root: Path, bin_dir: Path):
    """Stop the server that owns this directory, then prove the files are gone."""
    if root.is_symlink() or root.is_junction():
        raise RuntimeError("Refusing a redirected workspace")
    if not root.exists():
        return
    _stop(root.resolve() / "data", bin_dir)
    for attempt in range(10):
        try:
            shutil.rmtree(root)
            break
        except FileNotFoundError:
            break
        except OSError:
            # Windows can hold handles briefly after a process exits.
            if attempt == 9:
                raise
            time.sleep(0.2)
    if root.exists():
        raise RuntimeError("Workspace files remain")
