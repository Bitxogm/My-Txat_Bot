"""Logging to stdout with the request id in every line."""

import logging
import sys

from app.core.request_id import get_request_id

LOG_FORMAT = "%(asctime)s %(levelname)s [%(request_id)s] %(name)s: %(message)s"


class RequestIdFilter(logging.Filter):
    """Adds the current request id to each log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Attach the request id; never filters anything out."""
        record.request_id = get_request_id()
        return True


def configure_logging(level: str) -> None:
    """Set up the root logger at `level` with the request id format."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.addFilter(RequestIdFilter())

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)

    # The request middleware logs each request with its request_id; uvicorn's access log would
    # duplicate it without one.
    logging.getLogger("uvicorn.access").disabled = True
    # httpx logs every upstream request at INFO; keep only its warnings.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # aiosqlite logs every SQL call with its parameters at DEBUG: password hashes and user content
    # would end up in the logs with LOG_LEVEL=DEBUG (ADR-026).
    logging.getLogger("aiosqlite").setLevel(logging.WARNING)
