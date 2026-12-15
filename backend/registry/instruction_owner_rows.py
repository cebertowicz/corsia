"""The file-list rows the instruction-owner default made before it stopped showing them.

Builds carrying the first version of ``instruction_owners.ensure_owner`` registered each ownerless
instruction or standards file to its default owner through ``register_write_strict``, which put a
visible row for that file in the owner's file list. That code ran at every start and on the
creation routes that call it. This module finds those rows, and only while nothing but that same
no-origin registration has touched them since; a turn's write, a pin or an owner change leaves a
row alone. A registration with no origin by the row's own thread looks the same in the record
whoever caused it, so a row first made, or registered again, that way by a person's save, file
registration or first comment in that agent's chat after the default owner shipped is taken out
too. A one-time startup pass takes the rows out of the lists through the shared retirement writer,
so each is audited and comes back on pin or the owner's next write.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from registry.shared_principals import UI_PRINCIPAL

_MARKER = "artifact_pane:instruction_owner_rows_retired"
_TRIGGER = "instruction_owner_rows_backfill"

#: The squash-merge time of the change that added the default owner (cebertowicz/corsia#3801);
#: no build before it could register these rows. Basis: that commit's merge time on dev.
FIRST_POSSIBLE = "2026-12-09T04:10:37+00:00"

# A row qualifies when the registration that created it was the default owner's: a 'registered'
# event carrying no turn origin (its metadata is NULL only when no origin was passed), made by the
# row's own thread for a file that had no owner, at the row's creation instant. Later events that
# touch the row's thread may only be that same registration repeated (a released file was
# re-registered at each start); anything else (a turn write, a pin, an owner change, a retirement)
# leaves the row alone. A project's bootloader sync registers the same way under the project's id;
# its rows are meant to show, so a project row on a file carrying the sync's description is left.
_ROWS = """
    SELECT r.artifact_id, r.parent_thread_id, i.path, r.created_at
      FROM artifact_registrations AS r
      JOIN artifact_identities AS i ON i.id = r.artifact_id
     WHERE r.created_at >= ?
       AND r.parent_thread_id <> ?
       AND r.origin_plan_node_id IS NULL AND r.retired_at IS NULL
       AND r.surfacing = 'visible' AND r.relationship_state <> 'owner-pinned'
       AND i.path IS NOT NULL
       AND NOT (r.parent_thread_id LIKE 'project:%'
                AND substr(COALESCE(i.description, ''), 1, length(?)) = ?)
       AND EXISTS (
           SELECT 1 FROM artifact_registration_events AS e
            WHERE e.artifact_id = r.artifact_id AND e.event_type = 'registered'
              AND e.metadata IS NULL AND e.old_owner_thread_id IS NULL
              AND e.actor_thread_id = r.parent_thread_id
              AND e.affected_thread_id = r.parent_thread_id
              AND e.created_at = r.created_at
       )
       AND NOT EXISTS (
           SELECT 1 FROM artifact_registration_events AS x
            WHERE x.artifact_id = r.artifact_id AND x.created_at > r.created_at
              AND (r.parent_thread_id IN (x.actor_thread_id, x.affected_thread_id)
                   OR (r.parent_thread_id IN (x.old_owner_thread_id, x.new_owner_thread_id)
                       AND x.old_owner_thread_id IS NOT x.new_owner_thread_id))
              AND NOT (
                  x.event_type = 'registered' AND x.metadata IS NULL
                  AND x.actor_thread_id = r.parent_thread_id
                  AND x.affected_thread_id = r.parent_thread_id
              )
       )
     ORDER BY r.parent_thread_id, i.path"""


@dataclass(frozen=True, slots=True)
class DefaultOwnerRow:
    artifact_id: str
    thread_id: str
    path: str
    created_at: str


def default_owner_rows(workspace: str | Path, *, db, since: str | None = None) -> list[DefaultOwnerRow]:
    """The visible rows the first default-owner code added and nothing has touched since. Read only."""
    from registry.bootload import DESCRIPTION_PREFIX
    from registry.instruction_owners import agent_owners, classify

    found: list[DefaultOwnerRow] = []
    params = (since or FIRST_POSSIBLE, UI_PRINCIPAL, DESCRIPTION_PREFIX, DESCRIPTION_PREFIX)
    for row in db.execute(_ROWS, params).fetchall():
        file = classify(str(row["path"]), workspace=workspace, db=db)
        if file is None or str(row["parent_thread_id"]) not in agent_owners(file, db=db):
            continue
        found.append(DefaultOwnerRow(
            str(row["artifact_id"]), str(row["parent_thread_id"]), str(row["path"]), str(row["created_at"]),
        ))
    return found


def retire_default_owner_rows(workspace: str | Path, *, db) -> dict[str, int]:
    """Take the rows :func:`default_owner_rows` finds out of their lists; return the count per thread."""
    from infra.database import write_transaction
    from registry import node_retirement

    rows = default_owner_rows(workspace, db=db)  # reads skills from disk: outside the write
    retired: Counter[str] = Counter()
    with write_transaction(db, scope=_TRIGGER) as connection:
        for row in rows:
            retired[row.thread_id] += node_retirement.retire_ownership_row(
                connection, artifact_id=row.artifact_id, thread_id=row.thread_id, trigger=_TRIGGER,
            )
    return {thread: count for thread, count in retired.items() if count}


def run_startup_backfill(workspace: str | Path, logger) -> None:
    """Run the retirement once per instance and log what it took out in one line."""
    from registry import startup_backfill

    def retire(db) -> dict[str, int]:
        retired = retire_default_owner_rows(workspace, db=db)
        logger.info("instruction owner rows retired: {} (lists: {})", sum(retired.values()), len(retired))
        return retired

    startup_backfill.run_once(_MARKER, "instruction owner rows", retire)
