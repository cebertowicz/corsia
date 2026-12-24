"""Keep loguru tracebacks free of frame variables, which can hold keys and tokens.

Loguru's default stderr handler formats an exception with ``diagnose=True``: every
traceback line is annotated with the values of the variables on it. The server's
stderr is ``backend.log``, a file people paste into bug reports, so a key held by a
failing frame would land there. The traceback itself is kept; only the values go.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import TextIO

from loguru import logger

from infra import service_log_rotation
from infra.log_format import LOGURU_FORMAT
from infra.service_log_writer import write_line

_DEFAULT_HANDLER_ID = 0


def _stderr_sink(stream: TextIO) -> Callable[[str], None]:
    """A sink that sends lines to ``stream`` and drives the rotation check.

    The stream is bound when the handler is added, as ``logger.add(sys.stderr)`` binds it: a
    later swap of ``sys.stderr`` (pytest's capsys, a CLI capturing its own output) does not
    pull log lines into the swapped stream. A rotation re-points fd 2 itself, so the bound
    stream follows it.

    In a running server the line is queued, and the writer thread writes it and runs the check
    (infra.service_log_writer). Otherwise both happen here. Loguru calls handler sinks under the
    handler's own lock (loguru 0.7.3 ``_handler.emit``), so either way the rotation the check may
    run cannot interleave with another loguru write in this process. Between checks the rotation
    call costs one ``time.monotonic`` read, and nothing at all unless the process adopted the
    service log at startup (infra.service_log_rotation).
    """

    def sink(message: str) -> None:
        # A plain str: loguru's message also carries its record, which must not wait in a queue.
        if write_line(stream, str(message)):
            service_log_rotation.check()

    return sink


def drop_traceback_locals() -> None:
    """Format loguru's stderr handler without traceback locals. Idempotent."""
    try:
        logger.remove(_DEFAULT_HANDLER_ID)
    except ValueError:
        return  # already replaced, or removed by an entrypoint that set its own sinks
    # A callable sink is never colored unless told, so color a terminal here. Loguru's stream
    # sink also colors sys.__stderr__ under CI (CI plus GITHUB_ACTIONS, loguru 0.7.3
    # _colorama.should_colorize); this sink does not. service.log is neither a tty nor CI.
    logger.add(
        _stderr_sink(sys.stderr), diagnose=False, format=LOGURU_FORMAT, colorize=sys.stderr.isatty()
    )
