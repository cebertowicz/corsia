"""Startup repair for questions withdrawn by a send-back before #3966 was fixed.

Before #3966 was fixed, sending a task back withdrew the question raised on it, though the work went
on in the task's revision. Since #3504 the agent that asked is told when its question is withdrawn; a
question withdrawn before that went without a word, to the person or to the agent.

At every start, until this module is removed, the agent is sent that same notice for each such
question whose work is still open, in its task's revision or in that of an item above the task
(``plans.revision_walk``). It has the identity the notice sent at the withdrawal has, so an
agent already told, then or by an earlier start, is not told again. An archived agent takes no
notice; it gets it at the first start after it is brought back. With none left to tell, a start reads
the stored questions once and writes nothing.

The question itself stays withdrawn. Its agent may have settled it another way since, so whether the
person should be asked again is the agent's to say, and it can raise the question from the revision.
A question on the same work asked after that withdrawal stands for one lost question while it is open
or once it is answered. One asked beside the lost question, before the withdrawal, does not. When
fewer were asked again than were lost, nothing stored says which, so the agent is told of each.

Remove this module once every supported install has started a release that contains it.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict

from loguru import logger

from infra.database import get_db, write_transaction
from infra.thread_inputs import thread_admission_state
from plans import decision_lifecycle, decision_projection, node_states, plan_wake, revision_walk

#: Every question, by the index of the tasks they were asked on, whose condition keeps only readable
#: rows. ``lost_at`` is when a send-back's close withdrew one the person could see, else null.
_QUESTIONS = """
    SELECT i.id AS artifact_id, i.created_at, source.id AS source_id, source.title AS source_title,
           source.plan_id, p.owner_id,
           json_extract(i.metadata, '$.plan_decision.state') AS state,
           json_extract(i.metadata, '$.plan_decision.revision') AS revision,
           CASE WHEN source.state='closed' AND p.owner_kind='thread' AND p.state IN ('active','paused')
                 AND EXISTS (SELECT 1 FROM plan_node_events e WHERE e.node_id=source.id AND e.event='review_rejected')
                 AND EXISTS (SELECT 1 FROM plan_node_events e
                              WHERE e.node_id=json_extract(i.metadata, '$.plan_decision.node_id')
                                AND e.event='decision_raised')
                THEN (SELECT MAX(e.created_at) FROM plan_node_events e
                       WHERE e.node_id=json_extract(i.metadata, '$.plan_decision.node_id')
                         AND e.event='decision_invalidated'
                         AND json_extract(e.payload_json, '$.reason')=?) END AS lost_at
      FROM artifact_identities i INDEXED BY idx_artifact_identities_decision_source
      JOIN plan_nodes source ON source.id=json_extract(i.metadata, '$.plan_decision.source_node_id')
      JOIN plans p ON p.id=source.plan_id
     WHERE i.integration='local' AND i.type='plan-decision' AND json_valid(i.metadata)
"""


def _wake_revision(row: sqlite3.Row) -> int:
    """The revision the question had when it was withdrawn, which its notice is named by."""
    return int(row["revision"]) - 1


def _without_notice(db: sqlite3.Connection, rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """The questions whose notice was never sent."""
    ids = [plan_wake.wake_id(plan_wake.DECISION_WITHDRAWN, row["artifact_id"], _wake_revision(row)) for row in rows]
    sent = {row["id"] for row in db.execute(
        "SELECT id FROM messages WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(ids),),
    )}
    return [row for row, notice in zip(rows, ids, strict=True) if notice not in sent]


def _each_asked_again(lost_at: list[str], asked_at: list[str]) -> bool:
    """Whether every lost question can have a question of its own that was asked after it was withdrawn."""
    latest = sorted(asked_at)[-len(lost_at):]
    return len(latest) == len(lost_at) and all(
        asked > lost for lost, asked in zip(sorted(lost_at), latest, strict=True))


def _untold(db: sqlite3.Connection) -> list[sqlite3.Row]:
    """The questions a send-back withdrew whose work is still open and whose agent was not told."""
    rows = db.execute(_QUESTIONS, (decision_lifecycle.SOURCE_CLOSED,)).fetchall()
    untold = _without_notice(db, [row for row in rows if row["state"] == "invalidated" and row["lost_at"]])
    if not untold:
        return []
    plans = {row["plan_id"] for row in untold}
    beside = [row for row in rows if row["plan_id"] in plans]
    ends = revision_walk.chain_ends(db, sorted({str(row["source_id"]) for row in beside}))
    open_ends = {str(row["id"]) for row in db.execute(
        f"SELECT n.id FROM plan_nodes n WHERE n.id IN (SELECT value FROM json_each(?)) "
        f"AND {node_states.open_sql('n')} AND {node_states.outside_retired_branch_sql('n')}",
        (json.dumps(sorted({ends[row["source_id"]] for row in untold})),),
    )}
    # A question whose agent was told is counted too: a later one may be that question asked again.
    lost_at: dict[str, list[str]] = defaultdict(list)
    asked_at: dict[str, list[str]] = defaultdict(list)
    for row in beside:
        if row["state"] != "invalidated":
            asked_at[ends[row["source_id"]]].append(row["created_at"])
        elif row["lost_at"]:
            lost_at[ends[row["source_id"]]].append(row["lost_at"])
    to_tell = open_ends - {end for end, times in lost_at.items() if _each_asked_again(times, asked_at[end])}
    return [
        row for row in untold
        if ends[row["source_id"]] in to_tell
        and thread_admission_state(db, str(row["owner_id"]), allow_unavailable=True) is not None
    ]


def tell_agents_of_withdrawn_questions(*, db: sqlite3.Connection | None = None) -> int:
    """Send each missing notice; return how many questions were found without one."""
    connection = db or get_db()
    try:
        untold = _untold(connection)
    finally:
        if db is None:
            connection.close()
    if not untold:
        return 0
    with write_transaction(db, scope="tell_agents_of_withdrawn_questions") as connection:
        for row in untold:
            stored = connection.execute(
                "SELECT id AS artifact_id, metadata FROM artifact_identities WHERE id=?", (row["artifact_id"],),
            ).fetchone()
            body = decision_projection._body(stored)
            if body is not None:
                decision_lifecycle._tell_owner(
                    connection, stored, {**body, "revision": _wake_revision(row)},
                    str(row["owner_id"]), source_title=str(row["source_title"]),
                )
    logger.info("withdrawn questions: {} found without a notice to their agent", len(untold))
    return len(untold)
