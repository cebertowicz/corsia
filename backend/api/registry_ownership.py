"""A2.5 explicit artifact ownership transfer/release endpoints.

Split out from ``api/registry.py`` so the generic register/resolve/pane surface
stays inside its code-health budget. The generic ``POST /register`` is
owner-preserving; these endpoints are the audited rescue/handoff/release path.
Authority is checked against the SOURCE scope (current owner when present, else
explicit triage, else the latest release event's old owner) — passive
subscribers never define transfer authority.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from infra import config
from infra.auth import authenticate, may_access_artifact, require_human_user
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db
from infra.queries import get_thread_for_user
from registry import models, service
from registry.document_ownership_change import (
    AGENT_CHOICE_REFUSAL as AGENT_CHOICE_REFUSAL,
    PERSON_OR_AGENT_CHOICE_REFUSAL as PERSON_OR_AGENT_CHOICE_REFUSAL,
    OwnershipBody,
    apply_change as _apply_change,
    emit_ownership_events,
    refusal_for as _refusal_for,
)
from registry.ownership_authority import (
    can_rehome,
    can_release,
    rehome_source_thread_id,
    thread_is_wakeable,
)
from registry.instruction_owners import check_owner_change, owner_agents_at

router = APIRouter(prefix="/api")


class RehomeBody(BaseModel):
    integration: str
    type: str
    external_id: str
    new_owner_thread_id: str
    actor_thread_id: str
    authority: str
    reason: str
    source_path: str = "api:/api/artifacts/rehome"
    causal_event_id: str | None = None
    metadata: dict | None = None


class ReleaseBody(BaseModel):
    integration: str
    type: str
    external_id: str
    actor_thread_id: str
    authority: str
    reason: str
    source_path: str = "api:/api/artifacts/release"
    triage_thread_id: str | None = None
    causal_event_id: str | None = None
    metadata: dict | None = None


@router.post("/artifacts/rehome")
async def rehome_artifact(token: str, body: RehomeBody):
    """Explicitly transfer artifact ownership; generic register never does."""
    user = authenticate(token)
    if not user:
        raise HTTPException(401)
    if not (body.integration.strip() and body.type.strip() and body.external_id.strip()):
        raise HTTPException(400, "integration, type and external_id are required")
    if not body.reason.strip():
        raise HTTPException(400, "reason is required")

    def _rehome() -> tuple[str, dict | None]:
        # Judged before the write transaction: a standards file's workflow is resolved from disk.
        judged = models.routing_registrations(body.integration, body.type, body.external_id, db=get_db())
        check = check_owner_change(
            (judged.get("identity") or {}).get("path"), body.new_owner_thread_id, workspace=config.WORKSPACE, db=get_db())
        with write_transaction(None, scope="api_rehome_artifact") as db:
            routing = models.routing_registrations(
                body.integration, body.type, body.external_id, db=db
            )
            owner = routing.get("owner")
            if owner is None and routing.get("identity") is None:
                return "not_found", None
            current_owner = owner["parent_thread_id"] if owner else None
            source_thread_id = rehome_source_thread_id(routing, db)
            source_thread_row = (
                get_thread_for_user(source_thread_id, user["id"], db=db)
                if source_thread_id else None
            )
            target_thread_row = get_thread_for_user(
                body.new_owner_thread_id, user["id"], db=db
            )
            actor_thread_row = get_thread_for_user(
                body.actor_thread_id, user["id"], db=db
            )
            if (actor_thread_row is None
                    or not thread_is_wakeable(target_thread_row)
                    or (source_thread_id and source_thread_row is None)):
                return "not_found", None
            if not can_rehome(
                authority=body.authority,
                actor_thread_id=body.actor_thread_id,
                current_owner_thread_id=current_owner,
                source_thread_row=source_thread_row,
                target_thread_row=target_thread_row,
                db=db,
            ):
                return "forbidden", {
                    "current_owner_thread_id": current_owner,
                    "requested_owner_thread_id": body.new_owner_thread_id,
                }
            if check.refusal:
                return "refused", check.refusal
            return "ok", models.rehome_artifact(
                integration=body.integration,
                type=body.type,
                external_id=body.external_id,
                new_owner_thread_id=body.new_owner_thread_id,
                actor_thread_id=body.actor_thread_id,
                authority=body.authority,
                reason=body.reason,
                source_path=body.source_path,
                causal_event_id=body.causal_event_id,
                metadata=body.metadata,
                db=db,
            )

    status, result = await run_in_db(_rehome)
    if status == "not_found":
        raise HTTPException(404, "Artifact or thread not found")
    if status == "forbidden":
        raise HTTPException(403, result or "Re-home authority denied")
    if status == "refused":
        raise HTTPException(409, result)
    assert result is not None
    service.notify_changed(result["artifact"])
    return result


@router.post("/artifacts/release")
async def release_artifact(token: str, body: ReleaseBody):
    """Explicitly clear artifact ownership; no implicit workspace fallback."""
    user = authenticate(token)
    if not user:
        raise HTTPException(401)
    if not (body.integration.strip() and body.type.strip() and body.external_id.strip()):
        raise HTTPException(400, "integration, type and external_id are required")
    if not body.reason.strip():
        raise HTTPException(400, "reason is required")

    def _release() -> tuple[str, dict | None]:
        with write_transaction(None, scope="api_release_artifact") as db:
            routing = models.routing_registrations(
                body.integration, body.type, body.external_id, db=db
            )
            owner = routing.get("owner")
            if owner is None:
                return "not_found", None
            current_owner = owner["parent_thread_id"]
            source_thread_row = get_thread_for_user(current_owner, user["id"], db=db)
            actor_thread_row = get_thread_for_user(
                body.actor_thread_id, user["id"], db=db
            )
            triage_thread_row = (
                get_thread_for_user(body.triage_thread_id, user["id"], db=db)
                if body.triage_thread_id else None
            )
            if source_thread_row is None or actor_thread_row is None:
                return "not_found", None
            if body.triage_thread_id and not thread_is_wakeable(triage_thread_row):
                return "not_found", None
            if not can_release(
                authority=body.authority,
                actor_thread_id=body.actor_thread_id,
                current_owner_thread_id=current_owner,
                source_thread_row=source_thread_row,
                triage_thread_row=triage_thread_row,
                db=db,
            ):
                return "forbidden", {
                    "current_owner_thread_id": current_owner,
                    "triage_thread_id": body.triage_thread_id,
                }
            return "ok", models.release_artifact(
                integration=body.integration,
                type=body.type,
                external_id=body.external_id,
                actor_thread_id=body.actor_thread_id,
                authority=body.authority,
                reason=body.reason,
                source_path=body.source_path,
                triage_thread_id=body.triage_thread_id,
                causal_event_id=body.causal_event_id,
                metadata=body.metadata,
                db=db,
            )

    status, result = await run_in_db(_release)
    if status == "not_found":
        raise HTTPException(404, "Artifact or thread not found")
    if status == "forbidden":
        raise HTTPException(403, result or "Release authority denied")
    assert result is not None
    service.notify_changed(body.model_dump())
    return result


NOT_FOUND_REFUSAL = "Couldn’t find this document. Reload the page to see where it is."


def _view_of(db, artifact: dict, user: dict, multi_person: bool, owner_agents):
    """The one derivation of a document's ownership view, for the read and for every answer to a change."""
    from registry.document_supervisor import ownership

    return ownership(db, artifact, user_id=user["id"], workspace=config.WORKSPACE, multi_person=multi_person,
                     owner_agents=owner_agents)


def _read_ownership(artifact_id: str, user: dict):
    """The document's ownership view as it is now, or None when it reads as missing (same rule as the change)."""
    from registry.document_supervisor import is_multi_person

    seen = models.get_artifact(artifact_id, db=get_db()) or {}
    owner_agents = owner_agents_at(seen.get("path"), workspace=config.WORKSPACE, db=get_db())
    db = get_db()
    artifact = models.get_artifact(artifact_id, db=db)
    if (
        artifact is None
        or models.identity_state(artifact_id, db=db) != "active"
        or not may_access_artifact(artifact.get("parent_thread_id"), user["id"], db=db)
    ):
        return None
    return _view_of(db, artifact, user, is_multi_person(db), owner_agents)


def _change_ownership(artifact_id: str, body: OwnershipBody, user: dict):
    """Returns ``(refusal, None)`` or ``(None, (changed artifact, ownership view, events))``.

    A refusal of a document the person can see carries its current ownership view as a third item, so the
    picker can show what may be picked now instead of the list that led to the refusal.
    """
    from registry.document_supervisor import is_multi_person
    from registry.shared_principals import artifact_owner

    # Both read before the write transaction. The person may own any document, so only an agent pick is judged.
    seen = models.get_artifact(artifact_id, db=get_db()) or {}
    owner_agents = owner_agents_at(seen.get("path"), workspace=config.WORKSPACE, db=get_db())
    check = None if body.owner in (None, "user") else check_owner_change(
        seen.get("path"), body.owner, workspace=config.WORKSPACE, db=get_db(), to_person=True)
    with write_transaction(None, scope="api_document_ownership") as db:
        artifact = models.get_artifact(artifact_id, db=db)
        # Someone else's document, or an archived or deleted one, reads as missing, the same answer an unknown id gets.
        if (
            artifact is None
            or models.identity_state(artifact_id, db=db) != "active"
            or not may_access_artifact(artifact.get("parent_thread_id"), user["id"], db=db)
        ):
            return (404, NOT_FOUND_REFUSAL), None
        current = artifact_owner(artifact_id, db=db)
        multi_person = is_multi_person(db)
        view = _view_of(db, artifact, user, multi_person, owner_agents)
        refusal = _refusal_for(body, current, multi_person, {choice["id"] for choice in view["choices"]})
        if refusal is None and check is not None and body.owner != current:
            if check.moved(artifact.get("path")):
                return (404, NOT_FOUND_REFUSAL), None
            refusal = (409, check.refusal) if check.refusal else None
        if refusal:
            return (*refusal, view), None
        changed, events, _rehome = _apply_change(db, artifact, body, current, owner_user_id=user["id"])
        return None, (changed, _view_of(db, changed, user, multi_person, owner_agents), events)


@router.get("/artifacts/{artifact_id}/ownership")
async def read_document_ownership(artifact_id: str, user: dict = Depends(require_human_user)):
    """The document's ownership as the server sees it now, so a picker never offers a pick the server will refuse."""
    view = await run_in_db(lambda: _read_ownership(artifact_id, user))
    if view is None:
        raise HTTPException(404, NOT_FOUND_REFUSAL)
    return {"ownership": view}


@router.put("/artifacts/{artifact_id}/ownership")
async def change_document_ownership(artifact_id: str, body: OwnershipBody, user: dict = Depends(require_human_user)):
    """The signed-in person changes a document's owner or supervisor."""
    refusal, result = await run_in_db(lambda: _change_ownership(artifact_id, body, user))
    if refusal:
        status, detail, *view = refusal
        if view:
            return JSONResponse(status_code=status, content={"detail": detail, "ownership": view[0]})
        raise HTTPException(status, detail)
    assert result is not None
    changed, view, events = result
    service.notify_changed(changed)
    await asyncio.to_thread(emit_ownership_events, events, user["id"])
    return {"ownership": view}
