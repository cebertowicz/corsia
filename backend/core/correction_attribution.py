"""Which plan node each correction fact belongs to: the single owner of that join.

The workflow verdict (``core.workflow_verdict_read``) calls this module, and any later Measurement
read of corrections by task must too; none re-derives the rule. For one ``measurement.correction``
fact, the corrected work is the plan node of the latest turn in the source's target thread that
started before the source arrived. A message's own turn is excluded. A turn bound to no task means
the agent was between tasks when it replied (a chat, a message or an event), and the fact is
**Unattributed**. Nothing is inferred in its place: the reply turn's task or the agent's last
released task put a third or more of such corrections on the wrong task. Turns are bound from
Sep 9, 2026, so earlier corrections are Unattributed by construction.

Times are the source's persisted arrival time, never the fact's ``ts``: most facts were backfilled
long after the source. Every source joins by its canonical ``outcome_events.subject_key``; the
recorded target thread is carried in ``agent_thread_id``. Decision answers intentionally count in
the workflow verdict because they are correction sources that feed the learning loop. A node outside
every workflow is **Not in a workflow**, which is not the same as Unattributed; ``workflow_run_of``
makes that split, walking the steps ``run_parents`` gives up to the runs ``run_roots`` names (a
worker's step of a run steps up to the step it was delegated from). Facts labelled ``unreadable``
are never counted (``core.corrections_recording``), and neither are retracted ones.

Sent-back and self-caught facts come from plan events, not the classifier: each sits on the node its
``review_rejected`` or ``correction_created`` event names, and carries no classifier version.
"""
from __future__ import annotations

import json
import sqlite3
from bisect import bisect_left
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from core.correction_learning import TRIAGE_EVENT
from core.corrections_recording import (
    ACTIVE_VERSION_SETTING,
    COMMENT_SUBJECT_PREFIX,
    CHAT_COMMENT_SUBJECT_PREFIX,
    CORRECTION_EVENT,
    DECISION_SUBJECT_PREFIX,
    LABEL_CORRECTION,
    MESSAGE_SUBJECT_PREFIX,
    SENT_BACK_SUBJECT_PREFIX,
    SELF_CAUGHT_SUBJECT_PREFIX,
    LABEL_NOT_CORRECTION,
    SOURCE_KIND_DECISION_ANSWER,
    SOURCE_KIND_DOC_COMMENT,
    SOURCE_KIND_CHAT_COMMENT,
    SOURCE_KIND_MESSAGE,
    chat_comment_source_parts_sql,
    decision_answer_arrived_at_sql,
    decision_answer_subject_key_sql,
    version_key_sql,
)
from plans.public import newest_attachment_sql, person_sent_back_sql

NOT_IN_WORKFLOW = "not_in_workflow"
UNATTRIBUTED = "unattributed"


def _ts(column: str) -> str:
    """One text form for stored timestamps written with either separator."""
    return f"replace({column},'T',' ')"


_chat_source = f"substr(f.subject_key,length('{CHAT_COMMENT_SUBJECT_PREFIX}') + 1)"
_chat_message, _chat_cid = chat_comment_source_parts_sql(_chat_source)

# Both message joins name their index: SQLite otherwise takes the primary key and reads each message's
# whole text to reach the columns after it. The index holds user messages only, so each join says so.
# That drops nothing: only a user message is ever classified (``is_owner_authored_message``).
_SOURCES_SQL = f"""
    WITH facts AS (
      SELECT f.subject_key,f.agent_thread_id,f.attributes
      FROM outcome_events f
      WHERE f.event_name='{CORRECTION_EVENT}' AND f.retracted_at IS NULL
        AND json_extract(f.attributes,'$.label') IN ('{LABEL_CORRECTION}', '{LABEL_NOT_CORRECTION}')
    ), sources AS (
      SELECT '{SOURCE_KIND_MESSAGE}' AS source_kind,
        substr(f.subject_key,length('{MESSAGE_SUBJECT_PREFIX}') + 1) AS source_id,
        m.created_at AS source_at,m.thread_id,m.active_turn_id,f.attributes,m.thread_id AS target_thread,f.subject_key
      FROM facts f LEFT JOIN messages m INDEXED BY idx_measurement_user_messages
        ON m.role='user' AND m.id=substr(f.subject_key,length('{MESSAGE_SUBJECT_PREFIX}') + 1)
      WHERE f.subject_key LIKE '{MESSAGE_SUBJECT_PREFIX}%'
      UNION ALL
      SELECT '{SOURCE_KIND_DOC_COMMENT}',substr(f.subject_key,length('{COMMENT_SUBJECT_PREFIX}') + 1),
        c.created_at,f.agent_thread_id,NULL,f.attributes,f.agent_thread_id,f.subject_key
      FROM facts f LEFT JOIN doc_comments c
        ON c.id=substr(f.subject_key,length('{COMMENT_SUBJECT_PREFIX}') + 1)
      WHERE f.subject_key LIKE '{COMMENT_SUBJECT_PREFIX}%'
      UNION ALL
      SELECT '{SOURCE_KIND_CHAT_COMMENT}',substr(f.subject_key,length('{CHAT_COMMENT_SUBJECT_PREFIX}') + 1),
        c.created_at,m.thread_id,m.active_turn_id,f.attributes,m.thread_id,f.subject_key
      FROM facts f LEFT JOIN chat_comments c
        ON c.cid={_chat_cid} AND c.user_message_id={_chat_message}
      LEFT JOIN messages m INDEXED BY idx_measurement_user_messages
        ON m.role='user' AND m.id=c.user_message_id AND m.thread_id=c.thread_id
      WHERE f.subject_key LIKE '{CHAT_COMMENT_SUBJECT_PREFIX}%'
      UNION ALL
      SELECT '{SOURCE_KIND_DECISION_ANSWER}',substr(f.subject_key,length('{DECISION_SUBJECT_PREFIX}') + 1),
        {decision_answer_arrived_at_sql('d')},f.agent_thread_id,NULL,f.attributes,f.agent_thread_id,f.subject_key
      FROM facts f LEFT JOIN artifact_identities d ON f.subject_key={decision_answer_subject_key_sql('d')}
        AND d.integration='local' AND d.type='plan-decision'
      WHERE f.subject_key LIKE '{DECISION_SUBJECT_PREFIX}%'
    )
"""

_ATTRIBUTED_SQL = _SOURCES_SQL + f"""
    SELECT s.source_kind,s.source_id,s.source_at,s.attributes,s.thread_id,s.active_turn_id,
      {_ts('s.source_at')} AS arrived
    FROM sources s
"""
"""Each source and what finds its turn; the turn itself is found by :class:`_ThreadTurns`.

The turn search stays out of SQL: a per-source subquery scans and sorts the thread's turns once per source.
"""

_TURN_BATCH = 500
"""Threads per turn read, under SQLite's bound-variable limit."""


class _ThreadTurns:
    """Every turn of the given threads, each thread's in (start, turn order), read once."""

    def __init__(self, db: sqlite3.Connection, thread_ids: Iterable[str]) -> None:
        by_thread: dict[str, list[tuple[str, int, str, str | None]]] = {}
        ids = sorted(set(thread_ids))
        cursor = db.cursor()
        cursor.row_factory = None  # plain tuples: this reads every turn of the threads involved
        for at in range(0, len(ids), _TURN_BATCH):
            batch = ids[at:at + _TURN_BATCH]
            for thread_id, started, order, turn_id, node_id in cursor.execute(
                f"SELECT thread_id,{_ts('started_at')},turn_order,id,plan_node_id FROM active_turns "
                f"WHERE thread_id IN ({','.join('?' * len(batch))})", batch,
            ):
                by_thread.setdefault(thread_id, []).append((started, order, turn_id, node_id))
        for turns in by_thread.values():
            turns.sort(key=lambda turn: (turn[0], turn[1]))
        self._turns = by_thread
        self._starts = {thread: [turn[0] for turn in turns] for thread, turns in by_thread.items()}

    def node_before(self, thread_id: str | None, arrived: str | None, own_turn: str | None) -> str | None:
        """The task of the latest turn in the thread that started before ``arrived``, never ``own_turn``.

        Latest is by start, then turn order, both unique together, so exactly one turn answers.
        """
        if thread_id is None or arrived is None or thread_id not in self._turns:
            return None
        turns = self._turns[thread_id]
        for index in range(bisect_left(self._starts[thread_id], arrived) - 1, -1, -1):
            if turns[index][2] != own_turn:  # a turn id is unique, so this skips at most one
                return turns[index][3]
        return None


_ACTIVE_VERSION_ONLY = f"""{version_key_sql('s.attributes')}=(
      SELECT json_extract(value,'$.key') FROM settings WHERE key='{ACTIVE_VERSION_SETTING}')"""
"""Measurement reads the one activated classifier version; with none activated nothing matches."""

FIRST_ARRIVAL_SQL = _SOURCES_SQL + f"SELECT MIN(source_at) FROM sources s WHERE {_ACTIVE_VERSION_ONLY}"
"""The earliest arrival of a source the active version classified: where corrections began to be measured."""

_COVERAGE_SQL = _SOURCES_SQL + f""", windowed AS (
      SELECT * FROM sources s
      WHERE {_ts('s.source_at')} >= :start AND {_ts('s.source_at')} < :end AND {_ACTIVE_VERSION_ONLY}
    ), last_turns AS (
      SELECT t.thread_id,MAX({_ts('t.started_at')}) AS started FROM active_turns t
      WHERE t.thread_id IN (SELECT target_thread FROM windowed) GROUP BY t.thread_id
    )
    SELECT s.source_kind,s.source_id,s.source_at,s.attributes,s.target_thread,
      EXISTS(SELECT 1 FROM outcome_events t
        WHERE t.event_name='{TRIAGE_EVENT}' AND t.subject_key=s.subject_key) AS triaged,
      (s.source_kind='{SOURCE_KIND_MESSAGE}' AND s.active_turn_id IS NOT NULL)
        OR COALESCE(l.started > {_ts('s.source_at')}, 0) AS later_turn
    FROM windowed s LEFT JOIN last_turns l ON l.thread_id=s.target_thread
"""


@dataclass(frozen=True)
class AttributedFact:
    """One correction source, the classifier version that counted it (None: a plan event, no classifier), and its node."""

    source_kind: str
    source_id: str
    source_at: str | None
    counter: str | None
    is_correction: bool
    node_id: str | None
    sent_back_by_person: bool = False  # a sent-back fact that is the person's, not an agent's own review


def _latest_classifications(rows: Iterable[sqlite3.Row]) -> list[sqlite3.Row]:
    """Keep the latest classification for each source, preserving first on ties."""
    latest: dict[tuple[str, str], tuple[str, sqlite3.Row]] = {}
    for row in rows:
        attributes = json.loads(row['attributes'])
        key = (str(row['source_kind']), str(row['source_id']))
        seen = str(attributes.get('classified_at') or '')
        if key not in latest or seen > latest[key][0]:
            latest[key] = (seen, row)
    return [row for _, row in latest.values()]


_SELECTED_NODES = "SELECT value FROM json_each(?)"
"""Selected node ids bound as one JSON array, so any number of them fits one bound variable."""

_SELECTED_THREADS_SQL = (f"SELECT DISTINCT thread_id FROM active_turns "
                         f"WHERE plan_node_id IN ({_SELECTED_NODES})")
"""Threads with a turn bound to a selected node: only their facts can be attributed to one."""


def _measured_attributed_facts(db: sqlite3.Connection, selected: str | None = None) -> list[AttributedFact]:
    """Latest facts of Measurement's activated classifier, retaining task attribution.

    With ``selected`` (a JSON array of node ids), facts in threads that never ran a selected node are
    dropped before their turns are read: ``node_before`` only returns a node one of the thread's own turns
    was bound to. The latest classification is chosen first, so the result equals filtering the full read.
    """
    rows = _latest_classifications(db.execute(_ATTRIBUTED_SQL + f" WHERE {_ACTIVE_VERSION_ONLY}").fetchall())
    if selected is not None:
        threads = {thread for (thread,) in db.execute(_SELECTED_THREADS_SQL, (selected,))}
        rows = [row for row in rows if row['thread_id'] in threads]
    turns = _ThreadTurns(db, (row['thread_id'] for row in rows if row['thread_id'] is not None))
    facts = []
    for row in rows:
        attributes = json.loads(row['attributes'])
        facts.append(AttributedFact(
            str(row['source_kind']), str(row['source_id']), row['source_at'],
            str(attributes.get('asset_version')), attributes.get('label') == LABEL_CORRECTION,
            turns.node_before(row['thread_id'], row['arrived'], row['active_turn_id'])))
    return facts


def _plan_attributed_facts(db: sqlite3.Connection, selected: str | None = None) -> list[AttributedFact]:
    """Plan-sourced correction facts, attributed to the work they corrected.

    Missing source events and missing corrected nodes stay unattributed. With ``selected`` (a JSON array
    of node ids), only facts on those nodes are read.
    """
    only_selected = "" if selected is None else f" AND n.id IN ({_SELECTED_NODES})"
    rows = db.execute(f"""
        SELECT f.subject_key,e.created_at AS source_at,f.attributes,n.id AS source_node,
          CASE WHEN e.event='review_rejected' THEN {person_sent_back_sql('e')} ELSE 0 END AS by_person
        FROM outcome_events f
        LEFT JOIN plan_node_events e ON e.id = CASE
          WHEN f.subject_key LIKE '{SENT_BACK_SUBJECT_PREFIX}%'
            THEN substr(f.subject_key, length('{SENT_BACK_SUBJECT_PREFIX}') + 1)
          WHEN f.subject_key LIKE '{SELF_CAUGHT_SUBJECT_PREFIX}%'
            THEN substr(f.subject_key, length('{SELF_CAUGHT_SUBJECT_PREFIX}') + 1)
          END AND ((f.subject_key LIKE '{SENT_BACK_SUBJECT_PREFIX}%' AND e.event='review_rejected')
                OR (f.subject_key LIKE '{SELF_CAUGHT_SUBJECT_PREFIX}%' AND e.event='correction_created'))
        LEFT JOIN plan_nodes n ON n.id = CASE
          WHEN e.event='review_rejected' THEN e.node_id
          WHEN e.event='correction_created' AND json_valid(e.payload_json)
            THEN json_extract(e.payload_json,'$.source_node_id') END
        WHERE f.event_name=? AND f.retracted_at IS NULL
          AND (f.subject_key LIKE '{SENT_BACK_SUBJECT_PREFIX}%'
            OR f.subject_key LIKE '{SELF_CAUGHT_SUBJECT_PREFIX}%'){only_selected}
    """, (CORRECTION_EVENT,) if selected is None else (CORRECTION_EVENT, selected)).fetchall()
    facts = []
    for row in rows:
        attributes = json.loads(row['attributes'])
        kind = str(attributes.get('source_kind') or '')
        facts.append(AttributedFact(kind, str(attributes.get('source_id') or ''), row['source_at'],
                                    None, attributes.get('label') == LABEL_CORRECTION,
                                    row['source_node'], bool(row['by_person'])))
    return facts


def attributed_facts(db: sqlite3.Connection, *, node_ids: Iterable[str] | None = None) -> list[AttributedFact]:
    """Latest active person classifications and plan-sourced correction facts, optionally only those
    attributed to selected plan nodes."""
    selected = None if node_ids is None else frozenset(node_ids)
    if selected is not None and not selected:
        return []
    bound = None if selected is None else json.dumps(sorted(selected))
    facts = _measured_attributed_facts(db, bound) + _plan_attributed_facts(db, bound)
    return facts if selected is None else [fact for fact in facts if fact.node_id in selected]


@dataclass(frozen=True)
class CorrectionCoverage:
    """One correction's arrival, target thread, whether it was triaged, and whether a turn has had it since."""

    arrived: str
    thread: str | None
    triaged: bool
    later_turn: bool


def person_correction_coverage(db: sqlite3.Connection, start: str, end: str) -> list[CorrectionCoverage]:
    """The person's corrections arriving in [start, end), one per source, each with its triage and idle state.

    ``start`` and ``end`` are stored UTC instants (``YYYY-MM-DD HH``), so rows outside the window are
    dropped by the read and never decoded.

    Messages, chat comments, document comments and decision answers only: a sent-back review is the reviewer's
    and is counted as a rejection. Only facts of the activated classifier version are read
    (``active_corrections_version``): a version still backfilling, or never activated, is not
    served. A source that version classified more than once counts once, by its latest fact.
    A source whose arrival cannot be resolved has no time and is left out.

    ``triaged`` is a ``learning_loop.correction_triage`` fact on the same subject, any tier.
    ``later_turn`` is a turn that has had the correction: one that took the message in (a steer into a
    running turn included), or any turn started in the target thread after it arrived. An archived
    thread that never ran again, or a deleted one (its turn rows go with it), has none and reads as idle.
    The last turn start is read once per target thread, not once per correction.
    """
    rows = db.execute(_COVERAGE_SQL, {"start": start, "end": end}).fetchall()
    timed = (row for row in rows if row["source_at"] is not None)
    return [
        CorrectionCoverage(str(row["source_at"]), None if row["target_thread"] is None else str(row["target_thread"]),
                           bool(row["triaged"]), bool(row["later_turn"]))
        for row in _latest_classifications(timed)
        if json.loads(row["attributes"]).get("label") == LABEL_CORRECTION
    ]


def workflow_run_of(node_id: str | None, parents: Mapping[str, str | None], runs: Iterable[str]) -> str:
    """The workflow run a node belongs to: the nearest run at or above it, else Not in a workflow.

    ``parents`` maps each plan node to its parent; ``runs`` are the run nodes. A fact with no node is
    Unattributed.
    """
    if node_id is None:
        return UNATTRIBUTED
    roots, seen = runs if isinstance(runs, (set, frozenset)) else set(runs), set()
    current: str | None = node_id
    while current is not None and current not in seen:
        if current in roots:
            return current
        seen.add(current)
        current = parents.get(current)
    return NOT_IN_WORKFLOW


def served_step_sql(node_alias: str) -> str:
    """Trusted node alias: the step a top-level node's plan was delegated from, else NULL.

    The plan tree, the plan's cost and its Pause and Resume all place a worker's plan under that step by
    the one newest-attachment rule (``plans.public.newest_attachment_sql``); run membership reads the same
    rule here, so a run's steps are the nodes the plan tree shows under it. Readers select it as
    ``served_step``.
    """
    return (f"CASE WHEN {node_alias}.parent_id IS NULL THEN (SELECT {newest_attachment_sql('served_plan')}"
            f" FROM plans served_plan WHERE served_plan.id={node_alias}.plan_id"
            " AND served_plan.owner_kind='thread') END")


def served_cte(plan_ids_sql: str) -> str:
    """``served_step_sql``'s answer for every plan ``plan_ids_sql`` selects, as the CTE ``served(plan_id, step)``.

    The rule depends on the plan alone. A read of whole plans works it out here once per plan and takes it
    from ``SERVED_STEP``; ``served_step_sql`` would walk the delegating step's events again for every
    top-level node of the plan. The ``+`` keeps SQLite off the owner index, which would visit every
    thread's plan to find the few selected, so the plans are looked up by id.
    """
    return (f"served(plan_id,step) AS MATERIALIZED (SELECT p.id,{newest_attachment_sql('p')} FROM plans p"
            f" WHERE +p.owner_kind='thread' AND p.id IN ({plan_ids_sql}))")


#: ``served_step`` of node ``n`` in a read that carries ``served_cte``.
SERVED_STEP = "CASE WHEN n.parent_id IS NULL THEN (SELECT step FROM served WHERE plan_id=n.plan_id) END"


def _step_up(node: Mapping[str, Any], by_id: Mapping[str, Mapping[str, Any]]) -> str | None:
    """The node a run walk visits next: the parent, or, for the top node of a worker's plan that carries the
    workflow of the step it was delegated from (``served_step``), that step, whose run it continues."""
    served = by_id.get(node["served_step"]) if node["parent_id"] is None else None
    if served is not None and node["workflow_ref"] and served["workflow_ref"] == node["workflow_ref"]:
        return str(served["id"])
    return node["parent_id"]


def run_parents(nodes: Sequence[Mapping[str, Any]]) -> dict[str, str | None]:
    """Each node's next step up for run membership (``workflow_run_of``) and for ``run_roots``."""
    by_id = {node["id"]: node for node in nodes}
    return {node["id"]: _step_up(node, by_id) for node in nodes}


def run_roots(nodes: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Nodes carrying a workflow with no ancestor carrying the same workflow (design §3.1).

    Ancestors are the steps up ``run_parents`` gives, so a worker's step of a run continues that run
    though it sits in the worker's plan. A send-back's revision and an accepted step's follow-up keep
    their source's workflow and continue that run.
    """
    by_id, parents = {node["id"]: node for node in nodes}, run_parents(nodes)
    roots = []
    for node in nodes:
        if not node["workflow_ref"]:
            continue
        source = by_id.get(node["follow_up_of"])
        if source is not None and source["workflow_ref"] == node["workflow_ref"]:
            continue
        parent, seen = by_id.get(parents[node["id"]]), set()
        while parent is not None and parent["id"] not in seen and parent["workflow_ref"] != node["workflow_ref"]:
            seen.add(parent["id"])
            parent = by_id.get(parents[parent["id"]])
        if parent is None or parent["workflow_ref"] != node["workflow_ref"]:
            roots.append(node)
    return roots
