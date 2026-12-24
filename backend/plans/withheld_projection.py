"""The R14 projection for plan content crossing a project fence."""

from __future__ import annotations

from datetime import datetime
import json
from typing import Any

from infra.local_only import send_needs_hold
from infra.project_fence import (
    ALL, WITHHELD_LOCAL_ONLY, WITHHELD_LOCAL_ONLY_CHAT, fenced_project_ids, read_caller,
)
from llm.locality import cloud_off_project_ids
from plans.current import READ_KEYS

# These keys carry plan vocabulary rather than free-form text. Everything else
# is withheld unless it is an identifier or a timestamp.
_STATES = frozenset({
    "pending", "active", "paused", "review_requested", "accepted", "accepted_with_followup",
    "failed", "closed", "armed", "resolved", "expired", "draft", "raised", "parent_reviewed",
})
_ENUM_VALUES = {
    **{key: _STATES for key in ("state", "prior_state", "new_state", "status")},
    "kind": frozenset({"phase", "track", "task", "paused", "blocked", "waiting", "thread", "project_scope", "workspace_scope", "user", "external", "system", "human_review", "human_decision", "parent_agent"}),
    "owner_kind": frozenset({"thread", "project_scope", "workspace_scope", "user", "external", "system"}),
    "condition": frozenset({"running", "waiting", "blocked", "paused", "ready", "review"}),
    "condition_type": frozenset({"deadline", "dependency", "event", "milestone"}),
    "type": frozenset({"deadline", "dependency", "event", "milestone"}),
    "label_key": frozenset({"working", "needs_you", "needs_agent_input", "waiting", "finished"}),
    "tone_key": frozenset({"active", "human-review", "waiting", "complete", "failed", "closed"}),
    "liveness": frozenset({"idle", "advancing", "waiting", "blocked", "paused"}),
    "assignee": frozenset({"user", "coordinator", "subagent"}),
    "size": frozenset({"XS", "S", "M", "L", "XL", "XXL", "unknown"}),
    "section": frozenset({"current", "recent", "later"}),
    "severity": frozenset({"idle", "moving", "waiting", "blocked"}),
    "spawn_kind": frozenset({"delegated", "claude-code", "codex", "native"}),
}
# A page cursor and the reads a projection offers are built from ids and offsets,
# and the reader needs them verbatim to continue.
_PAGING_KEYS = READ_KEYS | {"cursor", "next_cursor"}


def _timestamp(key: str, value: str) -> bool:
    if not (key.endswith("_at") or key in {"as_of", "at", "deadline", "scheduled_until", "until", "value"}):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def project(value: Any, key: str = "", *, words: str = WITHHELD_LOCAL_ONLY) -> Any:
    """Keep structural facts; unknown string fields are withheld by default, ``words`` in their place."""
    if isinstance(value, dict):
        return {k: project(v, k, words=words) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [project(item, key, words=words) for item in value]
    if isinstance(value, str):
        if (key == "id" or key.endswith(("_id", "_ids")) or key in _PAGING_KEYS
                or value in _ENUM_VALUES.get(key, ()) or _timestamp(key, value)):
            return value
        return words
    return value


def withheld_projects(recipient: str | None, *, db) -> frozenset[str]:
    """The Local only projects whose text is withheld from recipient."""
    return _outside(recipient, frozenset(cloud_off_project_ids(db=db)), db=db)


def _outside(recipient: str | None, local_only: frozenset[str], *, db) -> frozenset[str]:
    """Those of these Local only projects that recipient is fenced from."""
    if not local_only:
        return local_only
    fenced = fenced_project_ids(read_caller(recipient, db=db), db=db)
    return local_only if fenced is ALL else local_only & fenced


def fences_thread(
    db, recipient: str | None, owner: str | None, *, withheld: frozenset[str] | None = None,
) -> bool:
    """Whether the text's current project is Local only and fenced from recipient.

    A caller checking many owners for one recipient passes its ``withheld_projects``. A
    thread's own plan text is never across its fence, so that case reads nothing.
    """
    if owner is None or owner == recipient:
        return False
    row = db.execute("SELECT project_id FROM threads WHERE id=?", (owner,)).fetchone()
    if row is None or row["project_id"] is None:
        return False
    project_id = str(row["project_id"])
    if withheld is None:  # only this project matters, so the reader is looked up only if it is Local only
        withheld = _outside(recipient, frozenset(cloud_off_project_ids(db=db)) & {project_id}, db=db)
    return project_id in withheld


def for_thread(value: Any, *, recipient: str | None, owner: str | None, db) -> Any:
    """Project plan content if its owner is across the recipient's fence."""
    return project(value) if fences_thread(db, recipient, owner) else value


def for_activity(rows: list[dict], *, recipient: str | None, db) -> list[dict]:
    """Activity rows as recipient may read them, in the same order.

    A row is withheld when the project of the chat that asked is, or when that chat is itself
    marked Local only. It keeps its key, kind, age and position, so its reader can still order it.
    """
    projects = withheld_projects(recipient, db=db)
    marked = _marked_rows(rows, recipient, db=db)
    if not projects and not marked:
        return rows
    out = []
    for row in rows:
        source = row["source"]
        if source["project_id"] in projects and source["thread_id"] != recipient:
            row = _withheld_row(row, WITHHELD_LOCAL_ONLY)
        elif row["key"] in marked:
            row = _withheld_row(row, WITHHELD_LOCAL_ONLY_CHAT)
        out.append(row)
    return out


def _marked_rows(rows: list[dict], recipient: str | None, *, db) -> frozenset[str]:
    """The keys of rows whose words come from a chat marked Local only and may not reach recipient.

    A message from such a chat waits for the person when its reader is on a cloud model
    (``send_needs_hold``); its ask's words are withheld from one too. A held message is its sender's,
    which may be a worker under the chat the row names.
    """
    keys = {row["key"]: row["source"]["thread_id"] for row in rows}
    found = db.execute(
        """SELECT ask.key FROM json_each(?) ask
             LEFT JOIN held_replies held
               ON held.id = CASE WHEN ask.key GLOB 'held-reply:*' THEN substr(ask.key, 12) END
             JOIN threads t ON t.id = COALESCE(held.sender_thread_id, ask.value)
            WHERE t.local_only = 1 AND t.id IS NOT ?""",
        (json.dumps(keys), recipient),
    ).fetchall()
    if not found or not _reads_on_cloud(recipient, db=db):
        return frozenset()
    return frozenset(str(row["key"]) for row in found)


def _reads_on_cloud(recipient: str | None, *, db) -> bool:
    """Whether words recipient reads now can reach a cloud model.

    A queued message runs on the model a switch is moving to. A read's answer goes into the turn
    already running, on the current model, and then moves with the chat, so either one decides.
    """
    reader = db.execute("SELECT model, pending_model FROM threads WHERE id=?", (recipient,)).fetchone()
    return reader is None or any(
        send_needs_hold({"local_only": True}, {"model": model}, db=db, emit_hold_event=False)
        for model in {reader["model"], reader["pending_model"] or reader["model"]}
    )


def _withheld_row(row: dict, words: str) -> dict:
    rank = row["rank"] and {**row["rank"], "reason": project(row["rank"]["reason"], words=words)}
    return {**row, "title": project(row["title"], words=words),
            "source": project(row["source"], words=words), "rank": rank}


def dependencies(facts: dict, *, recipient: str | None, plan_owner: str | None, db) -> None:
    """Withhold foreign prerequisite text inside an otherwise visible plan."""
    withheld = withheld_projects(recipient, db=db)
    if fences_thread(db, recipient, plan_owner, withheld=withheld):
        return  # The complete plan is projected at the read boundary.
    for node in facts["nodes"]:
        for cause in node.get("execution", {}).get("causes", []):
            if cause.get("reason_key") not in {"dependency", "dependency_failed"}:
                continue
            reason = cause.get("reason")
            if reason and fences_thread(db, recipient, cause.get("owner_id"), withheld=withheld):
                cause["reason"] = project(reason)
                if node.get("status_reason") == reason:
                    node["status_reason"] = project(reason)
                if node["execution"].get("primary_reason") == reason:
                    node["execution"]["primary_reason"] = project(reason)


def admission_result(result: dict, *, recipient: str, plan_id: str, db) -> None:
    """Project foreign dependency reasons in a mutation's admission result."""
    execution = result.get("admission")
    if not isinstance(execution, dict):
        return
    row = db.execute("SELECT owner_kind,owner_id FROM plans WHERE id=?", (plan_id,)).fetchone()
    owner = row["owner_id"] if row is not None and row["owner_kind"] == "thread" else None
    dependencies({"nodes": [{"execution": execution}]}, recipient=recipient, plan_owner=owner, db=db)


def wake_next(block: dict, *, recipient: str, plan_id: str, db) -> dict:
    """Remove fenced prerequisite reasons from the recipient's next-work block."""
    from plans import admission

    row = db.execute("SELECT owner_kind,owner_id FROM plans WHERE id=?", (plan_id,)).fetchone()
    if row is not None and row["owner_kind"] == "thread" and fences_thread(db, recipient, row["owner_id"]):
        return block  # The wake writer projects the entire source plan.
    for item in block.get("open_tasks", []):
        node_id = item.get("id")
        if not node_id or not item.get("wait"):
            continue
        execution = admission.project(node_id, db=db)
        for cause in execution.get("causes", []):
            if (cause.get("reason_key") in {"dependency", "dependency_failed"}
                    and cause.get("reason") == execution.get("primary_reason")
                    and fences_thread(db, recipient, cause.get("owner_id"))):
                item["wait"] = project(item["wait"])
                break
    return block


def notice(summary: str, details: dict, *, parent_plan_id: str, db) -> tuple[str, dict]:
    """Project a worker notice at its receiving parent's boundary."""
    parent = db.execute("SELECT owner_kind,owner_id FROM plans WHERE id=?", (parent_plan_id,)).fetchone()
    worker = details.get("worker_thread_id")
    if parent is None or parent["owner_kind"] != "thread" or not worker:
        return summary, details
    if fences_thread(db, str(parent["owner_id"]), worker):
        return project(summary), project(details)
    return summary, details


def for_plan(value: Any, *, recipient: str | None, plan_id: str | None, db, node_id: str | None = None) -> Any:
    """Project content from a plan for its wake recipient."""
    if node_id is not None:
        node = db.execute("SELECT plan_id FROM plan_nodes WHERE id=?", (node_id,)).fetchone()
        if node is not None:
            plan_id = node["plan_id"]
    if plan_id is None:
        return value
    row = db.execute("SELECT owner_kind,owner_id FROM plans WHERE id=?", (plan_id,)).fetchone()
    if row is None or row["owner_kind"] != "thread":
        return value
    return for_thread(value, recipient=recipient, owner=row["owner_id"], db=db)


def wake_content(content: str, *, recipient: str, plan_id: str, db) -> str:
    """Project a wake's prose and structured JSON tail, retaining actionable IDs."""
    row = db.execute("SELECT owner_kind,owner_id FROM plans WHERE id=?", (plan_id,)).fetchone()
    if row is None or row["owner_kind"] != "thread" or not fences_thread(db, recipient, row["owner_id"]):
        return content
    lines = content.splitlines()
    try:
        tail = json.loads(lines[-1])
    except (IndexError, ValueError):
        return project(content)
    if not isinstance(tail, dict):
        return project(content)
    return f"{project('text')}\n{json.dumps(project(tail), sort_keys=True)}"
