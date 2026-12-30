"""Run in the foreground. Every launch gets new identities and storage."""

import argparse
import socket
import sys
from getpass import getpass

import uvicorn

from demo.server import HOST, ORIGIN, PORT, create_demo
from demo.setup import isolated_business


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--viewer", action="store_true", help="Karachi stock observer only"
    )
    parser.add_argument(
        "--populated", action="store_true", help="Start with synthetic trade history"
    )
    args = parser.parse_args()
    if not sys.stdin.isatty():
        raise SystemExit("Run from an interactive terminal.")
    code = getpass(
        "Choose a temporary demo code (8–64 characters, do not reuse a password): "
    )
    if not 8 <= len(code.strip()) <= 64:
        raise SystemExit("Expected 8–64 characters.")
    with socket.socket() as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind((HOST, PORT))
        except OSError:
            raise SystemExit(
                "Cannot reserve the demo port. Do not enter your code in the browser."
            ) from None
        serve(listener, args, code)


def serve(listener, args, code):
    print("Preparing a fresh synthetic business…")
    with isolated_business(populated=args.populated) as business:
        app = create_demo(business, code, args.viewer, populated=args.populated)
        print(
            f"Open {ORIGIN}/ and enter your code. Ctrl+C stops and removes this demo."
        )
        config = uvicorn.Config(
            app,
            host=HOST,
            port=PORT,
            proxy_headers=False,
            access_log=False,
            log_level="warning",
        )
        uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:  # noqa: BLE001 - keep diagnostic details out of the operator console
        raise SystemExit(
            "Demo failed. Check trusted PostgreSQL 18 tools, locked dependencies and temporary storage."
        ) from None
