"""The verdict's read phase: workflow runs, their groups and settled facts from real history (design §3.1-§3.5).

``read_snapshot(db)`` only reads, so it runs on ``run_read``. ``price_snapshot(db, snapshot)`` prices each run
through Measurement's own chain (``api.measurement_model_cost``); ``materialize_chain`` fills a TEMP table, which
the ``query_only`` read lane refuses, so it runs on ``run_bulk`` as Measurement's chain reads do. Neither writes
the main database; ``core.workflow_verdict_rules.compute`` then runs off the database.

Owners this module calls rather than copies: ``tools.workflow_task_fields.judged_version`` (which versions are
judged), ``core.correction_attribution`` (which run a correction belongs to), ``core.cost_identity`` (model
identity) and ``api.measurement_model_cost`` with ``api.measurement_queries.outcome_ctes`` (cost).
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Mapping, Sequence

from core.cost_identity import IdentityResolver
from api.measurement_model_cost import (MODEL_GROUPS_SQL, clear_chain, materialize_chain, query_model_costs,
                                        query_recording_gaps)
from core.correction_attribution import (SERVED_STEP, attributed_facts, run_parents, run_roots, served_cte,
                                         workflow_run_of)
from core.measurement_scope import Grain
from infra.measure_registry import workflow_for_file
from infra.packed_rows import fetch_all
from plans.public import run_end_records
from core.workflow_run_work import sort_costs, turned, worked
from core.workflow_verdict_rules import Definition, FrozenPlan, Snapshot, WorkflowHistory
from core.workflow_verdict_types import split_subject, subject_of
from core.workflow_verdicts import MIXED, OUTCOME_STATES, TERMINAL_STATES, CorrectionFact, KpiRow, Run, parse_ts
from tools.workflow_owners import thread_workflow_owners
from tools.workflow_task_fields import judged_version

MODEL_SHARE = 0.8  # design §3.3: the run's own fresh tokens on one identity
PLANNED_EVENT, REACHED_EVENT = "measurement.verdict.planned", "measurement.verdict.reached"
OPEN_BATCH_LIMIT = 100
# Workflow versions in use, latest first, without a reached verdict: the recorded plan is written by the job
# that first evaluates a version, so an open version is one the plan nodes show and no reached event closes.
_OPEN_WORKFLOWS_SQL = """
    SELECT used.ref, used.version FROM (
      SELECT workflow_ref AS ref, workflow_version AS version, MAX(created_at) AS latest FROM plan_nodes
      WHERE workflow_ref IS NOT NULL AND workflow_version IS NOT NULL GROUP BY workflow_ref, workflow_version
    ) used
    WHERE NOT EXISTS (
      SELECT 1 FROM outcome_events reached
      WHERE reached.event_name=:reached AND reached.retracted_at IS NULL
        AND reached.subject_key='workflow:'||used.ref||'@'||used.version)
    ORDER BY used.latest DESC, used.ref, used.version
"""
_BANDS = {"XS": "XS-S", "S": "XS-S", "M": "M", "L": "L+", "XL": "L+", "XXL": "L+"}
# The KPI formula engine (KPI slice 2) supplies these rows; with no reader every deciding KPI is Not comparable.
KpiReader = Callable[[sqlite3.Connection, Sequence[Run], Sequence[Definition]],
                     Mapping[str, Mapping[str, tuple[KpiRow, ...]]]]


def json_ids(values: Iterable[str]) -> str:
    """The distinct ids as the JSON array a ``json_each(:ids)`` filter binds."""
    return json.dumps(sorted(set(values)))


def size_band(size: object) -> str:
    return _BANDS.get(str(size), "unsized")


def model_key(identity_key: str) -> str:
    """One model whatever harness or subscription ran it: the identity without its transport prefix."""
    return identity_key.rpartition("/")[2] or identity_key


def _model_groups(db: sqlite3.Connection, trees: Mapping[str, Sequence[Mapping[str, Any]]]) -> dict[str, str]:
    """Each run's model from its plan owner's fresh tokens on the run's tasks."""
    run_of = {node["id"]: run_id for run_id, nodes in trees.items() for node in nodes}
    rows = fetch_all(db, MODEL_GROUPS_SQL, {"ids": json_ids(run_of)})
    resolve = IdentityResolver(db)
    totals: defaultdict[str, defaultdict[str, float]] = defaultdict(lambda: defaultdict(float))
    for row in rows:
        totals[run_of[row["node_id"]]][model_key(resolve(dict(row)).key)] += float(row["fresh"] or 0)
    groups = {}
    for node_id, by_model in totals.items():
        model, tokens = max(by_model.items(), key=lambda item: item[1])
        whole = sum(by_model.values())
        groups[node_id] = model if whole > 0 and tokens / whole >= MODEL_SHARE else MIXED
    return groups


def terminal_times(db: sqlite3.Connection, node_ids: Sequence[str]) -> dict[tuple[str, str], str]:
    """First terminal times by state, normalized as UTC instants."""
    rows = db.execute("""
        SELECT node_id, CASE WHEN new_state='accepted_with_followup' THEN 'accepted' ELSE new_state END AS state,
          MIN(datetime(created_at)) AS at FROM plan_node_events
        WHERE node_id IN (SELECT value FROM json_each(:ids))
          AND new_state IN ('accepted','accepted_with_followup','failed','closed')
        GROUP BY node_id, 2
    """, {"ids": json_ids(node_ids)}).fetchall()
    return {(row["node_id"], row["state"]): row["at"] for row in rows}


def _nodes(db: sqlite3.Connection, plan_ids: Iterable[str] | None = None,
           workflow_refs: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """Nodes in all plans, selected plans, or plans that contain selected workflows."""
    if plan_ids is not None and workflow_refs is not None:
        raise ValueError("select nodes by plan ids or workflow refs, not both")
    if workflow_refs is not None:
        refs = json_ids(workflow_refs)
        if refs == "[]":
            return []
        params = {"workflow_refs": refs}
        plans = """SELECT DISTINCT plan_id FROM plan_nodes
                   WHERE workflow_ref IN (SELECT value FROM json_each(:workflow_refs))"""
    elif plan_ids is not None:
        params, plans = {"plans": json_ids(plan_ids)}, "SELECT value FROM json_each(:plans)"
    else:
        params, plans = {}, "SELECT id FROM plans"
    return [dict(row) for row in fetch_all(db, f"""
        WITH selected_plans(plan_id) AS ({plans}), {served_cte("SELECT plan_id FROM selected_plans")}
        SELECT id, plan_id, parent_id, follow_up_of, kind, state, assignee, workflow_ref, workflow_version, difficulty, size,
          {SERVED_STEP} AS served_step, created_at, updated_at FROM plan_nodes n
        WHERE plan_id IN (SELECT plan_id FROM selected_plans)
    """, params)]


def workflow_definitions(db: sqlite3.Connection) -> tuple[dict[str, list[Definition]], dict[str, str]]:
    """Each workflow's definition history, attributed through its live owner and sidecar path.

    ``measure_definitions`` keeps declaration history, but never a workflow-owner registry. The
    effective owner rule remains ``tools.workflow_owners``: a definition counts only while its
    owner's current workflow skill still names the same ``measures.yaml`` beside its SKILL.md.
    """
    rows = [dict(row) for row in db.execute(
        "SELECT owner_thread_id, kind, name, version, spec_json, file_path, synced_at, removed, version_attr FROM measure_definitions"
    ).fetchall()]
    workflows = {owner: thread_workflow_owners(owner, db) for owner in {str(row['owner_thread_id']) for row in rows}}
    by_workflow: dict[str, list[Definition]] = defaultdict(list)
    owners: dict[str, str] = {}
    for row in rows:
        owner = row['owner_thread_id']
        workflow = workflow_for_file(row['file_path'], owner, workflows[owner])
        if workflow is None:
            continue
        owners[workflow] = owner
        by_workflow[workflow].append(Definition(row["kind"], row["name"], int(row["version"]),
                                                json.loads(row["spec_json"]), row["synced_at"],
                                                bool(row["removed"]), row["file_path"], row['version_attr']))
    return by_workflow, owners


def open_workflow_subjects(db: sqlite3.Connection, *, limit: int = OPEN_BATCH_LIMIT) -> frozenset[str]:
    """The latest ``limit`` judged workflow versions with no reached verdict.

    Latest use first, so a version that never gets a baseline cannot starve newer ones. A version that is
    not judged (unversioned, a local edit) is skipped here, in Python, and the scan stops at ``limit``.
    """
    if not 1 <= limit <= OPEN_BATCH_LIMIT:
        raise ValueError(f"limit must be between 1 and {OPEN_BATCH_LIMIT}")
    found: list[str] = []
    for row in db.execute(_OPEN_WORKFLOWS_SQL, {"reached": REACHED_EVENT}):
        if judged_version(row["version"]):
            found.append(subject_of("workflow", row["ref"], row["version"]))
            if len(found) == limit:
                break
    return frozenset(found)


def _recorded(db: sqlite3.Connection, index: str, where: str, params: Mapping[str, object]
              ) -> tuple[dict[str, FrozenPlan], frozenset[str]]:
    """The one reader of recorded plan and reached events; callers add the subject filter."""
    query = f"""
        SELECT subject_key, event_name, attributes FROM outcome_events{index}
        WHERE event_name IN (:planned, :reached) AND retracted_at IS NULL AND subject_key IS NOT NULL{where}
    """
    plans, reached = {}, set()
    for row in db.execute(query, {"planned": PLANNED_EVENT, "reached": REACHED_EVENT, **params}).fetchall():
        if row["event_name"] == REACHED_EVENT:
            reached.add(row["subject_key"])
        else:
            plans[row["subject_key"]] = FrozenPlan.decoded(json.loads(row["attributes"])["plan"])
    return plans, frozenset(reached)


def recorded_verdicts(db: sqlite3.Connection, subjects: Iterable[str] | None = None) -> tuple[dict[str, FrozenPlan], frozenset[str]]:
    """Recorded plan and reached state, optionally for one bounded subject batch."""
    if subjects is None:
        return _recorded(db, "", "", {})
    encoded = json_ids(subjects)
    if encoded == "[]":
        return {}, frozenset()
    return _recorded(db, "", " AND subject_key IN (SELECT value FROM json_each(:subjects))", {"subjects": encoded})


def recorded_lesson_plans(db: sqlite3.Connection, lesson_id: str) -> dict[str, FrozenPlan]:
    """A lesson's recorded plan per version, for the trial read: one range on the subject index, so it reads only
    that lesson's planned and reached events (two per version), however large the table."""
    prefix = subject_of("lesson", lesson_id, "")
    plans, _reached = _recorded(db, " INDEXED BY idx_outcome_events_subject",
                                " AND subject_key >= :low AND subject_key < :high",
                                {"low": prefix, "high": prefix[:-1] + chr(ord(prefix[-1]) + 1)})
    return {split_subject(subject)[2]: plan for subject, plan in plans.items()}


def node_terminal_at(node: Mapping[str, Any], times: Mapping[tuple[str, str], str]) -> str | None:
    if node["state"] not in TERMINAL_STATES:
        return None
    state = "accepted" if node["state"] in OUTCOME_STATES else node["state"]
    return times.get((node["id"], state)) or node["updated_at"]


def read_snapshot(db: sqlite3.Connection, *, now: datetime | None = None,
                  kpi_reader: KpiReader | None = None,
                  workflow_refs: Iterable[str] | None = None) -> Snapshot:
    """Every judged workflow run, optionally only for selected workflow references."""
    now = now or datetime.now(timezone.utc)
    selected = None if workflow_refs is None else frozenset(workflow_refs)
    definitions, owners = workflow_definitions(db)
    nodes = _nodes(db, workflow_refs=selected)
    parents = run_parents(nodes)
    roots = run_roots(nodes)
    if selected is not None:
        roots = [root for root in roots if root["workflow_ref"] in selected]
    facts: dict[str, list[CorrectionFact]] = defaultdict(list)
    root_ids = frozenset(node["id"] for node in roots)  # a set: workflow_run_of tests membership once per fact
    attributed = attributed_facts(db) if selected is None else attributed_facts(db, node_ids=parents)
    for fact in attributed:
        run_id = workflow_run_of(fact.node_id, parents, root_ids)
        facts[run_id].append(CorrectionFact(
            fact.source_kind, fact.source_id, fact.source_at or "", fact.counter, fact.is_correction,
            fact.sent_back_by_person,
        ))
    members: dict[str, list[str]] = defaultdict(list)
    for node_id in parents:
        members[workflow_run_of(node_id, parents, root_ids)].append(node_id)
    judged = [node for node in roots if judged_version(node["workflow_version"])]
    judged_ids = {node["id"] for node in judged}
    trees = _subtrees(nodes, root_ids)
    models = _model_groups(db, {node["id"]: trees[node["id"]] for node in judged})
    times = terminal_times(db, [node["id"] for node in judged if node["kind"] != "phase"])
    ends = run_end_records(db, (node["id"] for node in judged if node["kind"] == "phase"))
    by_workflow: dict[str, list[Run]] = defaultdict(list)
    excluded: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for node in roots:
        if node["id"] not in judged_ids:
            reason = "local_edit" if node["workflow_version"] else "unversioned"
            excluded[node["workflow_ref"]][reason] += 1
            continue
        group = (models.get(node["id"], MIXED), node["difficulty"] or "unrated", size_band(node["size"]))
        if node["kind"] == "phase":
            end = ends.get(node["id"])
            terminal = end["_recorded_at"] if end else None
            state = {"completed": "accepted", "failed": "failed"}[end["outcome"]] if end else "pending"
        else:
            terminal, state = node_terminal_at(node, times), node["state"]
        by_workflow[node["workflow_ref"]].append(Run(
            node["id"], node["workflow_version"], group, node["created_at"], terminal, state,
            tuple(sorted(facts.get(node["id"], ()), key=lambda f: (parse_ts(f.source_at), f.source_id))),
            node_ids=tuple(members[node["id"]])))
    histories = []
    for ref in sorted(set(by_workflow) | set(excluded)):
        runs = by_workflow.get(ref, [])
        if kpi_reader is not None and runs:
            rows = kpi_reader(db, runs, definitions.get(ref, []))
            runs = [replace(run, kpi_rows=rows.get(run.run_id, {})) for run in runs]
        histories.append(WorkflowHistory(
            ref, owners.get(ref), tuple(runs), tuple(definitions.get(ref, ())),
            version_attr=next((d.version_attr for d in definitions.get(ref, ()) if not d.removed), None),
            excluded={k: v for k, v in excluded.get(ref, {}).items()},
        ))
    plans, reached = recorded_verdicts(db)
    return Snapshot(now.isoformat(), tuple(histories), plans, reached)


def read_open_snapshot(db: sqlite3.Connection, *, now: datetime | None = None,
                       limit: int = OPEN_BATCH_LIMIT, kpi_reader: KpiReader | None = None) -> Snapshot:
    """One bounded open-verdict batch; selected workflows retain only their own full history."""
    subjects = open_workflow_subjects(db, limit=limit)
    refs = {split_subject(subject)[1] for subject in subjects}
    snapshot = read_snapshot(db, now=now, kpi_reader=kpi_reader, workflow_refs=refs)
    plans, reached = recorded_verdicts(db, subjects)
    return replace(snapshot, plans=plans, reached=reached, subjects=subjects)


def history_grain(first: date, now: datetime) -> Grain:
    """Weekly UTC periods from ``first`` through the week in progress, all treated as complete, so every
    accepted task in the history has a period and Measurement's chain walk seeds from it."""
    start = first - timedelta(days=first.weekday())
    today = now.astimezone(timezone.utc).date()
    after = today - timedelta(days=today.weekday()) + timedelta(days=7)
    firsts = [start + timedelta(days=7 * step) for step in range((after - start).days // 7 + 2)]
    text = [f"{day.isoformat()} 00" for day in firsts]
    return Grain(kind="weeks", zone="UTC", current=firsts[-2].isoformat(),
                 periods=tuple(day.isoformat() for day in firsts[:-2]), starts=tuple(text[:-1]),
                 end=text[-2], current_end=text[-1], precision=13)


def _subtrees(nodes: Sequence[Mapping[str, Any]], run_ids: Iterable[str],
              stops: Iterable[str] = ()) -> dict[str, list[Mapping[str, Any]]]:
    """Each run's tasks in its own plan: itself and every descendant, stopping at any run in ``run_ids`` or ``stops``."""
    children: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for node in nodes:
        if node["parent_id"]:
            children[node["parent_id"]].append(node)
    by_id, wanted, trees = {node["id"]: node for node in nodes}, set(run_ids), {}
    stop = wanted | set(stops)
    for run_id in wanted:
        stack, tree = [by_id[run_id]], []
        while stack:
            node = stack.pop()
            tree.append(node)
            stack += [child for child in children[node["id"]] if child["id"] not in stop]
        trees[run_id] = [node for node in tree if node["kind"] == "task" and (node["assignee"] or "") != "user"]
    return trees


def price_snapshot(db: sqlite3.Connection, snapshot: Snapshot, *, among: Iterable[Run] = (),
                   nested_runs: bool = False) -> Snapshot:
    """Each settled run's cost: the API-equivalent price of the chains held by the tasks in its subtree.

    Measurement's own walk (``measurement_chain``) prices each accepted task, its non-accepted descendants and
    sent-back predecessors included, so every recorded call is counted once, in the chain that holds it. A terminal
    task (failed, closed, corrected) that no revision replaced, and that no accepted chain reaches or only accepted
    tasks in no run reach (a helper's run), is walked the same way as a seed, to its own terminal time; with
    ``nested_runs`` (the workflow reads) so is one that only another plan's accepted step reaches (``chain_ctes``).

    A local-model call has no API price: it adds no dollars and is not unknown, as plan accounting reads it
    (``plans.usage_cost``). So a run's cost is its priced calls' dollars, and a run whose only calls are local
    has no price (None), as an all-local task reads ``known`` None there. A run with both is marked
    ``cost_without_local``: the table shows its priced dollars, and a verdict reads its cost as unknown
    (``Run.comparable_cost``), since a local call is not $0.

    Unknown (None), never 0, when the run has no tasks, when any call in a chain counted for it can't be priced or
    failed to reach the ledger, when its plan's owner is unknown, or when a task in the subtree is held by no chain
    of the subtree (still open, a revision still open, or reached by an accepted step of another run; with
    ``nested_runs``, of another run in its own plan).

    ``worked`` is False for a run with no recorded work: no call, recording gap or turn on one of its tasks or any
    node their chains hold. Its cost is a true 0, but the per-run resource averages leave it out (``measures``).

    ``among`` names the larger set of runs this snapshot is one part of, for a reader that prices a part at a
    time: each subtree stops at those runs too, and the price chain's weeks start at the first of them, so a
    run's cost is the one pricing the whole set gives it.
    """
    runs = [run for history in snapshot.workflows for run in history.runs if run.terminal_at]
    if not runs:
        return snapshot
    others = [run for run in among if run.terminal_at]
    plan_of = {row["id"]: row["plan_id"] for row in db.execute(
        "SELECT id, plan_id FROM plan_nodes WHERE id IN (SELECT value FROM json_each(:ids))",
        {"ids": json_ids(run.run_id for run in runs)}).fetchall()}
    trees = _subtrees(_nodes(db, set(plan_of.values())), [run.run_id for run in runs], [run.run_id for run in others])
    owner_of = {row["id"]: row["user_id"] for row in db.execute("""
        SELECT p.id, t.user_id FROM plans p JOIN threads t ON t.id=p.owner_id
        WHERE p.owner_kind='thread' AND p.id IN (SELECT value FROM json_each(:plans))
    """, {"plans": json_ids(plan_of.values())}).fetchall()}
    first = min(parse_ts(run.started_at) for run in [*runs, *others]).date()
    grain = history_grain(first, parse_ts(snapshot.now))
    unknown: set[str] = set()
    local: set[str] = set()  # tasks with a local-model call
    priced: set[str] = set()  # tasks with a call that has an API price
    dollars: defaultdict[str, float] = defaultdict(float)
    held: defaultdict[str, set[str]] = defaultdict(set)  # a chain's task id -> the nodes of its chain
    for user_id in set(owner_of.values()):
        tasks = {node["id"] for run in runs if owner_of.get(plan_of.get(run.run_id)) == user_id
                 for node in trees[run.run_id]}
        params = {"user_id": user_id, "scope_project": "all", "scope_agent": None, "grain": grain}
        chain = materialize_chain(db, params, tasks, seeded=True, nested_runs=nested_runs)
        try:
            sort_costs(query_model_costs(db, params, IdentityResolver(db), task_ids=tasks, chain_rows=chain),
                        local, unknown, priced, dollars)
            unknown |= query_recording_gaps(db, params, task_ids=tasks, chain_rows=chain)
            for row in db.execute(f"SELECT task_id, node_id FROM {chain}").fetchall():
                held[row["task_id"]].add(row["node_id"])
        finally:
            clear_chain(db)
    turned_ids = turned(db, set().union(*held.values(), *({node["id"] for node in tree} for tree in trees.values())))

    def cost(run: Run, ids: set[str]) -> float | None:
        if not ids or ids & unknown or owner_of.get(plan_of.get(run.run_id)) is None:
            return None
        if not ids <= set().union(*(held[task_id] for task_id in ids)):
            return None
        if ids & local and not ids & priced:
            return None
        return sum(dollars[task_id] for task_id in ids)

    def priced_run(run: Run) -> Run:
        ids = {node["id"] for node in trees.get(run.run_id, ())}
        value = cost(run, ids)
        return replace(run, cost=value, cost_without_local=value is not None and bool(ids & local),
                       worked=worked(ids, held, local | priced | unknown, turned_ids))

    return replace(snapshot, workflows=tuple(
        replace(history, runs=tuple(priced_run(run) if run.terminal_at else run for run in history.runs))
        for history in snapshot.workflows))
