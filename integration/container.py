"""Opt-in acceptance of the built image. Creates and removes only its own containers.

python -m integration.container IMAGE measure --cpus 1 --memory 2g
python -m integration.container IMAGE lifecycle
python -m integration.container IMAGE browser --chrome PATH_TO_BROWSER
"""

import argparse
import json
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory

import httpx


def docker(*args, check=True, stderr=subprocess.PIPE):
    result = subprocess.run(
        ["docker", *args],
        stdout=subprocess.PIPE,
        stderr=stderr,
        text=True,
        timeout=60,
        check=False,
    )
    if check and result.returncode:
        raise RuntimeError(f"docker {args[0]} failed: {(result.stderr or '').strip()}")
    return result.stdout.strip()


class Container:
    def __init__(self, image, cpus, memory, **settings):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.name = "distri-acceptance-" + token_hex(6)
        self.origin = f"http://127.0.0.1:{port}"
        settings["origins"] = self.origin
        options = []
        for name, value in settings.items():
            options += ["-e", f"DISTRI_DEMO_{name.upper()}={value}"]
        self.started = time.monotonic()
        docker(
            *("run", "-d", "--name", self.name, "-p", f"127.0.0.1:{port}:8080"),
            *("--cpus", cpus, "--memory", memory, "--memory-swap", memory),
            *("--cap-drop", "ALL", "--security-opt", "no-new-privileges"),
            *options,
            image,
        )

    def __enter__(self):
        return self

    def __exit__(self, kind, *details):
        if kind:
            lines = [x for x in self.logs().splitlines() if '"http_status": 2' not in x]
            print("\n".join(lines[-15:]), flush=True)
        docker("rm", "-f", "-v", self.name, check=False)

    def shell(self, command, check=True):
        return docker("exec", self.name, "sh", "-c", command, check=check)

    def logs(self):
        return docker("logs", self.name, stderr=subprocess.STDOUT)

    def ready(self):
        while time.monotonic() - self.started < 40:
            try:
                if httpx.get(self.origin + "/health/ready").status_code == 200:
                    return time.monotonic() - self.started
            except httpx.HTTPError:
                time.sleep(0.03)
        raise RuntimeError("Container did not become ready")

    def memory(self):
        """Process memory in MiB, without reclaimable file cache."""
        stat = dict(
            line.split()
            for line in self.shell("cat /sys/fs/cgroup/memory.stat").split("\n")
        )
        return round((int(stat["anon"]) + int(stat["shmem"])) / 2**20)

    def disk(self):
        used = self.shell("du -sm /var/lib/distrisuite")
        return int(used.split()[0])


class Visitor:
    def __init__(self, box):
        self.http = httpx.Client(
            base_url=box.origin, headers={"Origin": box.origin}, timeout=30
        )
        self.session = {}

    def start(self, mode):
        return self.http.post("/visitor/session", json={"mode": mode})

    def status(self):
        return self.http.get("/visitor/session").json()

    def until(self, *states, seconds=60):
        limit = time.monotonic() + seconds
        while time.monotonic() < limit:
            self.session = self.status()
            if run := self.session.get("run"):
                self.http.headers["X-Workspace"] = run
            if self.session["state"] in states:
                return self.session
            time.sleep(0.1)
        raise RuntimeError(f"Expected {states}, found {self.session}")

    def open(self, mode):
        begun = time.monotonic()
        expect(self.start(mode).status_code, 202)
        expect(self.until("ready", "ended")["state"], "ready")
        return round(time.monotonic() - begun, 1)

    def path(self, path):
        return f"/api/v1/businesses/{self.session['business']}{path}"

    def get(self, path):
        return self.http.get(self.path(path))

    def sell(self, ref, key=None, units=1):
        line = {"sku": "00001", "pack": "each", "factor": 1, "packs": units}
        return self.http.post(
            self.path("/sales"),
            headers={"Idempotency-Key": key or token_hex(16)},
            json={
                "sale_ref": ref,
                "warehouse": "A",
                "currency": "PKR",
                "lines": [line | {"unit_price": "65"}],
            },
        )

    def sellable(self):
        return int(self.get("/overview").json()["sellable"])


def expect(actual, wanted):
    if actual != wanted:
        raise AssertionError(f"Expected {wanted!r}, found {actual!r}")


def percentile(values, share):
    return round(sorted(values)[int(len(values) * share) - 1] * 1000)


def measure(image, cpus, memory):
    report = {"cpus": cpus, "memory": memory}
    with Container(image, cpus, memory, starts_per_client=50) as box:
        report["startup_s"] = round(box.ready(), 1)
        time.sleep(1)
        report["idle_mib"] = box.memory()
        visitors = [Visitor(box) for _ in range(4)]
        report["guided_alone_s"] = visitors[0].open("guided")
        time.sleep(1)
        report["one_workspace_mib"] = box.memory()
        report["one_workspace_disk_mb"] = box.disk()
        with ThreadPoolExecutor(4) as pool:
            report["three_more_together_s"] = list(
                pool.map(lambda v: v.open("interactive"), visitors[1:])
            )
            time.sleep(1)
            report["four_workspaces_mib"] = box.memory()
            refused = Visitor(box).start("guided")
            expect(refused.status_code, 503)
            expect(refused.json()["error"]["code"], "CAPACITY_REACHED")

            def trade(number):
                visitor, times = visitors[1 + number % 3], []
                for i in range(15):
                    begun = time.monotonic()
                    expect(visitor.sell(f"T-{number}-{i}").status_code, 201)
                    expect(visitor.get("/overview").status_code, 200)
                    times.append((time.monotonic() - begun) / 2)
                return times

            # Two tabs for each of three visitors, all writing and reading.
            with ThreadPoolExecutor(6) as tabs:
                times = [t for each in tabs.map(trade, range(6)) for t in each]
        report["request_p50_ms"] = percentile(times, 0.5)
        report["request_p95_ms"] = percentile(times, 0.95)
        for visitor in visitors[1:]:
            expect(visitor.sellable(), 9124 - 30)
        expect(visitors[0].sellable(), 0)
        report["four_after_load_mib"] = box.memory()
        report["four_after_load_disk_mb"] = box.disk()
        report["peak_including_cache_mib"] = (
            int(box.shell("cat /sys/fs/cgroup/memory.peak")) // 2**20
        )
        expect("oom_kill 0" in box.shell("cat /sys/fs/cgroup/memory.events"), True)
        begun = time.monotonic()
        docker("stop", "-t", "30", box.name)
        report["stop_with_four_s"] = round(time.monotonic() - begun, 1)
        state = json.loads(docker("inspect", box.name))[0]["State"]
        # Uvicorn finishes its shutdown, then reports the signal that asked for it.
        expect((state["ExitCode"], state["OOMKilled"]), (143, False))
        expect('"event": "service_stopped", "remaining": 0' in box.logs(), True)
    print(json.dumps(report, indent=1))


def lifecycle(image, cpus, memory):
    def passed(text):
        print("Passed:", text, flush=True)

    limits = {"idle_seconds": 6, "session_seconds": 14, "capacity": 2}
    with (
        Container(image, cpus, memory, starts_per_client=50, **limits) as box,
        Container(image, cpus, memory, starts_per_client=50) as long,
    ):
        box.ready()
        long.ready()
        ports = docker("port", long.name)
        expect(ports.count("8080/tcp") >= 1 and len(ports.splitlines()) == 1, True)
        expect(long.shell("id -u"), "10001")
        passed("non-root process with only the web port published")

        with ThreadPoolExecutor(4) as pool:
            idle, busy = Visitor(box), Visitor(box)
            one, two = Visitor(long), Visitor(long)
            waits = [pool.submit(v.open, "interactive") for v in (idle, one, two)]

            def stay_active():
                # From its own start, because the others may take longer than the idle limit.
                busy.open("interactive")
                begun = time.monotonic()
                while time.monotonic() - begun < 25:
                    if busy.get("/overview").status_code == 401:
                        break
                    time.sleep(0.5)

            waits.append(pool.submit(stay_active))
            for wait in waits:
                wait.result()
        expect(busy.status()["reason"], "expired")
        expect(idle.status()["reason"], "idle")
        expect(idle.get("/overview").status_code, 401)
        passed("idle expiry, and one-hour limit despite activity (shortened)")

        # Resend after the reply was thrown away, as a returning browser would.
        key = token_hex(16)
        one.sell("LOST-1", key)
        retried = one.sell("LOST-1", key)
        expect((retried.status_code, one.sellable()), (200, 9123))
        expect(two.sellable(), 9124)
        expect(two.http.get(one.path("/overview")).status_code, 404)
        expect(one.sell("TOO-MANY", units=316).status_code, 409)
        passed("retry without duplicate, separate balances, foreign business refused")

        three = Visitor(long)
        three.start("interactive")
        while not long.shell("pgrep -f hosted.provision", check=False):
            time.sleep(0.05)
        while not long.shell("ls -d /var/lib/distrisuite/workspaces/*/*/data", False):
            time.sleep(0.05)
        time.sleep(0.8)
        long.shell("pkill -KILL -f '[h]osted.provision'")
        expect(three.until("ended")["reason"], "failed")
        time.sleep(1)
        kept = long.shell("ls /var/lib/distrisuite/workspaces/*").split()
        expect(sorted(kept), sorted([one.session["run"], two.session["run"]]))
        servers = long.shell("pgrep -fc '[1]8/bin/postgres -D'")
        expect(servers, "2")
        passed("killed setup leaves no server, files or occupied slot")

        docker("restart", "-t", "30", long.name)
        long.started = time.monotonic()
        # Docker may assign the published port again but keeps the number.
        long.ready()
        expect(one.status()["reason"], "lost")
        expect(one.get("/overview").status_code, 401)
        expect(long.shell("ls /var/lib/distrisuite/workspaces/*"), "")
        one.open("guided")
        passed("restart ends sessions clearly, keeps no files and admits visitors")

        docker("kill", long.name)
        docker("start", long.name)
        long.started = time.monotonic()
        long.ready()
        expect(long.shell("ls /var/lib/distrisuite/workspaces | wc -l"), "1")
        expect(long.shell("ls /var/lib/distrisuite/workspaces/*"), "")
        one.open("guided")
        passed("hard kill leaves storage that the next start discards")


def browser(image, cpus, memory, chrome):
    profile = TemporaryDirectory(prefix="distri-browser-", ignore_cleanup_errors=True)
    with (
        Container(image, cpus, memory, starts_per_client=50, capacity=2) as box,
        profile as folder,
    ):
        box.ready()
        script = Path(__file__).with_name("hosted_browser.mjs")
        subprocess.run(
            ["node", str(script), str(Path(chrome).resolve(True)), folder, box.origin],
            timeout=150,
            check=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image")
    parser.add_argument("check", choices=("measure", "lifecycle", "browser"))
    parser.add_argument("--cpus", default="1")
    parser.add_argument("--memory", default="2g")
    parser.add_argument("--chrome")
    args = parser.parse_args()
    if args.check == "browser":
        browser(args.image, args.cpus, args.memory, args.chrome)
        return
    {"measure": measure, "lifecycle": lifecycle}[args.check](
        args.image, args.cpus, args.memory
    )


if __name__ == "__main__":
    main()
