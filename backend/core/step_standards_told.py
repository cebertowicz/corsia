"""Who else was sent a step's standards files, for a reader who was not the one sent them.

The receipts say which agent was sent which revision. An agent reading a step is told where that was
someone else: on this step, or an older revision on another step of the same run. The words are in
``core.step_standards_reply``. Whether this reader may be told is Plans' rule, asked through the facade;
one that may not gets the plain reply.

It is looked up before any lock and stores nothing. A failure costs only these fields: it is logged and
the reader gets the plain reply, so it never costs a doer the text or a receipt.
"""
from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

from loguru import logger

from core.step_standards_reply import Agent, Others, SentEarlier

if TYPE_CHECKING:
    from core.step_standards import Recorded, StandardsFile

#: By node (``idx_step_standards_receipts_node``), oldest first, so the last one read is the most recent.
_EARLIER_SQL = """SELECT node_id, thread_id, path, sha256 FROM step_standards_receipts
    WHERE node_id IN (SELECT value FROM json_each(?)) AND kind = 'delivered' AND sha256 IS NOT NULL
    AND thread_id <> ? ORDER BY created_at, id"""


def told_of_others(
    db: sqlite3.Connection, *, reader: str, node_id: str, files: list[StandardsFile], recorded: Recorded,
) -> Others | None:
    """What ``reader`` has to be told of the files sent to others, or None for the plain reply."""
    try:
        return _look_up(db, reader, node_id, [f for f in files if f.attached and f.error is None], recorded)
    except Exception:  # noqa: BLE001 - these fields never cost the reader the reply it had without them
        logger.exception("who else was sent the standards could not be read for step {}", node_id)
        return None


def _look_up(
    db: sqlite3.Connection, reader: str, node_id: str, files: list[StandardsFile], recorded: Recorded,
) -> Others | None:
    from plans import public

    sent_to = {f.path: recorded.delivered_to[f.path] for f in files if f.path in recorded.delivered_to}
    if len(sent_to) == len(files) and set(sent_to.values()) <= {reader}:
        return None  # every file was sent to the reader: the common later read, which costs no lookup
    if public.node_row(db, node_id)["kind"] != "task":
        return None  # a run, which no text is ever sent on: its steps say who was sent what
    sent_to = {path: thread for path, thread in sent_to.items() if thread != reader}
    unsent: frozenset[str] = frozenset()
    if public.node_owner_thread(node_id, db=db) != reader:
        unsent = frozenset(
            f.path for f in files
            if f.path not in recorded.delivered and (f.path, reader) not in recorded.named_to
        )
    steps = public.other_run_steps(db, node_id)
    current = {f.path: f.sha256 for f in files}
    earlier = {
        row["path"]: row for row in db.execute(_EARLIER_SQL, (json.dumps(list(steps)), reader))
        if row["path"] in current and row["sha256"] != current[row["path"]]
    } if steps else {}
    if not (sent_to or unsent or earlier) or not public.may_tell_about_step(db, node_id, holder=reader):
        return None
    agents = _agents(db, reader, {*sent_to.values(), *(row["thread_id"] for row in earlier.values())})
    return Others(
        sent_to={path: agents[thread] for path, thread in sent_to.items()},
        unsent=unsent,
        earlier={
            path: SentEarlier(
                step=public.withhold_for_plan(
                    steps[row["node_id"]], recipient=reader, plan_id=None, node_id=row["node_id"], db=db),
                sha256=row["sha256"], agent=agents[row["thread_id"]],
            ) for path, row in earlier.items()
        },
    )


def _agents(db: sqlite3.Connection, reader: str, threads: set[str]) -> dict[str, Agent]:
    """Each thread as ``reader`` may see it named: a name from across its project fence is withheld."""
    if not threads:
        return {}
    from doceditor.agent_name import agent_display_name
    from plans import public

    titles = {row["id"]: row["title"] for row in db.execute(
        "SELECT id, title FROM threads WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(threads)),))}
    return {
        thread: Agent(thread, public.withhold_for_thread(
            agent_display_name(titles.get(thread), thread), recipient=reader, owner=thread, db=db))
        for thread in threads
    }
