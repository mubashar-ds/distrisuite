"""One JSON object per line. Callers pass opaque identifiers only."""

import json
import logging
import sys
from datetime import UTC, datetime

_STANDARD = set(vars(logging.makeLogRecord({})))


class JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname.lower(),
            "event": record.getMessage(),
        }
        for name, value in vars(record).items():
            if name not in _STANDARD and name not in ("message", "color_message"):
                entry[name] = value
        if record.exc_info:
            # Exception text can contain submitted values. The type is enough.
            entry["error"] = record.exc_info[0].__name__
        return json.dumps(entry, default=str)


def configure():
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    for noisy in (
        "httpx",
        "httpcore",
        "alembic",
        "uvicorn.access",
        "distri.operations",
    ):
        logging.getLogger(noisy).setLevel(logging.WARNING)
