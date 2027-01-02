"""Validate and project a person step's linked instructions document."""
from __future__ import annotations

import json

from plans import node_states, person_comment_task, service

PROVENANCE = "plans.person_step_instructions"


def artifact_id(params: dict, actor, *, db) -> str | None:
    """Return the owned document requested at creation, or refuse its bad shape."""
    value = params.get("instructions_artifact_id")
    if value is None:
        return None
    if params.get("kind", "task") != "task" or params.get("assignee") != "user":
        raise service.PlanInputError(
            "instructions_artifact_id is only valid for an assignee: user task"
        )
    if not isinstance(value, str) or not value.strip():
        raise service.PlanInputError("instructions_artifact_id must name a registered document")
    artifact_id = value.strip()
    identity = db.execute(
        "SELECT type,state FROM artifact_identities WHERE id=?", (artifact_id,)
    ).fetchone()
    if identity is None or identity["state"] != "active":
        raise service.PlanInputError(
            f"instructions_artifact_id {artifact_id!r} names no registered document"
        )
    if identity["type"] != "document":
        raise service.PlanInputError(
            f"instructions_artifact_id must name a registered document, not {identity['type']!r}"
        )
    from plans import artifact_links

    _known, owner = artifact_links.identity_owner(artifact_id, db=db)
    if actor.kind != "thread" or owner != actor.thread_id:
        raise service.PlanInputError(
            "instructions_artifact_id must name a document this thread owns"
        )
    return artifact_id


def link_requested(node_id: str, params: dict, actor, *, db) -> None:
    """Validate and link the optional instructions document after node creation."""
    requested_id = artifact_id(params, actor, db=db)
    if requested_id is None:
        return
    from plans import artifact_links

    artifact_links.link(
        node_id, requested_id, "input", actor_id=actor.thread_id,
        provenance=PROVENANCE, db=db,
    )


def _bar_steps_from(*, comment_task: bool = False) -> str:
    """Open person steps that take a document as input; the newest link's step owns its bar.

    The document's own comment task is no such step: it is linked whenever an agent replies, so
    it would take the document and its Done from the step the person is on. ``comment_task`` reads
    that task instead.
    """
    return f"""FROM plan_node_artifact_links l
             CROSS JOIN plan_nodes n ON n.id=l.node_id
             CROSS JOIN plans p ON p.id=n.plan_id
             LEFT JOIN threads t ON t.id=p.owner_id
            WHERE l.role='input' AND n.kind='task' AND n.assignee='user'
              AND l.provenance{'=' if comment_task else '<>'}'{person_comment_task.PROVENANCE}'
              AND {node_states.open_sql('n')}"""


_BAR_ORDER = "l.created_at DESC, l.node_id DESC"


def for_nodes(db, node_ids) -> dict[str, str]:
    """Each person step among ``node_ids`` whose instructions document's bar settles that step.

    A document whose bar belongs to another step (see ``read_for_artifact``) is left out, so a
    row never opens a Done that settles a different task.
    """
    ids = [str(node_id) for node_id in node_ids]
    if not ids:
        return {}
    rows = db.execute(
        f"""SELECT node_id, artifact_id FROM (
            SELECT l.node_id, l.artifact_id, l.provenance,
                   row_number() OVER (PARTITION BY l.artifact_id ORDER BY {_BAR_ORDER}) AS rn
              {_bar_steps_from()}
               AND l.artifact_id IN (SELECT artifact_id FROM plan_node_artifact_links
                    WHERE provenance=? AND role='input' AND node_id IN (SELECT value FROM json_each(?))))
            WHERE rn=1 AND provenance=? AND node_id IN (SELECT value FROM json_each(?))""",
        (PROVENANCE, json.dumps(ids), PROVENANCE, json.dumps(ids)),
    ).fetchall()
    return {str(row["node_id"]): str(row["artifact_id"]) for row in rows}


def read_for_artifact(artifact_id: str, *, db, comment_task: bool = False) -> dict | None:
    """The one open person step whose input is this document, or with ``comment_task`` its comment task."""
    row = db.execute(
        f"""SELECT n.id,n.title,n.revision,n.plan_id,p.owner_id,t.title AS owner_title
             {_bar_steps_from(comment_task=comment_task)} AND l.artifact_id=?
            ORDER BY {_BAR_ORDER} LIMIT 1""",
        (artifact_id,),
    ).fetchone()
    if row is None:
        return None
    from plans.workflow_fields import reader_titles

    return {
        "node_id": row["id"], "node_title": reader_titles(db, [row["id"]]).get(row["id"], row["title"]),
        "node_revision": row["revision"],
        "plan_id": row["plan_id"], "owner_thread_id": row["owner_id"],
        "owner_name": row["owner_title"] or "An agent",
    }
