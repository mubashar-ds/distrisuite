"""Opt-in browser acceptance. Launch a fresh demo and a disposable Chrome profile."""

import os
import subprocess
import time
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from threading import Thread

import uvicorn

from demo.server import HOST, ORIGIN, PORT, create_demo
from demo.setup import ROOT, isolated_business


def main():
    chrome = Path(os.environ["DISTRI_CHROME"]).resolve(strict=True)
    for populated in (False, True):
        with isolated_business(populated=populated) as business:
            for viewer in (False, True):
                exercise(chrome, business, viewer=viewer, populated=populated)


def exercise(chrome, business, *, viewer, populated):
    # Exercise both accepted input boundaries through the browser and /session.
    code = token_hex(4 if viewer else 32)
    with TemporaryDirectory(prefix="distri-browser-") as profile:
        app = create_demo(business, code, viewer, populated=populated)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=HOST,
                port=PORT,
                proxy_headers=False,
                access_log=False,
                log_level="warning",
            )
        )
        thread = Thread(target=server.run)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                if not thread.is_alive():
                    raise RuntimeError("Demo server stopped")
                time.sleep(0.1)
            else:
                raise RuntimeError("Demo startup timeout")
            subprocess.run(
                [
                    "node",
                    str(ROOT / "integration/browser.mjs"),
                    str(chrome),
                    profile,
                    ORIGIN,
                    "observer" if viewer else "manager",
                    "populated" if populated else "guided",
                ],
                input=code,
                text=True,
                timeout=150,
                check=True,
            )
        finally:
            server.should_exit = True
            thread.join()
    if Path(profile).exists():
        raise RuntimeError("Browser profile cleanup failed")


if __name__ == "__main__":
    main()
