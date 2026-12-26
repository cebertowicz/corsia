"""Startup repair for event rules disconnected before #3125 was fixed.

Before #3125 was fixed, the wake for a script that changed or failed told its owner to register the
script again, and not that the new registration has a new id. The event rules that started the old
one kept naming it, so they start nothing, and a skipped rule run wakes nobody.

At every start, until this module is removed, each agent that still has such rules is told once,
ever, in one wake that lists them all. The rules themselves are not changed: only their writer knows
which are still wanted, and an approved script's rules are part of what the person approved. Once
every such agent has been told, a start costs one read and no write.

Not found: a rule whose script was registered again from another path, or whose old registration's
row is gone. Nothing stored ties either to the new registration.

Remove this module once every supported install has started a release that contains it.
"""

from __future__ import annotations

import sqlite3
import uuid
from itertools import groupby

from loguru import logger

from events.delivery import enqueue_event_wake
from infra.database import get_db, write_transaction
from infra.delegation_scope import scope_label
from infra.queries import get_thread, thread_is_available

EVENT = "script.rules_disconnected"
_NEXT = (
    "For each rule you still want, create it again with event_rules, giving its new_script_id as "
    "script_id (its list shows each rule's fields). Then disable the old rule, and any you no longer want."
)

#: Each enabled rule whose script registration can't run while a later one of the same file, by the same
#: owner, can (``rule_actions.check_script`` takes the same two states), unless it was made again for that
#: one. A join, not NOT IN: that walks its whole list again for each rule not made again.
_DISCONNECTED = """
    WITH runnable AS MATERIALIZED (
        SELECT id, thread_id, script_path, created_at,
               ROW_NUMBER() OVER (PARTITION BY thread_id, script_path ORDER BY created_at DESC, id) AS age
          FROM automation_schedules
         WHERE kind='script' AND (state='active' OR (state='paused'
               AND json_extract(payload_json, '$.authentication.state')='pending'))
    ), left_behind AS MATERIALIZED (
        SELECT r.id, r.scope, r.created_by, r.connector, r.event_type, r."match" AS tests,
               r.script_id AS old_script_id, old.script_path, new.id AS new_script_id
          FROM event_rules r
          JOIN automation_schedules old ON old.id=r.script_id AND old.thread_id=r.created_by
          JOIN runnable new ON new.thread_id=old.thread_id AND new.script_path=old.script_path
               AND new.age=1 AND new.created_at>old.created_at
         WHERE r.action='run_script' AND r.enabled=1 AND r.origin NOT LIKE 'rule_set:%'
           AND old.state<>'active'
    ), made_again AS MATERIALIZED (
        SELECT created_by, script_id, connector, event_type, "match" AS tests
          FROM event_rules WHERE action='run_script' AND enabled=1
    )
    SELECT l.* FROM left_behind l
      LEFT JOIN made_again m ON m.script_id=l.new_script_id AND m.created_by=l.created_by
           AND m.connector=l.connector AND m.event_type=l.event_type AND m.tests=l.tests
     WHERE m.script_id IS NULL
     ORDER BY l.created_by, l.id
"""


def _message_id(owner: str) -> str:
    """One per agent, so it is told once however many starts follow."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"corsia-rules-disconnected:{owner}"))


def _tell(db: sqlite3.Connection, owner: str, rows: list[sqlite3.Row]) -> bool:
    """Wake the owner about its disconnected rules; False when there is nobody or nothing to tell."""
    thread = get_thread(owner, db=db)
    if not thread_is_available(thread):
        return False
    # A rule whose writer has left its project is held for that reason, not this one.
    rows = [row for row in rows if row["scope"] == scope_label(thread["project_id"])]
    message_id = _message_id(owner)
    if not rows or db.execute("SELECT 1 FROM messages WHERE id=?", (message_id,)).fetchone():
        return False
    rules = [{"rule_id": row["id"], "event": f"{row['connector']}.{row['event_type']}",
              "script": row["script_path"], "old_script_id": row["old_script_id"],
              "new_script_id": row["new_script_id"]} for row in rows]
    enqueue_event_wake(
        owner, EVENT,
        "Event rules of yours start nothing: each still names an old registration of its script, "
        "and you have registered that script again since, under a new id.",
        {"rules": rules, "next": _NEXT},
        message_id=message_id, chip="Event rules start nothing", db=db,
    )
    return True


def tell_owners_of_disconnected_rules(*, db: sqlite3.Connection | None = None) -> int:
    """Tell each agent not yet told; return how many were.

    One agent whose message can't be saved is logged and tried again at the next start; the rest are still told.
    """
    connection = db or get_db()
    try:
        rows = connection.execute(_DISCONNECTED).fetchall()
    finally:
        if db is None:
            connection.close()
    told = 0
    for owner, owned in groupby(rows, key=lambda row: str(row["created_by"])):
        try:
            with write_transaction(db, scope="tell_owner_of_disconnected_rules") as connection:
                told += _tell(connection, owner, list(owned))
        except Exception:
            logger.exception("disconnected event rules: could not tell agent {}; tried again at the next start", owner)
    if told:
        logger.info("disconnected event rules: told {} agent(s)", told)
    return told
