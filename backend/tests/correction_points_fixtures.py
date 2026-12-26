"""Corrections from each kind of source, their notes and their records, for the tests of listed points."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.correction_learning import OUTCOME_EVENT, TRIAGE_EVENT
from core.correction_point_facts import point_key
from core.correction_points import correction_counts, correction_list
from core.measurement_scope import validate_scope
from infra.outcome_events import record_outcome_event
from infra.passive_changes import append_change
from infra.platform_paths import WorkspaceSelection
from registry import models as registry_models

PERSON = "person"
AT = "2026-10-01T09:00:00Z"
WRONG = "It took the price from the older list."


def use_workspace(monkeypatch, root: Path) -> None:
    """Select ``root`` as the workspace the way startup does, so stored project references resolve in it."""
    monkeypatch.setattr("infra.config.WORKSPACE", root.resolve())
    monkeypatch.setattr("infra.config.WORKSPACE_SELECTION", WorkspaceSelection("points-workspace", root.resolve(), "Tests"))


def add_project(db, project: str, *, local_only: bool = False) -> None:
    db.execute(
        "INSERT INTO projects (id,name,path,created_at,updated_at) VALUES (?,?,?,'t','t')",
        (project, project, f"workspace://points-workspace/projects/{project}"),
    )
    if local_only:
        db.execute(
            "INSERT INTO project_inference_policies (project_id,cloud_models_off) VALUES (?,1)", (project,),
        )


def add_thread(db, thread: str, *, user: str = PERSON, project: str | None = None, parent: str | None = None,
               local_only: bool = False, cut: int | None = None) -> None:
    db.execute(
        "INSERT INTO threads (id,user_id,title,project_id,parent_thread_id,local_only,local_only_cut_seq,created_at,"
        "updated_at,agent_enabled,agent_status,agent_responsibility) VALUES (?,?,?,?,?,?,?,?,?,1,'active','Letters')",
        (thread, user, f"{thread} title", project, parent, int(local_only), cut, AT, AT),
    )


def _recorded(db, subject: str, thread: str, at: str, *, asked: bool, label: str = "correction") -> str:
    """The classifier's fact on one source and, when an agent was asked, its note."""
    record_outcome_event(
        db, dedupe_key=f"correction:{subject}", event_name="measurement.correction", source="corsia",
        provenance="agent_recorded", ts=at, subject_key=subject, agent_thread_id=thread, attributes={"label": label},
    )
    if asked:
        note(db, subject, thread, at)
    return subject


def note(db, subject: str, thread: str, at: str) -> None:
    append_change(
        db, object_kind="thread_context", object_id=thread, change_kind="updated", summary="Correction recorded",
        details={"kind": "correction_note", "correction_subject": subject}, created_at=at,
    )


def add_message(db, message: str, thread: str, at: str = AT) -> None:
    db.execute("INSERT INTO messages (id,thread_id,role,content,created_at) VALUES (?,?,'user','x',?)", (message, thread, at))


def message(db, name: str, thread: str, at: str = AT, *, asked: bool = True, label: str = "correction") -> str:
    add_message(db, name, thread, at)
    return _recorded(db, f"message:{name}", thread, at, asked=asked, label=label)


def chat_comment(db, name: str, thread: str, at: str = AT) -> str:
    add_message(db, f"sent-{name}", thread, at)
    db.execute(
        "INSERT INTO chat_comments (thread_id,target_message_id,user_message_id,cid,created_at) VALUES (?,'reply',?,?,?)",
        (thread, f"sent-{name}", name, at),
    )
    return _recorded(db, f"chat-comment:{name}:sent-{name}", thread, at, asked=True)


def document(db, owner: str, path: Path, *, title: str = "Supplier letter") -> str:
    """Register a document, or register it again, which revives one whose file came back."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Dear supplier")
    return str(registry_models.register_artifact(
        integration="workspace", type="document", external_id=str(path), parent_thread_id=owner, title=title,
        path=str(path), retention="durable", db=db,
    )["id"])


def doc_comment(db, name: str, thread: str, artifact: str, at: str = AT) -> str:
    db.execute(
        "INSERT INTO doc_comments (id,artifact_id,author,body,created_at,updated_at) VALUES (?,?,'Person','x',?,?)",
        (name, artifact, at, at),
    )
    return _recorded(db, f"doc-comment:{name}", thread, at, asked=True)


def decision_answer(db, name: str, thread: str, at: str = AT) -> str:
    db.execute(
        "INSERT INTO artifact_identities (id,integration,type,external_id,title,metadata,created_at,updated_at) "
        "VALUES (?,'local','plan-decision',?,'Which supplier',?,?,?)",
        (f"identity-{name}", name, _answered(1, at), at, at),
    )
    return _recorded(db, f"plan-decision-answer:{name}:1", thread, at, asked=True)


def answer_again(db, name: str, at: str) -> None:
    db.execute("UPDATE artifact_identities SET metadata=? WHERE external_id=?", (_answered(2, at), name))


def _answered(revision: int, at: str) -> str:
    return json.dumps({"plan_decision": {"revision": revision, "answered_at": at}})


def _record(db, event: str, subject: str, point: int, attributes: dict[str, Any]) -> None:
    result = record_outcome_event(
        db, dedupe_key=point_key(event, subject, point), event_name=event, source="agent", provenance="agent_recorded",
        ts=AT, subject_key=subject, agent_thread_id="recorder", attributes=attributes,
    )
    assert result.inserted and not result.dropped_keys


def sort(db, subject: str, point: int = 1, *, tier: str = "miss", went_wrong: str | None = WRONG, about=()) -> None:
    said = {} if tier == "not_correction" else {"went_wrong": went_wrong, "about": list(about)}
    _record(db, TRIAGE_EVENT, subject, point, {"tier": tier, "point": point, **{k: v for k, v in said.items() if v is not None}})


def sort_before_points(db, subject: str, tier: str = "miss") -> None:
    _record(db, TRIAGE_EVENT, subject, 1, {"tier": tier})


def close(db, subject: str, point: int = 1, **attributes) -> None:
    _record(db, OUTCOME_EVENT, subject, point, {"outcome": "fixed", "point": point, **attributes})


def counts(db, *, user: str = PERSON, project: str = "all", agent: str | None = None) -> dict[str, Any]:
    return correction_counts(db, user, validate_scope(db, user, project, agent))


def listed(db, name: str, *, user: str = PERSON, project: str = "all", agent: str | None = None,
           limit: int = 200, offset: int = 0) -> dict[str, Any]:
    return correction_list(db, user, validate_scope(db, user, project, agent), name, limit=limit, offset=offset)


def subjects(db, name: str, **where) -> list[str]:
    return [item["subject_key"] for item in listed(db, name, **where)["items"]]
