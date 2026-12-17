"""Keep loguru tracebacks free of frame variables, which can hold keys and tokens.

Loguru's default stderr handler formats an exception with ``diagnose=True``: every
traceback line is annotated with the values of the variables on it. The server's
stderr is ``backend.log``, a file people paste into bug reports, so a key held by a
failing frame would land there. The traceback itself is kept; only the values go.
"""

from __future__ import annotations

import sys

from loguru import logger

from infra import service_log_rotation
from infra.log_format import LOGURU_FORMAT

_DEFAULT_HANDLER_ID = 0


def _stderr_sink(message: str) -> None:
    """Write to stderr like the plain stream sink, and drive the service log rotation check.

    Loguru calls handler sinks under the handler's own lock (loguru 0.7.3 ``_handler.emit``),
    so the rotation the check may run cannot interleave with another loguru write in this
    process. Between checks the rotation call costs one ``time.monotonic`` read, and nothing
    at all unless the process adopted the service log at startup (infra.service_log_rotation).
    """
    sys.stderr.write(message)
    sys.stderr.flush()
    service_log_rotation.check()


def drop_traceback_locals() -> None:
    """Format loguru's stderr handler without traceback locals. Idempotent."""
    try:
        logger.remove(_DEFAULT_HANDLER_ID)
    except ValueError:
        return  # already replaced, or removed by an entrypoint that set its own sinks
    # colorize keeps the plain stderr sink's tty-only coloring: a callable sink has no stream
    # for loguru to test, so the decision is made here. service.log is never a tty.
    logger.add(_stderr_sink, diagnose=False, format=LOGURU_FORMAT, colorize=sys.stderr.isatty())
