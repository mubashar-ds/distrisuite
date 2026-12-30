"""Run the hosted demonstration: python -m hosted"""

import subprocess

import uvicorn

from hosted.gateway import create_gateway
from hosted.logs import configure
from hosted.settings import Settings


def main():
    configure()
    settings = Settings()
    version = subprocess.run(
        [str(settings.pg_bin / "postgres"), "--version"],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    ).stdout
    if "PostgreSQL) 18." not in version:
        raise SystemExit("PostgreSQL 18 tools are required.")
    uvicorn.run(
        create_gateway(settings),
        host=settings.bind,
        port=settings.port,
        proxy_headers=False,
        server_header=False,
        access_log=False,
        log_config=None,
        timeout_graceful_shutdown=3,
    )


if __name__ == "__main__":
    main()
