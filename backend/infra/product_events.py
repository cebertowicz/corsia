"""DuckDB-backed product analytics emit wrapper.

Analytics is non-load-bearing: emits never raise, and failures warn once per
kind before downgrading to debug. ``CORSIA_ANALYTICS_DISABLE=1`` disables it.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from infra import analytics_db

log = logging.getLogger(__name__)

_warn_once: dict[str, bool] = {
    "init": False,
    "capture": False,
    "identify": False,
    "flush": False,
}


_warn_lock = threading.Lock()
_DEFAULT_PROJECT = "corsia"

# Writes emitted events, in the order they were emitted. One thread, because the store's one
# connection lock admits one write at a time.
_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="product-events")


def _log_failure(kind: str, message: str, exc: BaseException) -> None:
    """Log an analytics failure at WARNING first, DEBUG thereafter."""
    with _warn_lock:
        first = not _warn_once.get(kind, False)
        _warn_once[kind] = True
    if first:
        log.warning("%s: %s (further occurrences logged at debug)", message, exc)
    else:
        log.debug("%s: %s", message, exc)


def analytics_disabled() -> bool:
    """Return True if the analytics store is force-disabled via env."""
    return os.getenv("CORSIA_ANALYTICS_DISABLE", "0") == "1"


def emit_product_event(
    category: str,
    action: str,
    *,
    thread_id: str | None = None,
    user_id: str | None = None,
    properties: dict[str, Any] | None = None,
) -> None:
    """Emit an event without making the caller wait, on an event loop or a worker thread.

    The write waits for the store's one connection lock, so it goes to the writer
    thread, and ``flush`` waits for it at shutdown. The event keeps the time of this
    call, not of its write.
    """
    if analytics_disabled():
        return
    try:
        _writer.submit(
            _record, datetime.now(timezone.utc), category, action,
            thread_id=thread_id, user_id=user_id, properties=dict(properties or {}),
        )
    except RuntimeError as exc:  # the interpreter is exiting, or the thread could not start
        _log_failure("capture", "analytics emit could not be queued", exc)


def record_product_event(
    category: str,
    action: str,
    *,
    thread_id: str | None = None,
    user_id: str | None = None,
    properties: dict[str, Any] | None = None,
) -> bool:
    """Write an event before returning and report whether it was durably persisted.

    For a caller that needs the answer. It waits for the store wherever it runs.
    """
    return _record(
        datetime.now(timezone.utc), category, action,
        thread_id=thread_id, user_id=user_id, properties=properties,
    )


def _record(
    occurred_at: datetime,
    category: str,
    action: str,
    *,
    thread_id: str | None,
    user_id: str | None,
    properties: dict[str, Any] | None,
) -> bool:
    """Write one event under the connection lock; report whether it was persisted."""
    if analytics_disabled():
        return False

    project = os.getenv("CORSIA_ANALYTICS_PROJECT", _DEFAULT_PROJECT)
    payload: dict[str, Any] = {
        "project": project,
        "thread_id": thread_id,
        **(properties or {}),
    }
    if user_id is not None:
        payload["user_id"] = user_id

    project_id = payload.get("project_id") or project

    capture_error: Exception | None = None
    encoded_payload = ""
    try:
        encoded_payload = json.dumps(payload)
    except Exception as exc:  # noqa: BLE001
        capture_error = exc

    try:
        with analytics_db.connection() as conn:
            if capture_error is None:
                try:
                    conn.execute(
                        "INSERT INTO product_events VALUES (?, ?, ?, ?, ?, ?)",
                        (occurred_at, category, action, encoded_payload, thread_id, project_id),
                    )
                except Exception as exc:  # noqa: BLE001
                    capture_error = exc
    except ImportError as exc:
        _log_failure("init", "duckdb not installed; analytics disabled", exc)
        return False
    except OSError as exc:
        _log_failure("init", "analytics db open failed", exc)
        return False
    except Exception as exc:  # noqa: BLE001  # duckdb.IOException and any other open failure
        _log_failure("init", "analytics db open failed", exc)
        return False

    if capture_error is not None:
        _log_failure("capture", "analytics emit failed", capture_error)
        return False
    return True


def identify_user(
    user_id: str,
    traits: dict[str, Any] | None = None,
) -> None:
    """Associate a user_id with optional traits."""
    if analytics_disabled():
        return

    properties = {"user_id": user_id, **(traits or {})}
    emit_product_event("user", "identified", user_id=user_id, properties=properties)


def flush() -> None:
    """Wait until every event emitted before this call is written.

    Shutdown calls it: a signal can end the process before the writer thread is joined.
    """
    try:
        _writer.submit(lambda: None).result()  # one thread, so this runs after every earlier event
    except RuntimeError as exc:
        _log_failure("flush", "analytics flush could not be queued", exc)


def _reset_for_tests() -> None:
    """Reset module state for tests, once every event already emitted is written."""
    flush()
    with _warn_lock:
        for k in _warn_once:
            _warn_once[k] = False
    analytics_db._reset_for_tests()
