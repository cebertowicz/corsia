"""Keep the installed service's ``service.log`` bounded: current file plus one previous, each capped.

The packaged launcher appends the server's stdout and stderr to ``service.log`` in
``infra.config.LOGS_DIR`` (``desktop/scripts/corsia-service``). This module keeps the current
``service.log`` and one previous ``service.log.1``, each about ``MAX_SERVICE_LOG_BYTES``:

- ``startup``, called from ``main`` before the server begins serving, rotates once if the log is
  already at or over the cap and cuts that previous file to its last ``MAX_SERVICE_LOG_BYTES``.
  This is the only whole-file copy, and it runs synchronously at boot, before any request.
- While running, the thread that writes the log lines (``infra.service_log_writer``) calls
  ``check`` after each one, and at most every ``CHECK_INTERVAL_SECONDS`` it looks at the file: it
  rotates when the log reaches the cap, or follows another process's rotation by re-pointing this
  process's descriptors at the new file. A rotation while
  running is a rename, an open and two ``dup2`` calls, never a copy: the previous file keeps the
  bytes written past the cap since the last check, so it can sit slightly over the cap.

The module acts only when fd 1 or fd 2 is a regular file that is the same file (st_dev, st_ino)
as the service log; a tty, pipe, test run or dev terminal is a no-op. Only the process that ran
``startup`` may rotate, so a child Python that inherited fd 2 never renames the file out from
under the server. No setting, timer, daemon or watcher, and no thread of its own: between checks
a log write costs one ``time.monotonic`` read, and rotation reuses the descriptors the launcher gave
us. Any ``OSError`` is reported once and rotation stops for this process; nothing here raises
into a caller. The rotation notice and the failure note go straight to stderr: before the writer
starts and after it stops, the check runs inside loguru's stderr sink (``infra.log_locals``), and
loguru raises if a sink calls the logger again.
"""

from __future__ import annotations

import os
import stat as stat_module
import sys
import time
from datetime import datetime
from pathlib import Path

# Basis: ~31 MB/day measured on a busy install (20 MB in 15.5 h, Dec 15), so the current file
# plus one previous file, each capped here, keeps 2 to 4 days of raw history. Structured
# WARNING/INFO records are kept ~14 days in the OTel log store (infra.otel_logs); service.log
# only has to cover what that store lacks (access lines, print output, stall stack dumps, crash
# output) for recent incidents.
MAX_SERVICE_LOG_BYTES = 64 * 1024 * 1024

# The sink-driven check costs one monotonic read per log write between checks. 10 s bounds the
# overshoot past the cap, which the previous file keeps: at the measured ~31 MB/day growth that
# is a few KB, plus any stack dump written since the last loguru line.
CHECK_INTERVAL_SECONDS = 10.0

# The boot-time trim of an oversized service.log.1 copies its tail in chunks of this size. Basis:
# it bounds that one copy's memory and limits no work (every chunk size writes the same file);
# 1 MiB makes the 64 MB tail 64 reads.
_TRIM_CHUNK_BYTES = 1024 * 1024

_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_state: _Rotation | None = None


class _Rotation:
    """The one service log this process may rotate, adopted at startup."""

    def __init__(self, path: Path, cap: int, fds: tuple[int, ...]) -> None:
        self.path = path
        self.cap = cap
        # fd 1 and/or fd 2, whichever pointed at the service log file at startup.
        self.fds = fds
        # This process is the only one allowed to rotate: a child that inherited fd 2 never
        # renames the file out from under the server.
        self.owner_pid = os.getpid()
        self.started_at = datetime.now().strftime(_DATE_FORMAT)
        self.last_check = time.monotonic()
        self.disabled = False

    def check(self) -> None:
        """Rotate at the cap, or follow a rotation by another process. Called after a log write."""
        if self.disabled:
            return
        now = time.monotonic()
        if now - self.last_check < CHECK_INTERVAL_SECONDS:
            return
        self.last_check = now
        try:
            stderr_st = os.fstat(2)
            path_st = os.stat(self.path)
        except OSError as exc:
            self._fail(exc)
            return
        stderr_id = (stderr_st.st_dev, stderr_st.st_ino)
        if stderr_id == (path_st.st_dev, path_st.st_ino):
            if path_st.st_size >= self.cap and os.getpid() == self.owner_pid:
                self._rotate(trim=False)
        else:
            # fd 2 pointed at the service log at startup and nothing in this process moved it,
            # so a different inode at the path means another process rotated: follow it.
            self._follow()

    def _rotate(self, *, trim: bool) -> None:
        """Rename the log to ``.1`` and re-point fd 1/2 at a fresh file.

        ``trim`` cuts an oversized previous file to the cap. Only ``startup`` passes it: a copy
        of up to the cap must never hold up log lines while the server runs.
        """
        try:
            sys.stdout.flush()
            sys.stderr.flush()
            old_size = self.path.stat().st_size
            previous = self.path.with_name(self.path.name + ".1")
            os.replace(self.path, previous)
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
            try:
                for target in self.fds:
                    os.dup2(fd, target)
            finally:
                os.close(fd)
            if trim:
                self._trim_oversized_previous(previous)
        except OSError as exc:
            self._fail(exc)
            return
        self._log_header(old_size, previous)

    def _follow(self) -> None:
        """Re-point the descriptors that pointed at the old file at the new one. Never renames."""
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
            try:
                for target in self.fds:
                    os.dup2(fd, target)
            finally:
                os.close(fd)
        except OSError as exc:
            self._fail(exc)

    def _trim_oversized_previous(self, previous: Path) -> None:
        """Rewrite an oversized ``service.log.1`` to its last ``cap`` bytes at a line boundary.

        Boot only (see ``_rotate``): it brings a log that grew while nothing bounded it inside
        the cap, once.
        """
        size = previous.stat().st_size
        if size <= self.cap:
            return
        start = size - self.cap
        tmp = previous.with_name(previous.name + ".trim")
        with previous.open("rb") as source, tmp.open("wb") as dest:
            source.seek(start)
            remaining = size - start
            first = True
            while remaining > 0:
                chunk = source.read(min(_TRIM_CHUNK_BYTES, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                if first and start > 0:
                    boundary = chunk.find(b"\n")
                    if boundary >= 0:
                        chunk = chunk[boundary + 1 :]  # drop the leading partial line
                    # A tail with no newline at all is one line over the cap; keep it whole.
                dest.write(chunk)
                first = False
        os.replace(tmp, previous)

    def _log_header(self, old_size: int, previous: Path) -> None:
        """Repeat in the new file what a start block gives an investigator.

        Written straight to stderr in the service log's line format (infra.log_format): the
        check can run inside loguru's stderr sink, and loguru forbids calling the logger from a
        sink.
        """
        # getattr: the hook exists only on free-threaded builds, and mypy types sys without it.
        gil_probe = getattr(sys, "_is_gil_enabled", None)
        gil = "unknown" if gil_probe is None else ("enabled" if gil_probe() else "disabled")
        message = (
            f"service log rotated at {old_size} bytes; previous lines are in {previous.name}; "
            f"service started {self.started_at}; pid {os.getpid()}; "
            f"generation {os.environ.get('CORSIA_SERVICE_GENERATION') or 'unset'}; "
            f"port {os.environ.get('BACKEND_PORT') or 'unset'}; "
            f"python {sys.version.split()[0]}; GIL {gil}"
        )
        self._write_line("INFO", message)

    def _fail(self, exc: OSError) -> None:
        self.disabled = True
        self._write_line("WARNING", f"service log rotation stopped: {type(exc).__name__}: {exc}")

    def _write_line(self, level: str, message: str) -> None:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        sys.stderr.write(
            f"{stamp} | {level} | pid {os.getpid()} | service_log_rotation:_write_line - {message}\n"
        )
        sys.stderr.flush()


def startup(path: Path, cap: int = MAX_SERVICE_LOG_BYTES) -> _Rotation | None:
    """Adopt the service log at boot and rotate once if it is already at or over the cap.

    No-op, returning ``None``, unless fd 1 or fd 2 is a regular file that is the same file as
    ``path``: a tty, pipe, test run or dev terminal changes nothing.
    """
    global _state
    _state = None
    try:
        path_st = path.stat()
    except OSError:
        return None
    if not stat_module.S_ISREG(path_st.st_mode):
        return None
    path_id = (path_st.st_dev, path_st.st_ino)
    fds = []
    for fd in (1, 2):
        try:
            fd_st = os.fstat(fd)
        except OSError:
            continue
        if stat_module.S_ISREG(fd_st.st_mode) and (fd_st.st_dev, fd_st.st_ino) == path_id:
            fds.append(fd)
    if not fds:
        return None
    state = _Rotation(path, cap, tuple(fds))
    _state = state
    if path_st.st_size >= cap:
        state._rotate(trim=True)
    return state


def check() -> None:
    """The periodic check that follows a log write; one monotonic read when idle."""
    state = _state
    if state is not None:
        state.check()