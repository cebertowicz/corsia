"""User decisions on reviewed standing-script applications.

This module owns standing-script approvals: a lasting grant for one script's
folder at one hash (``automation.script_tree``), kept on its schedule until a file
in that folder changes or the schedule is cancelled.
Host-access leases (``api.host_access``) are a different concept: a time-boxed
grant of host resources, owned there. The two share only the person's approval
surface, so a script application is served in the lease list as ``kind: 'script'``,
and any code that reads that list must branch on that field.

The approval also names the event rules that may start the script (``script_rule_binding``):
the panel lists them, loads their ``rules_hash`` and sends it back, and ``decide`` stores the rules it
matched only when that hash still holds.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from automation.script_items import shown
from automation.script_rule_binding import bindings_for, panel_rules, rules_hash
from automation.script_schedules import take_settle_name
from infra.database import get_db, write_transaction

#: The request, or the rules that start the script, changed after the panel loaded (409; the drawer says the
#: request has new details).
NOT_CURRENT = "Script request is no longer current"


def _public(row, rules: list[tuple[tuple[str, str], dict | None]]) -> dict:
    payload = json.loads(row["payload_json"])
    auth = payload["authentication"]
    return {
        "id": row["id"], "kind": "script", "state": "awaiting_user", "thread_id": row["thread_id"],
        "root_thread_id": row["thread_id"], "application_hash": auth["application_hash"],
        "script_name": Path(row["script_path"]).name, "script_path": row["script_path"], "script_chat": row["script_chat"],
        "trigger": auth["trigger"], "purpose": auth["purpose"],
        "user_request": auth["user_request"], "reviewer_reason": auth["review"]["reason"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "rules_hash": rules_hash([binding for binding, _ in rules]), "saved_items": shown(auth),
        "rules": [rule for _, rule in rules],
    }


def pending(user_id: str, thread_id: str | None) -> list[dict]:
    db = get_db()
    try:
        rows = db.execute(
            "SELECT s.*, CASE WHEN trim(t.title)='' THEN NULL ELSE t.title END AS script_chat "
            "FROM automation_schedules s JOIN threads t ON t.id=s.thread_id "
            "WHERE t.user_id=? AND s.kind='script' AND s.state='paused' "
            "AND json_extract(s.payload_json, '$.authentication.state')='pending' "
            "ORDER BY s.created_at,s.id",
            (user_id,),
        ).fetchall()
        if thread_id is not None:
            from core.thread_identity import root_visible_thread_ids
            visible = root_visible_thread_ids([row["thread_id"] for row in rows], db=db)
            rows = [row for row in rows if row["thread_id"] == thread_id or visible.get(row["thread_id"]) == thread_id]
        rules = panel_rules([row["id"] for row in rows], db)
        result = [_public(row, rules[row["id"]]) for row in rows]
        if thread_id is not None:
            for item in result:
                item["root_thread_id"] = thread_id
        return result
    finally:
        db.close()


def decide(
    schedule_id: str, user_id: str, application_hash: str, approve: bool, loaded_rules_hash: str,
) -> tuple[str, str]:
    """Apply a decision once, bound to the owner and reviewed application hash.

    An approval also needs ``loaded_rules_hash``, the ``rules_hash`` the panel loaded, to match the
    script's rules now; it then stores those rules beside the approval.
    """
    with write_transaction(None, scope="script_access_decide") as db:
        row = db.execute(
            "SELECT s.* FROM automation_schedules s JOIN threads t ON t.id=s.thread_id "
            "WHERE s.id=? AND t.user_id=? AND s.kind='script'", (schedule_id, user_id),
        ).fetchone()
        if row is None:
            raise LookupError("Script request not found")
        payload = json.loads(row["payload_json"] or "{}")
        auth = payload.get("authentication") or {}
        if row["state"] != "paused" or auth.get("state") != "pending" or auth.get("application_hash") != application_hash:
            raise ValueError(NOT_CURRENT)
        if approve:
            bindings = bindings_for([schedule_id], db)[schedule_id]
            if loaded_rules_hash != rules_hash(bindings):
                raise ValueError(NOT_CURRENT)
            auth["rules"] = [{"id": rule_id, "fingerprint": fingerprint} for rule_id, fingerprint in bindings]
        auth["state"] = "approved" if approve else "denied"
        now = datetime.now(timezone.utc).isoformat()
        db.execute(
            "UPDATE automation_schedules SET state=?, payload_json=?, updated_at=? WHERE id=?",
            ("active" if approve else "cancelled", json.dumps(payload, sort_keys=True), now, schedule_id),
        )
        if approve and payload.get("settle_name"):
            take_settle_name(db, schedule_id=schedule_id, scope_id=row["scope_id"], settle_name=payload["settle_name"])
        return row["thread_id"], auth["state"]
