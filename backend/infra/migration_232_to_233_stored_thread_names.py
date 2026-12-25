"""Schema 232 -> 233: the last stored names that called a CORSIA thread a session.

The ``corsia_agent_thread_id`` setting holds ``{"thread_id": ...}`` where it held
``{"session_id": ...}``, and a saved input's delivery option ``touch_session_on_insert``
becomes ``touch_thread_on_insert`` with the same value. Delivered inputs are converted too:
a resend is matched against the saved options whatever the row's state, and one saved under
the old name would be refused. A row that has options but no ``input_order`` keeps the old
name, because it is not an input and no resend can match it.

A setting this build cannot read stays byte for byte, so its reader still reports it as
corrupt instead of this step hiding that. A second run changes nothing.

Not additive: it rewrites existing rows, so the runner takes the whole foreign-key check
(``FULL_CHECK_STEPS`` in the additive-step proof). One statement converts the inputs, found
through ``idx_messages_input_order``: no row is loaded into Python, the search index is not
touched, and SQLite's progress callbacks keep startup progress moving. It logs its counts.
"""

from __future__ import annotations

import json
import logging
import time

log = logging.getLogger(__name__)

_SETTING = "corsia_agent_thread_id"

_RENAME_OPTION = """UPDATE messages SET delivery_options = json_remove(
        json_set(delivery_options, '$.touch_thread_on_insert',
                 json(delivery_options -> '$.touch_session_on_insert')),
        '$.touch_session_on_insert')
    WHERE input_order IS NOT NULL
      AND json_type(delivery_options, '$.touch_session_on_insert') IS NOT NULL"""


def _renamed_setting(stored: str) -> str | None:
    """The setting under its new key, or None when it must stay as it is."""
    try:
        value = json.loads(stored)
    except (TypeError, ValueError):
        return None
    if not isinstance(value, dict) or "session_id" not in value or "thread_id" in value:
        return None
    held = value["session_id"]
    if held is not None and (not isinstance(held, str) or not held.strip()):
        return None
    return json.dumps({"thread_id" if key == "session_id" else key: item for key, item in value.items()})


def migrate_232_to_233(conn) -> None:
    started = time.monotonic()
    settings = inputs = 0
    if "value" in {row[1] for row in conn.execute("PRAGMA table_info(settings)")}:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (_SETTING,)).fetchone()
        renamed = _renamed_setting(row[0]) if row is not None else None
        if renamed is not None:
            settings = conn.execute(
                "UPDATE settings SET value=? WHERE key=?", (renamed, _SETTING),
            ).rowcount
    # The older steps' tests reach this one on partial schemas.
    if {"input_order", "delivery_options"} <= {
            row[1] for row in conn.execute("PRAGMA table_info(messages)")}:
        inputs = conn.execute(_RENAME_OPTION).rowcount
    log.info("stored thread names migration: settings=%d inputs=%d elapsed_ms=%.1f",
             settings, inputs, (time.monotonic() - started) * 1000)
