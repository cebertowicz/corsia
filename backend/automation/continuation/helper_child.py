"""Helper-process side of continuation reads; runs inside an agent pool worker.

It only reads. Its connection is query-only, so a read path that tried to write
fails here instead of writing from the wrong process; the server then runs the
step itself. Every write, after-commit effect and delivery stays in the server.
"""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path
import sqlite3
import traceback


class _WriteAttempt(Exception):
    """A read path tried to write; the server must run the step itself."""


def _connection(ref: dict):
    """Open the server's database file read-only, refusing any other file."""
    # Set before the imports below, which may resolve configuration.
    os.environ["CORSIA_WORKSPACE"] = ref["workspace"]
    os.environ["CORSIA_STATE_DIR"] = ref["state_root"]
    import infra.config
    import infra.database

    path = Path(ref["path"])
    if not path.is_file():
        raise LookupError("database file missing")
    # The server names its file; the inode proves this process opens the same one.
    stat = os.stat(path)
    if (stat.st_dev, stat.st_ino) != (ref["dev"], ref["ino"]):
        raise LookupError("database file differs from the server's")
    infra.config.DB_PATH = infra.database.DB_PATH = path
    db = infra.database.get_db()
    db.execute("PRAGMA query_only=ON")
    return db


def _sources(kinds: list[str]) -> dict:
    from automation.continuation.runner import default_sources

    return {source.kind: source for source in default_sources() if source.kind in kinds}


def _failure(exc: Exception) -> str:
    # A query-only refusal is not the source's failure: a read path that now writes
    # must run in the server, where the write belongs, so the whole call is refused.
    if isinstance(exc, sqlite3.OperationalError) and "readonly" in str(exc):
        raise _WriteAttempt(str(exc)) from exc
    # Not truncated: a result too large for one frame fails the call, and the
    # server then runs the step and logs the exception itself.
    return traceback.format_exc()


def handle(payload: dict) -> dict:
    """Run one prepare read or the due reads, returning JSON-ready results.

    A failing source returns its traceback and the others still run, as in the
    server. Only a refusal of the whole call returns ``ok: False``.
    """
    try:
        # Opens the connection and first imports configuration, after setting the roots.
        db = _connection(payload["db"])
    except (LookupError, OSError, KeyError, TypeError) as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    now = payload["now"]
    try:
        if payload["step"] == "prepare":
            kind = payload["kind"]
            try:
                return {"ok": True, "value": _sources([kind])[kind].prepare_read(now, db=db)}
            except Exception as exc:
                return {"ok": True, "error": _failure(exc)}
        if payload["step"] == "due":
            sources = _sources(payload["kinds"])
            results = []
            for kind in payload["kinds"]:
                try:
                    requests = sources[kind].due(now, db=db)
                    results.append({"kind": kind, "requests": [dataclasses.asdict(r) for r in requests]})
                except Exception as exc:
                    results.append({"kind": kind, "error": _failure(exc)})
            return {"ok": True, "results": results}
        return {"ok": False, "error": "unknown step"}
    except _WriteAttempt as exc:
        return {"ok": False, "error": f"read path tried to write: {exc}"}
    finally:
        import infra.database

        # Close after every call, so an idle helper never pins a WAL snapshot.
        infra.database.close_thread_db()
