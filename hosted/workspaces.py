"""Admit visitors, run their workspaces and remove them.

Every workspace has its own directory, PostgreSQL cluster, signing key and
application process. Identifiers are never reused. A slot returns to visitors only
after the server has stopped and the files are confirmed gone.

All state changes run on one event loop. Blocking work runs in threads.
"""

import asyncio
import hashlib
import json
import logging
import os
import shutil
import signal
import sys
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from secrets import token_hex, token_urlsafe
from uuid import UUID
from weakref import WeakValueDictionary

from hosted.cluster import APP_ROLE, discard
from hosted.identity import Issuer
from hosted.limits import Bucket, Starts
from hosted.settings import Settings

log = logging.getLogger("distri.workspaces")
ROOT = Path(__file__).resolve().parents[1]
MODES = ("guided", "interactive")
DRAIN_SECONDS = 12
RETRY_SECONDS = 30


class Refused(Exception):
    def __init__(self, code: str, retry_after: int = 0):
        self.code, self.retry_after = code, retry_after


@dataclass(eq=False)
class Workspace:
    id: str
    mode: str
    root: Path
    visitor: str
    requests: Bucket
    # preparing, ready, closing or quarantined
    state: str = "preparing"
    details: dict = field(default_factory=dict)
    issuer: Issuer | None = None
    port: int | None = None
    process: asyncio.subprocess.Process | None = None
    setup: asyncio.Task | None = None
    removal: asyncio.Task | None = None
    touched: float = 0.0
    deadline: float = 0.0
    expires: int = 0
    retry_at: float = 0.0
    active: int = 0
    slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(4))
    writes: set[str] = field(default_factory=set)


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Workspaces:
    def __init__(self, settings: Settings, *, discard=discard):
        self.settings = settings
        self.base = settings.state_dir
        self.boot = self.base / ("boot-" + token_hex(8))
        self.held: dict[str, Workspace] = {}
        self.visitors: dict[str, Workspace] = {}
        # Closing workspaces whose slot is promised to their replacement.
        self.claims: set[str] = set()
        # Remember why recent sessions ended, never who used them.
        self.ended: OrderedDict[str, str] = OrderedDict()
        # One start at a time per session, so two tabs cannot replace each other blindly.
        self.turns: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self.starts = Starts(
            settings.starts_per_client,
            settings.starts_total,
            settings.start_window_seconds,
        )
        self.provisioning = asyncio.Semaphore(1)
        self.stopping = False
        self._discard = discard
        self._reaper: asyncio.Task | None = None

    # Lifecycle of the service

    async def open(self):
        await asyncio.to_thread(self._prepare_storage)
        self._reaper = asyncio.create_task(self._reap())

    def _prepare_storage(self):
        self.base.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Sessions live in memory, so nothing from an earlier run can be resumed.
        for old in self.base.glob("boot-*"):
            for root in old.iterdir():
                try:
                    self._discard(root, self.settings.pg_bin)
                except Exception as error:  # noqa: BLE001
                    log.error("stale_storage", extra={"error": type(error).__name__})
            try:
                old.rmdir()
            except OSError:
                log.error("stale_storage", extra={"error": "NotEmpty"})
        self.boot.mkdir(mode=0o700)

    async def close(self):
        self.stopping = True
        if self._reaper:
            self._reaper.cancel()
        held = list(self.held.values())
        for workspace in held:
            self.retire(workspace, "restarted")
        tasks = [w.removal for w in held if w.removal]
        if tasks:
            await asyncio.wait(tasks, timeout=22)
        if not self.held:
            await asyncio.to_thread(shutil.rmtree, self.boot, True)
        log.info("service_stopped", extra={"remaining": len(self.held)})

    @property
    def healthy(self) -> bool:
        """False only when a restart is the sole way to serve visitors again."""
        return len(self.held) < self.settings.capacity or any(
            w.state != "quarantined" for w in self.held.values()
        )

    @property
    def available(self) -> bool:
        taken = len(self.held.keys() | self.claims)
        return not self.stopping and taken < self.settings.capacity

    # Visitors

    def find(self, token: str | None) -> Workspace | None:
        """Resolve a session. Deadlines apply here even if the reaper is late."""
        workspace = self.visitors.get(digest(token)) if token else None
        if workspace and (reason := self._overdue(workspace)):
            self.retire(workspace, reason)
            return None
        return workspace

    def reason(self, token: str | None) -> str | None:
        return self.ended.get(digest(token), "lost") if token else None

    async def start(self, token, client, mode, *, replace=None):
        """Return (workspace, session token). The token is None if nothing started.

        `replace` names the workspace the visitor agreed to give up. Any other open
        workspace is left alone.
        """
        if mode not in MODES:
            raise ValueError("Unknown mode")
        turn = asyncio.Lock()
        if token:
            turn = self.turns.setdefault(digest(token), turn)
        async with turn:
            return await self._start(token, client, mode, replace)

    async def _start(self, token, client, mode, replace):
        current = self.find(token)
        if current and replace != current.id:
            if replace:
                raise Refused("WORKSPACE_CHANGED")
            if current.mode == mode:
                return current, None
            raise Refused("WORKSPACE_ACTIVE")
        if self.stopping:
            raise Refused("CAPACITY_REACHED", 30)
        if wait := self.starts.wait(client):
            raise Refused("TOO_MANY_STARTS", wait)
        if not current and not self.available:
            raise Refused("CAPACITY_REACHED", self._next_opening())
        if shutil.disk_usage(self.boot).free < self.settings.min_free_mb * 1024**2:
            log.error("low_disk")
            raise Refused("CAPACITY_REACHED", 60)
        # No await between the checks and this line. Everything the new workspace needs
        # is reserved before an open one is given up, so nobody can take it meanwhile.
        recorded = self.starts.record(client)
        if current:
            try:
                await self._take_over(current)
            except BaseException:
                self.starts.withdraw(client, recorded)
                raise
        # Tabs share one cookie. Keeping a session this service issued means a slow
        # response can never overwrite a newer one. Unknown tokens are not adopted.
        known = token and (current or digest(token) in self.ended)
        secret = token if known else token_urlsafe(32)
        self.ended.pop(digest(secret), None)
        name = token_hex(16)
        workspace = Workspace(
            id=name,
            mode=mode,
            root=self.boot / name,
            visitor=digest(secret),
            requests=Bucket(
                self.settings.requests_per_second, self.settings.request_burst
            ),
        )
        self.held[workspace.id] = workspace
        self.visitors[workspace.visitor] = workspace
        workspace.setup = asyncio.create_task(self._provision(workspace))
        return workspace, secret

    async def _take_over(self, current: Workspace):
        """Close a workspace and keep its slot. The caller must fill it without an await."""
        self.claims.add(current.id)
        try:
            self.retire(current, "replaced")
            await asyncio.wait([current.removal], timeout=20)
        finally:
            self.claims.discard(current.id)
        # Usually its slot is free now. If cleanup failed, only a spare one will do.
        if not self.available:
            raise Refused("CAPACITY_REACHED", self._next_opening())

    def _next_opening(self) -> int:
        now = time.monotonic()
        ready = [w.deadline - now for w in self.held.values() if w.state == "ready"]
        return max(15, min(120, int(min(ready, default=30))))

    @asynccontextmanager
    async def use(self, workspace: Workspace):
        """Count a business request as activity and hold off removal until it ends."""
        workspace.touched = time.monotonic()
        workspace.active += 1
        try:
            async with workspace.slots:
                yield
        finally:
            workspace.active -= 1
            workspace.touched = time.monotonic()

    def idle_left(self, workspace: Workspace) -> int:
        spent = time.monotonic() - workspace.touched
        return max(0, int(self.settings.idle_seconds - spent))

    # Provisioning. Only the child process holds administrative credentials.

    def _environment(self, extra: dict[str, str]) -> dict[str, str]:
        keep = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "HOME", "LANG", "LC_ALL")
        base = {k: v for k, v in os.environ.items() if k.upper() in keep}
        return base | {"PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1"} | extra

    async def _spawn(self, workspace, module, *args, env, stdin):
        workspace.process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            module,
            *args,
            cwd=ROOT,
            env=self._environment(env),
            stdin=stdin,
            stdout=asyncio.subprocess.PIPE,
            start_new_session=os.name == "posix",
        )
        return workspace.process

    async def _provision(self, workspace: Workspace):
        try:
            async with self.provisioning:
                started = time.monotonic()
                async with asyncio.timeout(self.settings.provision_seconds):
                    await self._set_up(workspace)
        except Exception as error:  # noqa: BLE001 - one failed visitor, not the service
            log.error(
                "workspace_failed",
                extra={"workspace": workspace.id, "error": type(error).__name__},
            )
            self.retire(workspace, "failed")
            return
        now = time.monotonic()
        workspace.touched = now
        workspace.deadline = now + self.settings.session_seconds
        workspace.expires = int(time.time()) + self.settings.session_seconds
        workspace.state = "ready"
        log.info(
            "workspace_ready",
            extra={
                "workspace": workspace.id,
                "mode": workspace.mode,
                "setup_ms": int((now - started) * 1000),
                "held": len(self.held),
            },
        )

    async def _set_up(self, workspace: Workspace):
        workspace.root.mkdir(mode=0o700)
        setup = await self._spawn(
            workspace,
            "hosted.provision",
            str(workspace.root),
            workspace.mode,
            env={"DISTRI_TEST_PG_BIN": str(self.settings.pg_bin)},
            stdin=asyncio.subprocess.DEVNULL,
        )
        output, _ = await setup.communicate()
        if setup.returncode != 0:
            raise RuntimeError("Setup failed")
        details = json.loads(output)
        business = UUID(details["business"])
        workspace.issuer = await asyncio.to_thread(Issuer, business)
        worker = await self._spawn(
            workspace,
            "hosted.worker",
            env={
                "DISTRI_AUTH_JSON": workspace.issuer.policy,
                "DISTRI_DB_HOST": "127.0.0.1",
                "DISTRI_DB_PORT": str(int(details["port"])),
                "DISTRI_DB_NAME": "distrisuite",
                "DISTRI_DB_USER": APP_ROLE,
                "DISTRI_DB_PASSWORD_FILE": str(
                    workspace.root / f"{APP_ROLE}_password.txt"
                ),
            },
            stdin=asyncio.subprocess.PIPE,
        )
        workspace.port = json.loads(await worker.stdout.readline())["port"]
        workspace.details = {
            "business": str(business),
            "name": details["name"],
            "time_zone": details["time_zone"],
        }

    # Removal

    def _overdue(self, workspace: Workspace) -> str | None:
        if workspace.state != "ready":
            return None
        now = time.monotonic()
        if workspace.process.returncode is not None:
            return "interrupted"
        if now >= workspace.deadline:
            return "expired"
        if not workspace.active and now - workspace.touched >= (
            self.settings.idle_seconds
        ):
            return "idle"
        return None

    def retire(self, workspace: Workspace, reason: str):
        """Revoke access at once, then remove in the background."""
        if workspace.state in ("closing", "quarantined"):
            return
        workspace.state = "closing"
        self.visitors.pop(workspace.visitor, None)
        self.ended[workspace.visitor] = reason
        while len(self.ended) > 500:
            self.ended.popitem(last=False)
        log.info(
            "workspace_closing", extra={"workspace": workspace.id, "reason": reason}
        )
        workspace.removal = asyncio.create_task(self._remove(workspace))

    async def _remove(self, workspace: Workspace):
        try:
            setup = workspace.setup
            if setup and not setup.done():
                setup.cancel()
                await asyncio.wait([setup])
            limit = time.monotonic() + (3 if self.stopping else DRAIN_SECONDS)
            while workspace.active and time.monotonic() < limit:
                await asyncio.sleep(0.05)
            await self._stop_process(workspace.process)
            await asyncio.to_thread(self._discard, workspace.root, self.settings.pg_bin)
        except Exception as error:  # noqa: BLE001 - keep the slot until proven clean
            workspace.state = "quarantined"
            workspace.retry_at = time.monotonic() + RETRY_SECONDS
            log.error(
                "workspace_quarantined",
                extra={"workspace": workspace.id, "error": type(error).__name__},
            )
            return
        self.held.pop(workspace.id, None)
        log.info(
            "workspace_removed",
            extra={"workspace": workspace.id, "held": len(self.held)},
        )

    async def _stop_process(self, process):
        if process is None:
            return
        if process.returncode is None and process.stdin:
            process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), 6)
            except TimeoutError:
                pass
        # An interrupted setup may have started initdb. End its whole group.
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        elif process.returncode is None:
            process.kill()
        await asyncio.wait_for(process.wait(), 10)

    async def _reap(self):
        while True:
            await asyncio.sleep(2)
            for workspace in list(self.held.values()):
                if workspace.state == "quarantined":
                    if (
                        workspace.removal.done()
                        and time.monotonic() >= workspace.retry_at
                    ):
                        workspace.removal = asyncio.create_task(self._remove(workspace))
                elif reason := self._overdue(workspace):
                    self.retire(workspace, reason)
