"""Hosted sessions, limits and lifecycle without a database or child process."""

import asyncio
import logging
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import ClassVar
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch
from uuid import uuid4

import httpx
from pydantic import ValidationError
from starlette.requests import ClientDisconnect

from distri.api.auth import Authority, verify
from hosted.cluster import discard
from hosted.gateway import create_gateway, load_files
from hosted.identity import Issuer
from hosted.limits import Bucket, Starts, client_key
from hosted.settings import Settings
from hosted.workspaces import Refused, Workspaces

ORIGIN = "http://127.0.0.1:8080"
JSON = {"Origin": ORIGIN}


def named(session):
    """Name the workspace, as every hosted page does on a business request."""
    return {"X-Workspace": session["run"]}


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


class Limits(TestCase):
    def test_bucket_refills_at_its_rate(self):
        clock = Clock()
        bucket = Bucket(2, 3, clock)
        self.assertEqual([bucket.take() for _ in range(4)], [True, True, True, False])
        clock.now += 1
        self.assertEqual([bucket.take() for _ in range(3)], [True, True, False])

    def test_starts_are_limited_per_client_and_in_total(self):
        clock = Clock()
        starts = Starts(2, 3, 60, clock)
        for client in ("a", "a", "b"):
            self.assertEqual(starts.wait(client), 0)
            starts.record(client)
        self.assertGreater(starts.wait("a"), 0)
        self.assertGreater(starts.wait("new"), 0)
        clock.now += 60
        self.assertEqual(starts.wait("a"), 0)

    def test_client_addresses_group_ipv6_networks(self):
        self.assertEqual(client_key("2001:db8::1"), client_key("2001:db8::ffff"))
        self.assertNotEqual(client_key("2001:db8::1"), client_key("2001:db8:0:1::1"))
        self.assertEqual(client_key("::ffff:192.0.2.1"), "192.0.2.1")
        self.assertEqual(client_key("spoofed, text"), "unknown")

    def test_origins_require_https_outside_loopback(self):
        for bad in (
            "http://demo.example.com",
            "https://demo.example.com/",
            "https://user@demo.example.com",
            "*",
            "https://demo.example.com,http://127.0.0.1:8080",
        ):
            with self.assertRaises(ValidationError):
                Settings(pg_bin="x", origins=bad)
        for value in ({"session_seconds": 3601}, {"capacity": 0}):
            with self.assertRaises(ValidationError):
                Settings(pg_bin="x", **value)

    def test_a_rejected_proxy_key_is_never_printed(self):
        for bad in ("short-secret", "secret with spaces " * 3, "secrét" * 8, "s" * 257):
            with self.assertRaises(ValidationError) as caught:
                Settings(pg_bin="x", proxy_key=bad)
            self.assertNotIn(bad[:6], str(caught.exception))
        accepted = Settings(pg_bin="x", proxy_key="s" * 64)
        self.assertNotIn("ssss", repr(accepted))
        self.assertIsNone(Settings(pg_bin="x").proxy_key)

    def test_each_issuer_is_trusted_only_by_its_own_workspace(self):
        first, second = Issuer(uuid4()), Issuer(uuid4())
        token = first.authorization().removeprefix("Bearer ")
        self.assertEqual(
            verify(token, Authority.model_validate_json(first.policy)), "manager"
        )
        with self.assertRaises(Exception) as caught:
            verify(token, Authority.model_validate_json(second.policy))
        self.assertEqual(caught.exception.status, 401)
        self.assertNotIn("PRIVATE", first.policy)

    def test_only_reviewed_files_are_public(self):
        self.assertEqual(
            {name for name in load_files() if not name.endswith((".mjs", ".css"))},
            {
                "/",
                "/demo",
                "/example",
                "/mark.svg",
                "/images/hosted-supplier.png",
            },
        )

    def test_discard_refuses_an_unverified_server(self):
        # Force the PID file path. Linux otherwise checks process command lines.
        with (
            TemporaryDirectory() as parent,
            patch("hosted.cluster.os.path.isdir", return_value=False),
        ):
            data = Path(parent) / "workspace/data"
            data.mkdir(parents=True)
            (data / "postmaster.pid").write_text(f"1\n{parent}\n", encoding="ascii")
            with self.assertRaises(RuntimeError):
                discard(data.parent, Path(parent))
            self.assertTrue(data.exists())


class FakeProcess:
    returncode = None
    stdin = None


class Harness(IsolatedAsyncioTestCase):
    options: ClassVar = {}

    async def asyncSetUp(self):
        logging.getLogger("distri").setLevel(logging.CRITICAL)
        self.addCleanup(logging.getLogger("distri").setLevel, logging.NOTSET)
        self.state = self.enterContext(TemporaryDirectory())
        self.gate = asyncio.Event()
        self.gate.set()
        self.removal = asyncio.Event()
        self.removal.set()
        self.setup_error = self.discard_error = None
        self.discarded, self.upstream = [], []
        settings = Settings(
            pg_bin="unused",
            state_dir=self.state,
            min_free_mb=0,
            **{"capacity": 2, "starts_per_client": 50} | self.options,
        )
        self.spaces = Workspaces(settings, discard=self.discard)
        self.enterContext(patch.object(self.spaces, "_set_up", self.set_up))
        self.enterContext(patch.object(self.spaces, "_stop_process", self.stop))
        self.app = create_gateway(settings, self.spaces)
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        await self.app.state.client.aclose()
        self.app.state.client = httpx.AsyncClient(
            transport=httpx.MockTransport(self.reply)
        )

    def discard(self, root, bin_dir):
        if self.discard_error:
            raise self.discard_error
        self.discarded.append(root)

    async def stop(self, process):
        await self.removal.wait()

    async def set_up(self, workspace):
        await self.gate.wait()
        if self.setup_error:
            raise self.setup_error
        workspace.process = FakeProcess()
        workspace.port = 1000 + len(self.spaces.held)
        business = uuid4()
        workspace.issuer = Issuer(business)
        workspace.details = {
            "business": str(business),
            "name": "Sample",
            "time_zone": "Asia/Karachi",
        }

    def reply(self, request):
        self.upstream.append(request)
        return httpx.Response(201, json={"ok": True}, headers={"set-cookie": "x=1"})

    def visitor(self):
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url=ORIGIN
        )
        self.addAsyncCleanup(client.aclose)
        return client

    async def settle(self):
        for _ in range(20):
            await asyncio.sleep(0.005)

    async def end(self, client, session):
        return await client.post(
            "/visitor/end", json={"workspace": session["run"]}, headers=JSON
        )

    async def opened(self, mode="guided"):
        client = self.visitor()
        result = await client.post(
            "/visitor/session", json={"mode": mode}, headers=JSON
        )
        self.assertEqual(result.status_code, 202, result.text)
        await self.settle()
        return client, (await client.get("/visitor/session")).json()


class Sessions(Harness):
    async def test_refresh_and_duplicate_tab_keep_one_workspace(self):
        client, first = await self.opened()
        self.assertEqual(first["state"], "ready")
        self.assertNotIn("token", first)
        again = await client.post(
            "/visitor/session", json={"mode": "guided"}, headers=JSON
        )
        self.assertEqual(again.json()["run"], first["run"])
        self.assertEqual(len(self.spaces.held), 1)
        cookie = (
            await self.visitor().post(
                "/visitor/session", json={"mode": "guided"}, headers=JSON
            )
        ).headers["set-cookie"]
        for part in ("HttpOnly", "SameSite=strict", "Path=/"):
            self.assertIn(part, cookie)

    async def test_switching_needs_confirmation_and_removes_the_old_workspace(self):
        client, first = await self.opened()
        other = {"mode": "interactive"}
        refused = await client.post("/visitor/session", json=other, headers=JSON)
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(refused.json()["error"]["code"], "WORKSPACE_ACTIVE")
        accepted = await client.post(
            "/visitor/session", json=other | {"replace": first["run"]}, headers=JSON
        )
        self.assertEqual(accepted.status_code, 202)
        await self.settle()
        second = (await client.get("/visitor/session")).json()
        self.assertTrue(second["populated"])
        self.assertNotEqual(first["run"], second["run"])
        self.assertEqual([root.name for root in self.discarded], [first["run"]])

    async def test_capacity_refuses_without_disturbing_visitors(self):
        first, session = await self.opened()
        await self.opened()
        refused = await self.visitor().post(
            "/visitor/session", json={"mode": "guided"}, headers=JSON
        )
        self.assertEqual(refused.status_code, 503)
        self.assertEqual(refused.json()["error"]["code"], "CAPACITY_REACHED")
        self.assertGreater(int(refused.headers["retry-after"]), 0)
        self.assertNotIn("set-cookie", refused.headers)
        self.assertFalse(
            (await self.visitor().get("/visitor/session")).json()["available"]
        )
        for path in ("/", "/example"):
            self.assertEqual((await self.visitor().get(path)).status_code, 200)
        await self.end(first, session)
        await self.settle()
        await self.opened()

    async def test_preparing_workspaces_count_towards_capacity(self):
        self.gate.clear()
        clients = [self.visitor() for _ in range(5)]
        results = await asyncio.gather(
            *(
                c.post("/visitor/session", json={"mode": "guided"}, headers=JSON)
                for c in clients
            )
        )
        self.assertEqual(
            sorted(r.status_code for r in results), [202, 202, 503, 503, 503]
        )
        self.gate.set()

    async def test_unknown_session_is_lost_and_cannot_reach_a_workspace(self):
        await self.opened()
        client = self.visitor()
        client.cookies.set("distri", "guessed")
        self.assertEqual(
            (await client.get("/visitor/session")).json()["reason"], "lost"
        )
        denied = await client.get(f"/api/v1/businesses/{uuid4()}/overview")
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(self.upstream, [])

    async def test_failed_setup_releases_its_slot(self):
        self.setup_error = RuntimeError("secret detail")
        _, session = await self.opened()
        self.assertEqual((session["state"], session["reason"]), ("ended", "failed"))
        self.assertNotIn("secret", str(session))
        self.assertEqual((len(self.discarded), self.spaces.held), (1, {}))

    async def test_uncertain_cleanup_keeps_the_slot_until_verified(self):
        self.discard_error = OSError()
        for _ in range(2):
            client, session = await self.opened()
            await self.end(client, session)
            await self.settle()
        self.assertEqual({w.state for w in self.spaces.held.values()}, {"quarantined"})
        self.assertFalse(self.spaces.available)
        self.assertEqual((await client.get("/health/live")).status_code, 503)
        self.discard_error = None
        for workspace in list(self.spaces.held.values()):
            await self.spaces._remove(workspace)
        self.assertEqual((await client.get("/health/live")).status_code, 200)
        self.assertTrue(self.spaces.available)

    async def test_interrupted_process_ends_the_session(self):
        client, _ = await self.opened()
        next(iter(self.spaces.held.values())).process.returncode = 1
        self.assertEqual(
            (await client.get("/visitor/session")).json()["reason"], "interrupted"
        )


class Tabs(Harness):
    """One client stands for every tab of a browser, because tabs share its cookie."""

    options: ClassVar = {"capacity": 3}

    async def replace(self, client, session, mode="interactive"):
        body = {"mode": mode, "replace": session["run"]}
        return await client.post("/visitor/session", json=body, headers=JSON)

    async def replaced(self):
        client, old = await self.opened()
        self.assertEqual((await self.replace(client, old)).status_code, 202)
        await self.settle()
        new = (await client.get("/visitor/session")).json()
        self.assertEqual(new["state"], "ready")
        self.assertNotEqual(new["run"], old["run"])
        return client, old, new

    async def assert_current(self, client, session):
        now = (await client.get("/visitor/session")).json()
        self.assertEqual((now["state"], now["run"]), ("ready", session["run"]))
        result = await client.get(
            f"/api/v1/businesses/{session['business']}/overview",
            headers=named(session),
        )
        self.assertEqual(result.status_code, 201)

    def assert_changed(self, result, status):
        self.assertEqual(result.status_code, status, result.text)
        self.assertEqual(result.json()["error"]["code"], "WORKSPACE_CHANGED")
        self.assertNotIn("set-cookie", result.headers)

    async def test_stale_tab_cannot_end_a_newer_workspace(self):
        client, old, new = await self.replaced()
        self.assert_changed(await self.end(client, old), 409)
        await self.assert_current(client, new)
        self.assertEqual((await self.end(client, new)).status_code, 200)
        await self.settle()
        ended = (await client.get("/visitor/session")).json()
        self.assertEqual((ended["state"], ended["reason"]), ("ended", "closed"))
        self.assertEqual(self.spaces.held, {})

    async def test_stale_confirmation_cannot_replace_a_newer_workspace(self):
        client, old, new = await self.replaced()
        for mode in ("guided", "interactive"):
            self.assert_changed(await self.replace(client, old, mode), 409)
        await self.assert_current(client, new)
        self.assertEqual((await self.replace(client, new, "guided")).status_code, 202)

    async def test_stale_business_request_leaves_a_newer_workspace_untouched(self):
        client, old, new = await self.replaced()
        workspace = self.spaces.held[new["run"]]
        workspace.touched -= 500
        for business in (old["business"], new["business"]):
            result = await client.post(
                f"/api/v1/businesses/{business}/sales",
                json={},
                headers=JSON | {"X-Workspace": old["run"], "Idempotency-Key": "old"},
            )
            self.assert_changed(result, 401)
        self.assertEqual((self.upstream, workspace.writes), ([], set()))
        self.assertLessEqual(self.spaces.idle_left(workspace), 400)
        await self.assert_current(client, new)
        self.assertNotIn("x-workspace", self.upstream[-1].headers)

    async def test_business_requests_need_exactly_one_matching_workspace(self):
        client, session = await self.opened()
        workspace = self.spaces.held[session["run"]]
        workspace.touched -= 500
        workspace.requests.rate = 0
        touched, level = workspace.touched, workspace.requests.level
        path = f"/api/v1/businesses/{session['business']}/sales"
        run = session["run"].encode()
        for names in (
            [],
            [b""],
            [b" "],
            [run, run],
            [run, b"other"],
            [b"other", run],
            [run + b", " + run],
            [b"0" * 32],
            [run.upper() + b"0"],
            [b"\xff"],
        ):
            for method in ("GET", "POST"):
                with self.subTest(names=names, method=method):
                    headers = [(b"Origin", ORIGIN.encode()), (b"Idempotency-Key", b"k")]
                    headers += [(b"X-Workspace", name) for name in names]
                    self.assert_changed(
                        await client.request(method, path, headers=headers), 401
                    )
        self.assertEqual((self.upstream, workspace.writes), ([], set()))
        self.assertEqual(
            (workspace.touched, workspace.requests.level, workspace.active),
            (touched, level, 0),
        )
        self.assertEqual(workspace.state, "ready")
        accepted = await client.post(
            path, json={}, headers=JSON | named(session) | {"Idempotency-Key": "k"}
        )
        self.assertEqual(accepted.status_code, 201)
        self.assertEqual((len(self.upstream), workspace.writes), (1, {"k"}))
        self.assertGreater(workspace.touched, touched)
        self.assertNotIn("x-workspace", self.upstream[0].headers)

    async def test_simultaneous_replacements_create_one_workspace(self):
        client, old = await self.opened()
        results = await asyncio.gather(*(self.replace(client, old) for _ in range(3)))
        self.assertEqual(sorted(r.status_code for r in results), [202, 409, 409])
        for result in results:
            if result.status_code == 409:
                self.assert_changed(result, 409)
        await self.settle()
        [held] = self.spaces.held
        self.assertNotEqual(held, old["run"])

    async def test_late_responses_cannot_sign_out_the_newer_workspace(self):
        client, old = await self.opened()
        before = dict(client.cookies)
        ended = await self.end(client, old)
        self.assertNotIn("set-cookie", ended.headers)
        # Ending twice is harmless when nothing newer is open.
        self.assertEqual((await self.end(client, old)).status_code, 200)
        await client.post("/visitor/session", json={"mode": "guided"}, headers=JSON)
        await self.settle()
        self.assertEqual(dict(client.cookies), before)
        new = (await client.get("/visitor/session")).json()
        self.assertNotEqual(new["run"], old["run"])
        await self.assert_current(client, new)

    async def test_only_sessions_issued_here_are_continued(self):
        client = self.visitor()
        result = await client.post(
            "/visitor/session",
            json={"mode": "guided"},
            headers=JSON | {"Cookie": "distri=chosen-by-someone-else"},
        )
        self.assertEqual(result.status_code, 202)
        self.assertNotIn("chosen-by-someone-else", result.headers["set-cookie"])

    async def test_a_workspace_can_be_ended_while_it_is_prepared(self):
        self.gate.clear()
        client, session = await self.opened()
        self.assertEqual(session["state"], "preparing")
        self.assertEqual((await self.end(client, session)).status_code, 200)
        await self.settle()
        self.assertEqual(self.spaces.held, {})


class Admission(Harness):
    """Hold one replacement at the removal of its old workspace, then act around it."""

    options: ClassVar = {"starts_per_client": 3, "starts_total": 9}

    async def token(self, client="a"):
        _, token = await self.spaces.start(None, client, "guided")
        await self.settle()
        return token, self.spaces.find(token)

    async def replacing(self, token, old, client="a"):
        """Return once the old workspace is closing and the replacement waits for it."""
        closing = asyncio.Event()

        async def stop(process):
            closing.set()
            await self.removal.wait()

        self.removal.clear()
        with patch.object(self.spaces, "_stop_process", stop):
            task = asyncio.create_task(
                self.spaces.start(token, client, "interactive", replace=old.id)
            )
            await closing.wait()
        return task

    async def refused(self, start):
        with self.assertRaises(Refused) as caught:
            await start
        return caught.exception

    async def assert_limit_holds(self, rival, used):
        token, old = await self.token()
        for _ in range(used):
            self.spaces.starts.record("a")
        task = await self.replacing(token, old)
        try:
            refusal = await self.refused(self.spaces.start(None, rival, "guided"))
        finally:
            self.removal.set()
            workspace, _ = await task
        self.assertEqual(refusal.code, "TOO_MANY_STARTS")
        # Nearly the whole window remains, because every start has just been counted.
        self.assertIn(refusal.retry_after, (599, 600, 601))
        self.assertEqual(workspace.mode, "interactive")

    async def test_waiting_replacement_counts_towards_its_client_limit(self):
        await self.assert_limit_holds("a", used=1)
        self.assertEqual(len(self.spaces.starts.clients["a"]), 3)

    async def test_waiting_replacement_counts_towards_the_total_limit(self):
        self.spaces.starts.per_client = 50
        await self.assert_limit_holds("b", used=7)
        self.assertEqual(len(self.spaces.starts.all), 9)

    async def test_released_slot_belongs_to_the_replacement(self):
        token, old = await self.token()
        await self.token("b")
        remove, refusals = self.spaces._remove, []

        async def remove_then_rival(workspace):
            await remove(workspace)
            # The first moment at which the slot looks free to anyone else.
            self.assertNotIn(workspace.id, self.spaces.held)
            self.assertFalse(self.spaces.available)
            refusals.append(await self.refused(self.spaces.start(None, "c", "guided")))

        with patch.object(self.spaces, "_remove", remove_then_rival):
            workspace, same = await self.spaces.start(
                token, "a", "interactive", replace=old.id
            )
        self.assertEqual([r.code for r in refusals], ["CAPACITY_REACHED"])
        self.assertEqual((same, len(self.spaces.held)), (token, 2))
        self.assertIn(workspace.id, self.spaces.held)

    async def test_waiting_replacement_does_not_block_other_visitors(self):
        token, old = await self.token()
        task = await self.replacing(token, old)
        # Capacity is two. The closing workspace and its successor share one slot.
        await self.spaces.start(None, "b", "guided")
        self.assertFalse(task.done())
        self.removal.set()
        await task
        self.assertEqual(len(self.spaces.held), 2)

    async def test_refused_replacement_keeps_the_open_workspace(self):
        token, old = await self.token()
        for cause in ("limit", "disk"):
            with self.subTest(cause=cause):
                if cause == "limit":
                    limit = patch.object(self.spaces.starts, "per_client", 1)
                else:
                    limit = patch(
                        "hosted.workspaces.shutil.disk_usage",
                        return_value=SimpleNamespace(free=-1),
                    )
                with limit:
                    await self.refused(
                        self.spaces.start(token, "a", "interactive", replace=old.id)
                    )
                self.assertIs(self.spaces.find(token), old)
                self.assertEqual(old.state, "ready")
                self.assertEqual(len(self.spaces.starts.all), 1)

    async def test_failed_cleanup_returns_the_start_and_the_claim(self):
        token, old = await self.token()
        await self.token("b")
        self.discard_error = OSError()
        refusal = await self.refused(
            self.spaces.start(token, "a", "interactive", replace=old.id)
        )
        self.assertEqual(refusal.code, "CAPACITY_REACHED")
        self.assertEqual(old.state, "quarantined")
        self.assertEqual(len(self.spaces.starts.clients["a"]), 1)
        self.assertEqual(len(self.spaces.starts.all), 2)
        self.discard_error = None
        await self.spaces._remove(old)
        self.assertTrue(self.spaces.available)

    async def test_shutdown_during_replacement_starts_nothing(self):
        token, old = await self.token()
        task = await self.replacing(token, old)
        self.spaces.stopping = True
        self.removal.set()
        self.assertEqual((await self.refused(task)).code, "CAPACITY_REACHED")
        self.assertEqual(self.spaces.held, {})
        self.assertEqual(len(self.spaces.starts.all), 1)

    async def test_cancelled_replacement_leaves_no_claim(self):
        token, old = await self.token()
        await self.token("b")
        task = await self.replacing(token, old)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.removal.set()
        await asyncio.wait([old.removal])
        self.assertEqual(len(self.spaces.starts.all), 2)
        self.assertTrue(self.spaces.available)

    async def test_competing_replacements_and_newcomers_stay_within_capacity(self):
        self.spaces.starts.per_client = self.spaces.starts.total = 50
        mine = [await self.token(c) for c in "ab"]
        tasks = [await self.replacing(token, old) for token, old in mine]
        for client in "cdef":
            self.assertEqual(
                (await self.refused(self.spaces.start(None, client, "guided"))).code,
                "CAPACITY_REACHED",
            )
        self.removal.set()
        opened = [(await task)[0].id for task in tasks]
        self.assertEqual(sorted(self.spaces.held), sorted(opened))


class Commands(Harness):
    async def test_interrupted_bodies_are_refused_without_side_effects(self):
        client, session = await self.opened()
        for failure in (TimeoutError, ClientDisconnect):
            for path in ("/visitor/session", "/visitor/end"):
                with (
                    self.subTest(failure=failure, path=path),
                    patch("hosted.gateway.read_body", side_effect=failure),
                ):
                    result = await client.post(path, json={}, headers=JSON)
                    self.assertEqual(result.status_code, 408)
                    self.assertEqual(result.json()["error"]["code"], "REQUEST_TIMEOUT")
        self.assertEqual(list(self.spaces.held), [session["run"]])

    async def test_a_stalled_upload_times_out(self):
        async def stalled():
            yield b"{"
            await asyncio.sleep(5)

        with patch("hosted.gateway.BODY_SECONDS", 0.05):
            result = await self.visitor().post(
                "/visitor/session", content=stalled(), headers=JSON
            )
        self.assertEqual(result.status_code, 408)
        self.assertEqual(self.spaces.held, {})

    async def test_invalid_commands_keep_their_error_contract(self):
        client, session = await self.opened()
        for path, body, status, code in (
            ("/visitor/session", b"", 400, "MALFORMED_JSON"),
            ("/visitor/session", b"\xff", 400, "MALFORMED_JSON"),
            ("/visitor/session", b" " * 1025, 400, "MALFORMED_JSON"),
            ("/visitor/session", b"[]", 422, "INVALID_INPUT"),
            ("/visitor/session", b'{"mode":"other"}', 422, "INVALID_INPUT"),
            (
                "/visitor/session",
                b'{"mode":"guided","replace":true}',
                422,
                "INVALID_INPUT",
            ),
            ("/visitor/end", b"{", 400, "MALFORMED_JSON"),
            ("/visitor/end", b"{}", 422, "INVALID_INPUT"),
            ("/visitor/end", b'{"workspace":1}', 422, "INVALID_INPUT"),
        ):
            with self.subTest(path=path, body=body[:40]):
                result = await client.post(path, content=body, headers=JSON)
                self.assertEqual(result.status_code, status)
                self.assertEqual(result.json()["error"]["code"], code)
        self.assertEqual(list(self.spaces.held), [session["run"]])


class Expiry(Harness):
    async def test_idle_and_absolute_limits_apply_at_once(self):
        for change, reason in (("touched", "idle"), ("deadline", "expired")):
            client, session = await self.opened()
            workspace = self.spaces.held[session["run"]]
            past = {"touched": time.monotonic() - 901, "deadline": time.monotonic() - 1}
            setattr(workspace, change, past[change])
            before = len(self.upstream)
            denied = await client.get(
                f"/api/v1/businesses/{session['business']}/overview",
                headers=named(session),
            )
            self.assertEqual(denied.status_code, 401)
            self.assertEqual(denied.json()["error"]["code"], "SESSION_ENDED")
            self.assertEqual(len(self.upstream), before)
            self.assertEqual(
                (await client.get("/visitor/session")).json()["reason"], reason
            )
            await self.settle()

    async def test_status_checks_do_not_extend_a_workspace(self):
        client, session = await self.opened()
        workspace = self.spaces.held[session["run"]]
        workspace.touched -= 100
        self.assertLessEqual(
            (await client.get("/visitor/session")).json()["idle_left"], 800
        )
        await client.get(
            f"/api/v1/businesses/{session['business']}/overview",
            headers=named(session),
        )
        self.assertGreater(
            (await client.get("/visitor/session")).json()["idle_left"], 890
        )

    async def test_removal_waits_for_an_active_request(self):
        client, session = await self.opened()
        workspace = self.spaces.held[session["run"]]
        async with self.spaces.use(workspace):
            await self.end(client, session)
            await asyncio.sleep(0.15)
            self.assertEqual(self.discarded, [])
        await asyncio.sleep(0.15)
        self.assertEqual(len(self.discarded), 1)


class Forwarding(Harness):
    options: ClassVar = {"writes_per_workspace": 2, "request_burst": 12}

    async def test_only_server_authority_reaches_the_workspace(self):
        client, session = await self.opened()
        path = f"/api/v1/businesses/{session['business']}/sales?after=a%2Fb"
        result = await client.post(
            path,
            json={},
            headers=JSON
            | named(session)
            | {
                "Authorization": "Bearer forged",
                "X-Forwarded-For": "1.2.3.4",
                "Idempotency-Key": "one",
            },
        )
        self.assertEqual(result.status_code, 201)
        self.assertNotIn("set-cookie", result.headers)
        [sent] = self.upstream
        self.assertEqual(sent.url.raw_path.decode(), path)
        self.assertEqual(sent.headers.get_list("authorization")[0][:10], "Bearer eyJ")
        self.assertEqual(len(sent.headers.get_list("authorization")), 1)
        self.assertEqual(sent.headers["idempotency-key"], "one")
        for name in ("cookie", "x-forwarded-for", "origin"):
            self.assertNotIn(name, sent.headers)

    async def test_writes_requests_and_bodies_are_bounded(self):
        client, session = await self.opened()
        path = f"/api/v1/businesses/{session['business']}/sales"

        async def post(key, **kw):
            kw = kw or {"json": {}}
            headers = JSON | named(session) | {"Idempotency-Key": key}
            return (await client.post(path, headers=headers, **kw)).status_code

        self.assertEqual(await post("a", content=b"x" * (128 * 1024 + 1)), 413)
        self.assertEqual([await post(k) for k in "abc"], [201, 201, 403])
        self.assertEqual(await post("a"), 201, "A retry is still accepted")
        statuses = [
            (await client.get(path, headers=named(session))).status_code
            for _ in range(12)
        ]
        self.assertIn(429, statuses)

    async def test_lost_reply_is_reported_as_unconfirmed(self):
        client, session = await self.opened()

        def drop(request):
            raise httpx.ReadError("private detail")

        self.app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(drop))
        result = await client.post(
            f"/api/v1/businesses/{session['business']}/sales",
            json={},
            headers=JSON | named(session),
        )
        self.assertEqual(result.status_code, 502)
        self.assertEqual(result.json()["error"]["code"], "RESULT_UNCONFIRMED")
        self.assertNotIn("private", result.text)

    async def test_foreign_hosts_and_origins_are_rejected(self):
        client, session = await self.opened()
        for headers in (
            {},
            {"Origin": "https://other.invalid"},
            {"Origin": "null"},
            {"Origin": ORIGIN, "Host": "other.invalid"},
        ):
            result = await client.post(
                "/visitor/end", json={"workspace": session["run"]}, headers=headers
            )
            self.assertEqual(result.status_code, 403)
        self.assertEqual(
            (await client.get("/", headers={"Host": "other.invalid"})).status_code, 403
        )
        # Platform probes address the container directly.
        probe = await client.get("/health/ready", headers={"Host": "10.0.0.1:8080"})
        self.assertEqual(probe.status_code, 200)
        self.assertEqual(
            (await client.get("/visitor/session")).json()["run"], session["run"]
        )

    async def test_pages_restrict_scripts_and_hide_source_files(self):
        client = self.visitor()
        for path in ("/", "/demo", "/app.mjs"):
            result = await client.get(path)
            self.assertEqual(result.status_code, 200)
            self.assertIn(
                "default-src 'self'", result.headers["content-security-policy"]
            )
        example = await client.get("/example")
        self.assertIn("default-src 'none'", example.headers["content-security-policy"])
        self.assertIn("INV-104", example.text)
        for path in (
            "/index.html",
            "/hosted/gateway.py",
            "/pyproject.toml",
            "/session",
        ):
            self.assertEqual((await client.get(path)).status_code, 404)
        for path in ("/demo/", "/example/", "/visitor/session/"):
            result = await client.get(path)
            self.assertEqual(result.status_code, 404)
            self.assertNotIn("location", result.headers)


class Clients(Harness):
    options: ClassVar = {"starts_per_client": 1, "trust_forwarded": True, "capacity": 5}

    async def test_only_the_platform_address_counts(self):
        async def start(forwarded):
            return (
                await self.visitor().post(
                    "/visitor/session",
                    json={"mode": "guided"},
                    headers=JSON | {"X-Forwarded-For": forwarded},
                )
            ).status_code

        self.assertEqual(await start("9.9.9.9, 192.0.2.1"), 202)
        self.assertEqual(await start("8.8.8.8, 192.0.2.1"), 429)
        self.assertEqual(await start("192.0.2.1, 192.0.2.2"), 202)


class Proxied(Harness):
    KEY = "k" * 64
    options: ClassVar = {
        "starts_per_client": 1,
        "trust_forwarded": True,
        "capacity": 9,
        "proxy_key": KEY,
    }

    async def start(self, *headers, ingress="198.51.100.7"):
        """Azure sees one proxy address for every visitor who arrives through it."""
        headers = [("Origin", ORIGIN), ("X-Forwarded-For", ingress), *headers]
        with self.assertLogs("distri.gateway", "INFO") as logs:
            result = await self.visitor().post(
                "/visitor/session", json={"mode": "guided"}, headers=headers
            )
        self.assertNotIn(self.KEY, str([vars(r) for r in logs.records]))
        self.assertNotIn("192.0.2", str([vars(r) for r in logs.records]))
        return result.status_code, logs.records[0].client_source

    async def test_visitors_behind_the_proxy_are_counted_separately(self):
        key = ("X-Distri-Proxy-Key", self.KEY)
        one, two = (("X-Distri-Client", f"192.0.2.{n}") for n in (1, 2))
        self.assertEqual(await self.start(key, one), (202, "proxy"))
        self.assertEqual(await self.start(key, two), (202, "proxy"))
        self.assertEqual(await self.start(key, one), (429, "proxy"))
        # The same person cannot gain starts by going to Azure directly.
        self.assertEqual(await self.start(ingress="192.0.2.1"), (429, "direct"))

    async def test_an_unproven_client_address_is_ignored(self):
        self.assertEqual(await self.start(), (202, "direct"))
        for n, keys in enumerate(
            (["wrong"], ["é"], [""], [self.KEY, self.KEY], [self.KEY + "k"])
        ):
            forged = [("X-Distri-Proxy-Key", k.encode("latin-1")) for k in keys]
            result = await self.start(*forged, ("X-Distri-Client", f"192.0.2.{n}"))
            self.assertEqual(result, (429, "proxy_refused"))
        no_key = await self.start(("X-Distri-Client", "192.0.2.50"))
        self.assertEqual(no_key, (429, "direct"))

    async def test_a_missing_or_repeated_client_address_shares_one_limit(self):
        key = ("X-Distri-Proxy-Key", self.KEY)
        client = ("X-Distri-Client", "192.0.2.1")
        self.assertEqual(await self.start(key), (202, "proxy"))
        self.assertEqual(await self.start(key, client, client), (429, "proxy"))

    async def test_proxy_headers_never_reach_a_workspace(self):
        client, session = await self.opened()
        await client.get(
            f"/api/v1/businesses/{session['business']}/overview",
            headers=named(session)
            | {"X-Distri-Proxy-Key": self.KEY, "X-Distri-Client": "192.0.2.1"},
        )
        [sent] = self.upstream
        self.assertFalse([h for h in sent.headers if h.startswith("x-distri")])

    async def test_child_processes_do_not_inherit_the_key(self):
        with patch.dict("os.environ", {"DISTRI_DEMO_PROXY_KEY": self.KEY}):
            self.assertNotIn(self.KEY, self.spaces._environment({}).values())


class Shutdown(Harness):
    async def test_shutdown_removes_every_workspace_and_refuses_new_ones(self):
        await self.opened()
        self.gate.clear()
        await self.opened()
        await self.spaces.close()
        self.assertEqual((self.spaces.held, len(self.discarded)), ({}, 2))
        with self.assertRaises(Refused):
            await self.spaces.start(None, "a", "guided")
        self.assertEqual((await self.visitor().get("/health/ready")).status_code, 503)

    async def test_earlier_storage_is_discarded_never_adopted(self):
        old = SimpleNamespace(root=Path(self.state) / "boot-old" / "workspace")
        old.root.mkdir(parents=True)
        later = Workspaces(self.spaces.settings)
        await asyncio.to_thread(later._prepare_storage)
        self.assertFalse(old.root.parent.exists())
        self.assertEqual(later.held, {})
