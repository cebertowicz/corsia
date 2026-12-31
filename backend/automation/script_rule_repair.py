"""Reconcile stored script rules at startup, before disconnected-rule advice and turn recovery."""
from __future__ import annotations

import json
import sqlite3
import uuid
from collections import defaultdict
from contextlib import closing

from loguru import logger

from automation.disconnected_rule_notice import EVENT
from automation.public import rule_scope
from automation.script_readings import wake_owner
from events import rule_runs, rules
from infra.database import get_db, write_transaction
from infra.time import utc_now_iso

_PAIRS = """
    SELECT r.id, r.created_by, r.scope, s.scope_id
      FROM event_rules r JOIN automation_schedules s ON s.id=r.script_id
     WHERE r.action='run_script' AND r.enabled=1 AND s.kind='script'
"""
_SUMMARY = "CORSIA turned off the listed rules because their scripts were registered in another scope."


def repair_writer(db: sqlite3.Connection, writer: str, ids: list[str]) -> None:
    """Recheck under the write lock. The disabled rows and their single notice commit together."""
    rows = db.execute(
        _PAIRS + " AND r.created_by=? AND r.id IN (SELECT value FROM json_each(?)) ORDER BY r.id",
        (writer, json.dumps(ids)),
    )
    # A writer may change project even after storage. Only original scopes and rule IDs travel.
    affected = [{"rule_id": row["id"], "scope": row["scope"]} for row in rows
                if rule_scope(row["scope_id"]) != row["scope"]]
    if not affected:
        return
    rules.turn_off_many(db, ((item["rule_id"], item["scope"]) for item in affected), utc_now_iso())
    identity = json.dumps([writer, [item["rule_id"] for item in affected]])
    key = str(uuid.uuid5(uuid.NAMESPACE_URL, "corsia-script-rule-scope:" + identity))
    wake_owner(db, writer, EVENT, _SUMMARY, {"rules": affected, "next": rule_runs.SCOPE_RECOVERY},
               message_id=key, chip="Event rules start nothing", park_key=key, require_storage=True)


def repair_script_rules() -> None:
    """One scan on a clean start. Retry failed writers on the next start."""
    candidates: dict[str, list[str]] = defaultdict(list)
    with closing(get_db()) as db:
        for row in db.execute(_PAIRS):
            if rule_scope(row["scope_id"]) != row["scope"]:
                candidates[row["created_by"]].append(row["id"])
    for writer, ids in candidates.items():
        try:
            with write_transaction(None, scope="repair_script_rules") as db:
                repair_writer(db, writer, ids)
        except Exception as exc:
            logger.error("Script rule repair for writer {} failed ({}), retrying at next startup",
                         writer, type(exc).__name__)
