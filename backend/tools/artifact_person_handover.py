"""Give a document to the signed-in person through the ownership policy."""

from infra import config, write_effects
from registry import models
from registry.document_ownership_change import OwnershipBody, apply_change, emit_ownership_events
from registry.shared_principals import UI_PRINCIPAL, acting_owner, artifact_owner, document_project, scope_conductor


PROJECT_DOCUMENT_REFUSAL = "Project documents stay with the project's conductor; it edits them directly."
NOT_THE_OWNER = "Ask the document's owner or their worker to give it to the person."
NO_PATH = "Only documents with a path can be given to the person."


def handover_to_person(
    db, routing, actor_thread_id: str, *, reason: str, causal_event_id: str | None, metadata: dict | None,
    owners: tuple[str, ...] | None = None, unchosen: str | None = None,
):
    """Inside the write transaction. ``owners`` and ``unchosen`` were judged before it (a standards
    file's workflow is read from disk): the file's allowed agents, and the refusal for a shared
    instruction file whose holder is not one of them.
    """
    identity = routing.get("identity")
    if identity is None or identity.get("state") != "active":
        return "not_found", None
    artifact = models.get_artifact(identity["id"], db=db)
    if artifact is None:
        return "not_found", None
    if not artifact.get("path") or artifact.get("type") != "document":
        return "person_error", NO_PATH
    current = artifact_owner(identity["id"], db=db)
    if unchosen and current is not None and current != UI_PRINCIPAL and current not in (owners or ()):
        return "person_error", unchosen
    if current is None or current.startswith("project:"):
        # A project's own document, or an unowned one. Only the project's conductor, or a worker acting for it,
        # hands a project-owned document over; nobody hands over an unowned one.
        _, project_id = document_project(artifact["path"], workspace=config.WORKSPACE, db=db)
        conductor = scope_conductor(project_id, db=db) if project_id is not None and current is not None else None
        if conductor is None or current != f"project:{project_id}" or acting_owner(actor_thread_id, False, db=db) != conductor:
            return "person_error", PROJECT_DOCUMENT_REFUSAL if project_id is not None or current is not None else NOT_THE_OWNER
    elif current == UI_PRINCIPAL or not (
        actor_thread_id == current or acting_owner(actor_thread_id, False, db=db) == current
    ):
        return "person_error", NOT_THE_OWNER
    body = OwnershipBody(owner="user")
    actor = db.execute("SELECT user_id FROM threads WHERE id=?", (actor_thread_id,)).fetchone()
    changed, events, rehome = apply_change(
        db, artifact, body, current, owner_user_id=actor["user_id"] if actor else None,
        actor_thread_id=actor_thread_id, authority="agent-handover-to-person",
        reason=reason, source_path="tool:artifact_rehome", causal_event_id=causal_event_id, metadata=metadata,
    )
    assert rehome is not None
    user_id = actor["user_id"] if actor else None
    write_effects.after_commit(db, lambda: emit_ownership_events(events, user_id))
    rehome["artifact"] = changed
    return "ok", rehome
