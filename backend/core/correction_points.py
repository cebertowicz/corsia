"""The corrections agents were asked to sort, and what they recorded for each point of one.

Listed here: a correction with a correction note in the journal, not withdrawn, on an agent thread in the
Measurement scope, whose source still exists. It waits until any point of it is sorted. A withdrawn
triage still counts as sorted, so a correction whose record was erased never goes back to waiting, but it is
never listed and never counted.

``core.correction_points_private`` alone decides what is Local only. The other rows carry text agents
wrote: serve them to a signed-in person, and never log them.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import PurePath
from typing import Any

from core.correction_ending_files import Ended, ended_in, ending_files
from core.correction_learning import OUTCOME_EVENT, TRIAGE_EVENT
from core.correction_notes import NOTE_KIND
from core.correction_point_facts import FIRST_POINT, point_key
from core.correction_points_private import LocalOnly
from core.corrections_recording import (
    CHAT_COMMENT_SUBJECT_PREFIX,
    COMMENT_SUBJECT_PREFIX,
    CORRECTION_EVENT,
    DECISION_SUBJECT_PREFIX,
    LABEL_CORRECTION,
    MESSAGE_SUBJECT_PREFIX,
    chat_comment_source_parts_sql,
    decision_answer_arrived_at_sql,
    decision_answer_subject_key_sql,
)
from core.measurement_scope import MeasurementScope, scope_cte
from infra.context_change_schema import NOTE_DETAILS_KIND, NOTE_DETAILS_SUBJECT
from infra.time import utc_storage_iso_to_api
from registry.retirement_state import file_gone_sql

LISTS = ("waiting", "sorted", "set_aside")

# The ids that open each kind of source, beside the chat it belongs to. Every row carries them.
_SOURCE_IDS = {
    "message": ("message_id", "seq"),
    "chat_comment": ("message_id", "seq", "comment_id"),
    "doc_comment": ("artifact_id", "comment_id"),
    "decision_answer": ("artifact_id", "external_id"),
}
# What names a source, which a Local only row leaves out. A document's external id is its path.
_SOURCE_NAMES = {"doc_comment": ("external_id", "path", "title"), "decision_answer": ("title",)}


def _source_id(prefix: str) -> str:
    return f"substr(r.subject_key,length('{prefix}')+1)"


_chat_message, _chat_cid = chat_comment_source_parts_sql(_source_id(CHAT_COMMENT_SUBJECT_PREFIX))
# A decision's source id is its id, a colon and the answered revision. The id finds the decision after it
# was answered again, when its current revision no longer names this answer.
_decision_id = f"substr({_source_id(DECISION_SUBJECT_PREFIX)},1,length(rtrim({_source_id(DECISION_SUBJECT_PREFIX)},'0123456789'))-1)"

_ASKED = f"""
    , asked AS MATERIALIZED (
      SELECT {NOTE_DETAILS_SUBJECT} AS subject_key,MIN(created_at) AS noted_at FROM context_change_journal
      WHERE {NOTE_DETAILS_KIND}='{NOTE_KIND}' GROUP BY {NOTE_DETAILS_SUBJECT}
    )
"""
_LIVE_CORRECTION = f"""f.event_name='{CORRECTION_EVENT}' AND f.retracted_at IS NULL
        AND json_extract(f.attributes,'$.label')='{LABEL_CORRECTION}'
        AND f.agent_thread_id IN (SELECT id FROM scope_threads)"""
_ASKED_RECORDS = f"""
    , recorded AS MATERIALIZED (
      SELECT f.subject_key,MIN(f.agent_thread_id) AS agent_id,a.noted_at
      FROM asked a CROSS JOIN outcome_events f ON f.subject_key=a.subject_key
      WHERE {_LIVE_CORRECTION} GROUP BY f.subject_key
    )
"""
_ALL_RECORDS = f"""
    , recorded AS MATERIALIZED (
      SELECT f.subject_key,MIN(f.agent_thread_id) AS agent_id,NULL AS noted_at
      FROM outcome_events f WHERE {_LIVE_CORRECTION} GROUP BY f.subject_key
    )
"""
# Each join drops a correction whose source is gone: deleting or purging a chat removes its messages and
# their comments, a purged chat keeps its row, and a document goes when its file does.
_CORRECTIONS = f"""
    , corrections AS MATERIALIZED (
      SELECT r.subject_key,r.agent_id,r.noted_at,'message' AS kind,m.created_at AS made_at,m.id AS message_id,m.seq,
        NULL AS comment_id,NULL AS artifact_id,NULL AS external_id,NULL AS path,NULL AS title
      FROM recorded r JOIN messages m ON m.id={_source_id(MESSAGE_SUBJECT_PREFIX)}
      WHERE r.subject_key LIKE '{MESSAGE_SUBJECT_PREFIX}%'
      UNION ALL
      SELECT r.subject_key,r.agent_id,r.noted_at,'chat_comment',c.created_at,m.id,m.seq,c.cid,NULL,NULL,NULL,NULL
      FROM recorded r JOIN chat_comments c ON c.user_message_id={_chat_message} AND c.cid={_chat_cid}
        JOIN messages m ON m.id=c.user_message_id AND m.thread_id=c.thread_id
      WHERE r.subject_key LIKE '{CHAT_COMMENT_SUBJECT_PREFIX}%'
      UNION ALL
      SELECT r.subject_key,r.agent_id,r.noted_at,'doc_comment',c.created_at,NULL,NULL,c.id,d.id,d.external_id,d.path,d.title
      FROM recorded r JOIN doc_comments c ON c.id={_source_id(COMMENT_SUBJECT_PREFIX)}
        JOIN artifact_identities d ON d.id=c.artifact_id AND NOT {file_gone_sql('d')}
      WHERE r.subject_key LIKE '{COMMENT_SUBJECT_PREFIX}%'
      UNION ALL
      SELECT r.subject_key,r.agent_id,r.noted_at,'decision_answer',
        COALESCE(CASE WHEN r.subject_key={decision_answer_subject_key_sql('d')}
                      THEN {decision_answer_arrived_at_sql('d')} END,r.noted_at),
        NULL,NULL,NULL,d.id,d.external_id,NULL,d.title
      FROM recorded r JOIN artifact_identities d
        ON d.integration='local' AND d.type='plan-decision' AND d.external_id={_decision_id}
        JOIN threads t ON t.id=r.agent_id AND COALESCE(t.lifecycle_state,'active')!='purged'
      WHERE r.subject_key LIKE '{DECISION_SUBJECT_PREFIX}%'
    )
"""
_SORTINGS = f"""
    , sortings AS MATERIALIZED (
      SELECT t.subject_key,t.attributes,COALESCE(json_extract(t.attributes,'$.point'),{FIRST_POINT}) AS point,
        json_extract(t.attributes,'$.tier')='not_correction' AS aside
      FROM corrections c CROSS JOIN outcome_events t ON t.subject_key=c.subject_key
      WHERE t.event_name='{TRIAGE_EVENT}' AND t.retracted_at IS NULL
    )
"""
_WAITS = f"""NOT EXISTS (SELECT 1 FROM outcome_events t
        WHERE t.subject_key=c.subject_key AND t.event_name='{TRIAGE_EVENT}')"""

COUNTS_SQL = scope_cte() + _ASKED + _ASKED_RECORDS + _CORRECTIONS + _SORTINGS + f"""
    SELECT (SELECT MIN(noted_at) FROM corrections) AS since,
      (SELECT COUNT(*) FROM corrections c WHERE {_WAITS}) AS waiting,
      (SELECT COUNT(*) FROM sortings WHERE NOT aside) AS sorted_points,
      (SELECT COUNT(DISTINCT subject_key) FROM sortings WHERE NOT aside) AS sorted_corrections,
      (SELECT COUNT(*) FROM sortings WHERE aside) AS set_aside,
      EXISTS(SELECT 1 FROM corrections) AS any_asked
"""
ANY_RECORDED_SQL = scope_cte() + _ALL_RECORDS + _CORRECTIONS + "SELECT EXISTS(SELECT 1 FROM corrections)"

# Every row of the three lists: one for each sorted or set-aside point, one for each waiting correction.
LISTED = scope_cte() + _ASKED + _ASKED_RECORDS + _CORRECTIONS + _SORTINGS + f"""
    , listed AS (
      SELECT c.*,s.point,s.attributes,
        CASE WHEN s.subject_key IS NULL THEN 'waiting' WHEN s.aside THEN 'set_aside' ELSE 'sorted' END AS bucket
      FROM corrections c LEFT JOIN sortings s ON s.subject_key=c.subject_key
      WHERE s.subject_key IS NOT NULL OR {_WAITS}
    )
"""
FIRST_ASKED_SQL = "WITH" + _ASKED.replace(",", "", 1) + "SELECT MIN(noted_at) FROM asked"


def list_sql(where: str) -> str:
    """The listed rows that meet ``where``, newest correction first and its points in order."""
    return LISTED + f"""
    SELECT l.*,CASE WHEN l.point IS NOT NULL
        THEN (SELECT COUNT(*) FROM sortings every WHERE every.subject_key=l.subject_key) END AS points
    FROM listed l WHERE {where}
    ORDER BY replace(l.made_at,'T',' ') DESC,l.subject_key,l.point LIMIT :limit OFFSET :offset
    """


def correction_counts(db: sqlite3.Connection, user_id: str, scope: MeasurementScope) -> dict[str, Any]:
    """How many corrections wait, how many points were sorted or set aside, and since when agents are asked."""
    params = scope.params(user_id)
    row = db.execute(COUNTS_SQL, params).fetchone()
    return {
        "since": utc_storage_iso_to_api(row["since"]),
        **{name: row[name] for name in ("waiting", "sorted_points", "sorted_corrections", "set_aside")},
        "any_recorded": bool(row["any_asked"] or db.execute(ANY_RECORDED_SQL, params).fetchone()[0]),
    }


def correction_list(
    db: sqlite3.Connection, user_id: str, scope: MeasurementScope, name: str, *, limit: int, offset: int,
    private: LocalOnly | None = None,
) -> dict[str, Any]:
    """One page of one list, newest correction first and its points in order.

    ``private`` is the caller's own, when it judges more chats for the same reply, so none is judged twice.
    """
    params = {**scope.params(user_id), "bucket": name, "limit": limit + 1, "offset": offset}
    found = db.execute(list_sql("l.bucket=:bucket"), params).fetchall()
    return {
        "items": list_items(db, found[:limit], private or LocalOnly(db)),
        "next_offset": offset + limit if len(found) > limit else None,
    }


def list_items(db: sqlite3.Connection, rows: list[sqlite3.Row], private: LocalOnly) -> list[dict[str, Any]]:
    """Each row as the lists show it, with what a Local only row withholds left out."""
    private.judge(row["agent_id"] for row in rows)
    agents = agent_names(db, rows)
    endings = point_endings(db, rows)
    tasks = _Tasks(db, rows)
    shown = (row for row in rows if not private.correction(row["agent_id"], row["path"]))
    named = (ended_in(row["agent_id"], endings.get(ending_key(row), {})) for row in shown)
    files = ending_files(db, (ended for ended in named if ended is not None))
    return [_item(row, agents, endings, files, tasks, private) for row in rows]


def _item(
    row: sqlite3.Row, agents: dict[str, tuple[str, bool]], endings: dict[str | None, dict[str, Any]],
    files: dict[Ended, str], tasks: _Tasks, private: LocalOnly,
) -> dict[str, Any]:
    hidden = private.correction(row["agent_id"], row["path"])
    agent_name, standing = agents[row["agent_id"]]
    item = {
        "subject_key": row["subject_key"], "point": row["point"], "points": row["points"],
        "made_at": utc_storage_iso_to_api(row["made_at"]),
        "agent_id": row["agent_id"], "private": hidden,
        # An ordinary chat's name can be its model's summary of what was said in it; a standing agent's is its role.
        "agent_name": agent_name if standing or not hidden else None,
        "source": {
            "kind": row["kind"], "thread_id": row["agent_id"],
            **{name: row[name] for name in _SOURCE_IDS[row["kind"]]},
        },
    }
    if hidden:
        return item
    item["source"] |= {name: row[name] for name in _SOURCE_NAMES.get(row["kind"], ())}
    said = json.loads(row["attributes"]) if row["attributes"] else {}
    ending = endings.get(ending_key(row), {})
    outcome = ending.get("outcome")
    ended = ended_in(row["agent_id"], ending)
    return {
        **item,
        "went_wrong": said.get("went_wrong"),
        # A record without a point is from before agents could name tasks; an empty list is "not known".
        "about": [tasks.named(entry, private) for entry in said.get("about") or ()] if "point" in said else None,
        "instruction_file": _file(ending.get("instruction_file"), private),
        "ending_file": _file(None if ended is None else files.get(ended), private),
        "outcome": outcome,
        "outcome_reason": ending.get("reason") if outcome == "dropped" else None,
    }


def _file(path: str | None, private: LocalOnly) -> dict[str, Any] | None:
    if path is None:
        return None
    if private.file(path):
        return {"path": None, "name": None, "private": True}
    return {"path": path, "name": PurePath(path).name, "private": False}


def agent_names(db: sqlite3.Connection, rows: list[sqlite3.Row]) -> dict[str, tuple[str, bool]]:
    """Each listed chat's name, and whether it is a standing agent."""
    from infra.thread_title_constants import DEFAULT_THREAD_TITLE

    ids = json.dumps(sorted({row["agent_id"] for row in rows}))
    named = db.execute("SELECT id,title,agent_enabled FROM threads WHERE id IN (SELECT value FROM json_each(?))", (ids,))
    return {
        row["id"]: ((row["title"] or "").strip() or DEFAULT_THREAD_TITLE, bool(row["agent_enabled"])) for row in named
    }


def ending_key(row: sqlite3.Row) -> str | None:
    return None if row["point"] is None else point_key(OUTCOME_EVENT, row["subject_key"], row["point"])


def point_endings(db: sqlite3.Connection, rows: list[sqlite3.Row]) -> dict[str | None, dict[str, Any]]:
    """How each listed point ended, by its record's key; a withdrawn ending is not read."""
    keys = json.dumps([key for key in map(ending_key, rows) if key is not None])
    found = db.execute(
        "SELECT dedupe_key,attributes FROM outcome_events "
        "WHERE dedupe_key IN (SELECT value FROM json_each(?)) AND retracted_at IS NULL", (keys,),
    )
    return {row["dedupe_key"]: json.loads(row["attributes"]) for row in found}


class _Tasks:
    """The tasks and steps a page's points name, read once."""

    def __init__(self, db: sqlite3.Connection, rows: list[sqlite3.Row]) -> None:
        said = [json.loads(row["attributes"]) for row in rows if row["attributes"]]
        ids = {node for one in said for entry in one.get("about") or () for node in entry.values()}
        # CROSS JOIN starts from the named tasks; a plain join starts from every chat's plan and reads all its tasks.
        self._nodes = {row["id"]: row for row in db.execute(
            "SELECT n.id,n.title,p.owner_id FROM plan_nodes n CROSS JOIN plans p ON p.id=n.plan_id "
            "WHERE p.owner_kind='thread' AND n.id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(ids)),),
        )}

    def named(self, entry: dict[str, str], private: LocalOnly) -> dict[str, Any]:
        """One task with its title, or without it when its plan's chat is Local only. A deleted task has none."""
        task = self._nodes.get(entry["task_id"])
        hidden = task is not None and private.thread(task["owner_id"])
        shown = None if hidden else task
        step = None if hidden else self._nodes.get(entry.get("step_id"))
        return {
            "task_id": entry["task_id"], "title": shown["title"] if shown else None,
            "step_id": entry.get("step_id"), "step_title": step["title"] if step else None, "private": hidden,
        }
