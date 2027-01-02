"""Keep checkpoint I/O outside the main database's writer-admission ticket."""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from infra import db_hold_spans, db_row_count, startup_progress

log = logging.getLogger(__name__)
_WAL_FRAMES = 1000  # SQLite's existing default autocheckpoint budget

# Temporary diagnosis, log only: a slow checkpoint names its time, its thread and the WAL it
# moved, so production logs can show whether checkpoint I/O lines up with the 0-CPU commit holds
# and database-wide read waits of the lockup work. WARNING because log capture keeps stdlib
# records only from WARNING up. Its bar is the slow write-hold bar
# (infra.database.WRITE_TRANSACTION_SLOW_SECONDS); delete this with that warning, or once the
# lockup cause is named.
CHECKPOINT_SLOW_SECONDS = 1.0


class CheckpointReading(NamedTuple):
    ran: int = 0
    seconds: float = 0.0
    completed: int = 0  # not busy, and every frame in the WAL is now in the database file
    refused: int = 0  # turned away by a running checkpoint: counted here and nowhere else
    longest: float = 0.0  # this and the two below: since the last take
    frames_max: int = 0
    wal_bytes_max: int = 0


class CheckpointTotals:
    """Totals of the checkpoints this process ran, for the per-minute write lock line.

    Temporary: they go with ``infra.gc_totals`` and the other slow-hold diagnostics.
    Two threads can checkpoint at once, so a lock guards the arithmetic and nothing else.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reading = CheckpointReading()

    def add(self, seconds: float, wal_bytes: int, result: tuple) -> None:
        busy, frames, moved = result
        with self._lock:
            old = self._reading
            # Refused: another checkpointer holds the lock, so the row is busy and has no frame counts (-1).
            if busy and frames < 0:
                self._reading = old._replace(refused=old.refused + 1)
                return
            self._reading = CheckpointReading(
                old.ran + 1, old.seconds + seconds, old.completed + (busy == 0 and moved == frames), old.refused,
                max(old.longest, seconds), max(old.frames_max, frames), max(old.wal_bytes_max, wal_bytes),
            )

    def read(self) -> CheckpointReading:
        with self._lock:
            return self._reading

    def take(self) -> CheckpointReading:
        """Read, and start the next window's maxima in the same step, so they match its counts."""
        with self._lock:
            reading = self._reading
            self._reading = CheckpointReading(reading.ran, reading.seconds, reading.completed, reading.refused)
            return reading


totals = CheckpointTotals()


def format_minute(started: CheckpointReading, now: CheckpointReading) -> str:
    """`` ckpt=<ran>/<seconds>/<longest> ...`` between two readings."""
    return (f" ckpt={now.ran - started.ran}/{now.seconds - started.seconds:.3f}s/{now.longest:.3f}s"
            f" ckpt_full={now.completed - started.completed} ckpt_busy={now.refused - started.refused}"
            f" ckpt_frames_max={now.frames_max}"
            f" wal_max_bytes={now.wal_bytes_max}")


@dataclass(frozen=True)
class WalCheckpoint:
    wal_path: Path | None  # None for an in-memory database, which has no WAL
    threshold_bytes: int

    @classmethod
    def configure(cls, connection: sqlite3.Connection) -> WalCheckpoint:
        """Defer the pooled connection's checkpoint until after admission releases.

        Sizing the connection is the platform working for itself: the page size and
        the main file's name come back as rows, and they belong to no read. The
        counter is closed for the measuring so a job that happened to open this
        connection reports the rows its own SQL handed back.
        """
        with db_row_count.uncounted():
            page_size = int(connection.execute("PRAGMA page_size").fetchone()[0])
            # The WAL sits beside the file SQLite actually opened, never a path
            # string the caller passed, so a relative or aliased path cannot point
            # the size gate at a missing file and silently stop checkpointing.
            opened = next((filename for _, name, filename in connection.execute("PRAGMA database_list")
                           if name == "main"), "")
        threshold = 32 + _WAL_FRAMES * (page_size + 24)
        connection.execute("PRAGMA wal_autocheckpoint=0")
        # PASSIVE retains the WAL allocation. On its next reset SQLite trims it
        # to this budget, so an old high-water file cannot defeat the size gate
        # and make every subsequent small commit checkpoint again.
        connection.execute(f"PRAGMA journal_size_limit={threshold}")
        return cls(Path(opened + "-wal") if opened else None, threshold)

    def run(self, connection: sqlite3.Connection) -> None:
        """Checkpoint once on growth; pinned readers keep their original snapshot."""
        if self.wal_path is None:
            return
        try:
            wal_bytes = self.wal_path.stat().st_size
            if wal_bytes > self.threshold_bytes:
                started, started_cpu, started_usage = time.monotonic(), time.thread_time(), db_hold_spans.usage()
                # PASSIVE neither waits for readers/writers nor takes the WAL
                # writer lock. Another checkpointer returns busy immediately.
                with startup_progress.database_io(connection):
                    result = connection.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
                elapsed = time.monotonic() - started
                if result is not None:
                    totals.add(elapsed, wal_bytes, result)
                _log_if_slow(elapsed, time.thread_time() - started_cpu, started_usage, wal_bytes, result)
        except FileNotFoundError:
            pass  # no WAL, including an in-memory database or a completed close
        except (OSError, sqlite3.Error):
            # The write is already committed. Maintenance cannot make that
            # durable write report failure or suppress its committed effects.
            log.warning("SQLite post-commit checkpoint failed", exc_info=True)


def _log_if_slow(elapsed: float, thread_cpu: float, started_usage: db_hold_spans.Usage,
                 wal_bytes: int, result: tuple | None) -> None:
    if elapsed < CHECKPOINT_SLOW_SECONDS:
        return
    busy, wal_frames, moved = result if result is not None else (None, None, None)
    log.warning(
        "SQLite post-commit checkpoint slow: took=%.3fs thread=%s thread_cpu=%.3fs wal_bytes=%d "
        "busy=%s wal_frames=%s checkpointed=%s%s",
        elapsed, threading.current_thread().name, thread_cpu, wal_bytes, busy, wal_frames, moved,
        db_hold_spans.format_usage(started_usage),
    )


def checkpoint_after_write(connection: sqlite3.Connection) -> None:
    """Only main pooled connections opt in; foreign/readonly handles stay unchanged."""
    checkpoint = getattr(connection, "wal_checkpoint", None)
    if checkpoint is not None and not connection.in_transaction:
        checkpoint.run(connection)
