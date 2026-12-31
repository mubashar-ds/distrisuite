"""Serve one workspace on loopback with the application login only.

Runs the existing business routes unchanged. The database password file is removed
once the pool holds it, and the process exits when the gateway closes its input.
"""

import json
import os
import socket
from pathlib import Path
from threading import Thread

import uvicorn
from fastapi import FastAPI
from sqlalchemy import text

from demo.server import add_operations
from distri.api.runtime import lifespan
from hosted.logs import configure

HOST = "127.0.0.1"


def main():
    configure()
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    add_operations(app)
    with app.state.database.sessions().begin() as session:
        # Opening the transaction also verifies the application database contract.
        session.execute(text("SELECT 1"))
    Path(os.environ["DISTRI_DB_PASSWORD_FILE"]).unlink()
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            proxy_headers=False,
            access_log=False,
            log_config=None,
            server_header=False,
            timeout_graceful_shutdown=5,
        )
    )

    def follow_gateway():
        while os.read(0, 1):
            pass
        server.should_exit = True

    with socket.socket() as listener:
        listener.bind((HOST, 0))
        listener.listen(64)
        Thread(target=follow_gateway, daemon=True).start()
        print(json.dumps({"port": listener.getsockname()[1]}), flush=True)
        server.run(sockets=[listener])


if __name__ == "__main__":
    main()
