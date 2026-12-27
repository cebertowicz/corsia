"""Withhold Local only words from what ``corsia_api``'s Measurement reads return.

Measurement's figures cover every chat, so its answers name chats, projects, workflows, steps, lessons
and KPIs. Here the ones written in Local only work give way to the words that stand in for them; the
rows, ids, figures, counts and order stay. Like ``tools.conductor_api_words``, which calls this, it runs
on the agent's copy and holds no rule of its own (``plans.withheld_projection``).
"""

from __future__ import annotations

from collections.abc import Iterable
import json
from typing import Any

from core.workspace_layout import thread_tray_owners
from plans.public import DocumentWords, Withheld, project_withheld

#: A lesson row's parts in the report's own words. The rest is the lesson's, its id included: an agent
#: names a lesson by its id.
_LESSON_FACTS = ("kind", "version", "state", "source_status", "source_scope", "source_scope_reason",
                 "lifecycle_reason", "review_after", "correction_status", "project_ids_reason",
                 "carrying_cost", "source_bytes_reason", "evidence_kind", "identity_reason")
#: The texts of a KPI's versions and periods that are the report's own. Any other is its agent's.
_KPI_FACTS = ("period", "label", "status", "as_of", "first_seen")


def _named(row: dict, words: str | None, *keys: str) -> dict:
    """``row`` with ``words`` in place of the texts under these keys; a missing one stays missing."""
    if words is None:
        return row
    return {**row, **{key: words for key in keys if row.get(key) is not None}}


def agents(withheld: Withheld, answer: dict) -> dict:
    """The Agents table, its findings and the projects beside it."""
    chats = withheld.chats(row["agent"]["id"] for part in ("rows", "findings") for row in answer[part])

    def project(row: dict) -> dict:
        return _named(row, withheld.owner("project", row["id"]), "name")

    def agent(row: dict) -> dict:
        who = row["agent"]
        return {**row, "agent": {**_named(who, chats.get(who["id"]), "name"), "project": project(who["project"])}}

    return {**answer, **{part: [agent(row) for row in answer[part]] for part in ("rows", "findings")},
            "project_summaries": [{**row, "project": project(row["project"])} for row in answer["project_summaries"]],
            "inactive_projects": [project(row) for row in answer["inactive_projects"]]}


def no_task_calls(withheld: Withheld, answer: dict) -> dict:
    chats = withheld.chats(row["id"] for row in answer["agents"])
    return {**answer, "agents": [_named(row, chats.get(row["id"]), "label") for row in answer["agents"]]}


def where_to_look(withheld: Withheld, answer: dict) -> dict:
    """What moved most: a row's subject is an agent, a model, or the scope asked for, which may be a project."""
    kinds = {"agent": "thread", "scope": "project"}
    withheld.chats(row["subject"]["id"] for part in ("worse", "improved") for row in answer[part]
                   if row["subject"]["kind"] == "agent")

    def moved(row: dict) -> dict:
        who = row["subject"]
        return {**row, "subject": _named(who, withheld.owner(kinds.get(who["kind"]), who["id"]), "name")}

    return {**answer, **{part: [moved(row) for row in answer[part]] for part in ("worse", "improved")}}


def agent_kpis(withheld: Withheld, answer: dict) -> dict:
    """One agent's KPIs, whose names, formulas and event values that agent wrote."""
    words = withheld.owner("thread", answer["scope"]["agent"])
    if words is None:
        return answer
    # Only the whole form has periods; a row of any other shape keeps nothing not known to be safe.
    return {**answer, "kpis": [_kpi_withheld(row, words) if "periods" in row else _short_kpi_withheld(row, words)
                               for row in answer["kpis"]]}


def _short_kpi_withheld(row: dict, words: str) -> dict:
    """One KPI's short form without its agent's words.

    Only numbers, flags, nulls and, inside its two periods, the report's own texts stay. Any other value
    is replaced whole, a field added later included.
    """
    def plain(value: Any, *, own: bool = False) -> Any:
        return value if value is None or isinstance(value, (int, float)) or (own and isinstance(value, str)) else words

    return {key: {name: plain(item, own=name in _KPI_FACTS) for name, item in value.items()}
            if key in ("current", "last_complete") and isinstance(value, dict) else plain(value)
            for key, value in row.items()}


def _kpi_withheld(row: dict, words: str) -> dict:
    """One KPI's figures without its agent's words.

    A version's name can be any value of an event, so each goes by its label, which still matches it to
    its figures in every period. A formula's parts name events and attributes, in their keys too, so only
    the numbers and flags beside them stay.
    """
    labels = {item["version"]: item["label"] for item in row["versions"] if item["short_hash"] is not None}

    def figures(part: dict) -> dict:
        out = {key: words if isinstance(value, str) and key not in _KPI_FACTS else value for key, value in part.items()}
        if "version" in part:
            out["version"] = labels.get(part["version"], part["version"])
        if part.get("conflicted"):
            out["conflicted"] = [[words for _value in key] for key in part["conflicted"]]
        return out

    return {**row, "name": words, "workflow": row["workflow"] and words,
            "spec": {key: words if isinstance(value, (str, dict, list)) else value for key, value in row["spec"].items()},
            "versions": [figures(item) for item in row["versions"]],
            "periods": [{**figures(period), "versions": [figures(item) for item in period["versions"]]}
                        for period in row["periods"]]}


class _WorkflowWriters:
    """Which chats ran each workflow of one answer and which wrote each step title.

    A workflow, and a step title many runs share, is not one chat's. It is withheld only when every chat
    that used it is, because otherwise the reader has the same words from a chat it may read. Only chats
    that exist count, as in the answer: a deleted one leaves its plan behind, but nobody can read it there.
    """

    def __init__(self, withheld: Withheld, refs: list[str], *, db):
        self._withheld = withheld
        self._runners: dict[str, set[str]] = {}
        self._titles: dict[tuple[str, str], set[str]] = {}
        for row in db.execute(
            "SELECT DISTINCT run.workflow_ref AS ref, p.owner_id AS owner, step.title AS title"
            " FROM plan_nodes run JOIN plans p ON p.id=run.plan_id AND p.owner_kind='thread'"
            " JOIN threads t ON t.id=p.owner_id"
            " LEFT JOIN plan_nodes step ON step.plan_id=run.plan_id AND step.parent_id=run.id"
            " AND step.workflow_step IS NOT NULL"
            " WHERE run.workflow_ref IN (SELECT value FROM json_each(?))", (json.dumps(refs),),
        ).fetchall():
            self._runners.setdefault(row["ref"], set()).add(row["owner"])
            if row["title"] is not None:
                self._titles.setdefault((row["ref"], row["title"]), set()).add(row["owner"])
        self._chats = withheld.chats(owner for owners in self._runners.values() for owner in owners)

    def _words(self, owners: Iterable[str]) -> str | None:
        """The words standing in for what all of these chats wrote, or None when the reader may read one.

        With no chat found (the runs changed since the answer), nothing shows the reader may read it.
        """
        hidden = [self._chats.get(owner) for owner in sorted(owners)]
        if not hidden:
            return self._withheld.unknown_chat()
        return hidden[0] if all(hidden) else None

    def ref(self, ref: str) -> str | None:
        return self._words(self._runners.get(ref, ()))

    def step(self, ref: str, title: str) -> str | None:
        """A title no step carries any more (renamed since the answer) is judged by whether any runner is withheld."""
        owners, runners = self._titles.get((ref, title)), self._runners.get(ref, set())
        if owners or not runners:
            return self._words(owners or ())
        return next((self._chats[owner] for owner in sorted(runners) if owner in self._chats), None)


def workflows(withheld: Withheld, answer: dict, *, db) -> dict:
    """The Workflows table, or one opened workflow with its steps and runs."""
    rows = answer.get("workflows") or []  # coverage alone lists none
    if not rows:
        return answer
    writers = _WorkflowWriters(withheld, [row["ref"] for row in rows], db=db)
    chats = withheld.chats([*(row["owner"]["id"] for row in rows if row["owner"]),
                            *(run["agent"]["id"] for row in rows for run in row.get("history", ()) if run["agent"])])

    def run(item: dict) -> dict:
        who = item["agent"]
        words = chats.get(who["id"]) if who else None
        return {**_named(item, words, "failed_step"), "agent": _named(who, words, "label")} if words else item

    def workflow(row: dict) -> dict:
        out = _named(row, writers.ref(row["ref"]), "ref")
        if row["owner"] and (words := chats.get(row["owner"]["id"])):
            out = _owner_withheld(out, words)
        if "steps" in row:
            out = {**out, "steps": [writers.step(row["ref"], title) or title for title in row["steps"]]}
        if "history" in row:
            out = {**out, "history": [run(item) for item in row["history"]]}
        return out

    return {**answer, "workflows": [workflow(row) for row in rows]}


def _owner_withheld(row: dict, words: str) -> dict:
    """A workflow whose owner is withheld: its label, and the KPI of its own a verdict can wait on."""
    out = {**row, "owner": _named(row["owner"], words, "label")}
    verdict: dict[str, Any] = row["verdict"] or {}
    kpi = (verdict.get("inputs") or {}).get("kpi")
    if kpi is None:
        return out
    out["verdict"] = {**verdict, "inputs": {**verdict["inputs"], "kpi": words}}
    if "summary" in row:
        out["summary"] = [words if kpi in line else line for line in row["summary"]]
    return out


def lessons(withheld: Withheld, answer: dict, *, documents: DocumentWords) -> dict:
    """The lesson report: its lessons, the file reads it could not match to one, and the files it could not read.

    A lesson is withheld with any chat that owns or reviews it, or with its file. A version no current file
    matches goes by the files it is known from; one with none, and no owner, carries only its id (a UUID) and
    figures. A read of a file is withheld with the chat that read it, or with the file. ``_file_places`` says
    whose a file is, wherever the report names one.
    """
    detail = answer.get("detail")
    listed = [*answer.get("rows", ()), *answer.get("unidentified_reads", ()), *([detail] if detail else ())]
    unread = (answer.get("coverage") or {}).get("unavailable_sources") or []
    references = (detail or {}).get("references", ())
    files = [file for row in listed for file in _row_files(row)] + [*unread, *(item["value"] for item in references)]
    hidden = documents({file["path"] for file in files if file.get("path")})
    withheld.chats([owner for kind, owner in [*(place for row in listed for place in _row_chats(row)),
                                              *(place for file in files for place in _file_places(file))]
                    if kind == "thread"])

    def words_for(files: list[dict], chats: Iterable[tuple[str, str | None]] = ()) -> str | None:
        return next(filter(None, (*(withheld.owner(*place) for place in chats),
                                  *(withheld.owner(*place) for file in files for place in _file_places(file)),
                                  *(hidden.get(file.get("path")) for file in files))), None)

    def lesson(row: dict) -> dict:
        words = words_for(_row_files(row), _row_chats(row))
        if words is None:
            return row
        return {**project_withheld(row, words=words), **{key: row[key] for key in _LESSON_FACTS if key in row},
                "id": row["id"] and words}

    def reference(item: dict) -> dict:
        """One record of a lesson the reader may read, which may name a file it may not: the lesson has moved."""
        words = words_for([item["value"]])
        return item if words is None else {**item, "value": project_withheld(item["value"], words=words)}

    out = dict(answer)
    for part in ("rows", "unidentified_reads"):
        if part in answer:
            out[part] = [lesson(row) for row in answer[part]]
    if detail:
        out["detail"] = lesson({**detail, **({"references": [reference(item) for item in references]} if references else {})})
    if unread:
        out["coverage"] = {**answer["coverage"], "unavailable_sources": [
            _named(item, words_for([item]), "path") for item in unread]}
    return out


def _row_chats(row: dict) -> list[tuple[str, str | None]]:
    """The chats a report row belongs to, whatever its files: a lesson's owners, or the one that read a file."""
    return [("thread", chat) for chat in row.get("owner_ids", (row.get("thread_id"),))]


def _row_files(row: dict) -> list[dict]:
    """The files a report row names: the one it is about, and those a version with no current file is known from."""
    return [row, *row.get("known_files", ())]


def _file_places(file: dict) -> list[tuple[str | None, str | None]]:
    """The chats and projects whose words one file holds, as (kind, id).

    The owner its text or its record names, the scope it was found in, and each chat whose folder it is in: a
    workspace can itself be inside a chat's folder. Its project's own rule is ``documents``' to answer.
    """
    scope = file.get("source_scope") or {}
    return [("thread", file.get("owner_id")), ("thread", (file.get("recorded_source") or {}).get("owner_id")),
            (scope.get("scope"), scope.get("scope_id")),
            *(("thread", chat) for chat in thread_tray_owners(file.get("path") or ""))]
