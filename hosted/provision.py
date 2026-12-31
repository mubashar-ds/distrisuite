"""Privileged, short-lived setup for one workspace. It never serves a visitor.

The gateway runs this as a separate process. It creates the cluster, applies the
migrations, imports the catalogue, seals administrative access and exits.
"""

import json
import logging
import os
import sys
from pathlib import Path

from demo.setup import prepare
from hosted.cluster import WorkspaceCluster
from hosted.logs import configure

log = logging.getLogger("distri.provision")


def provision(root: Path, *, populated: bool) -> dict:
    if any(root.iterdir()):
        raise RuntimeError("Expected an empty workspace directory")
    for name in list(os.environ):
        if name.upper().startswith(("PG", "DISTRI_")):
            del os.environ[name]
    cluster = WorkspaceCluster(root)
    cluster.initialize()
    business = prepare(cluster, populated=populated)
    cluster.seal()
    return {
        "port": cluster.port,
        "business": str(business.business_id),
        "name": business.name,
        "time_zone": business.time_zone,
    }


def main() -> int:
    configure()
    try:
        result = provision(Path(sys.argv[1]), populated=sys.argv[2] == "interactive")
    except Exception as error:  # noqa: BLE001 - driver details stay out of the logs
        log.error("setup_failed", extra={"error": type(error).__name__})
        return 1
    print(json.dumps(result), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
