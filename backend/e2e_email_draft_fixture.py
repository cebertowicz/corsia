"""Disposable email draft fixtures for end-to-end tests."""

from fastapi import APIRouter, HTTPException

router = APIRouter()


@router.post("/closed-email-draft")
def seed_closed_email_draft(body: dict) -> dict:
    """Seed a real email draft for the removal race E2E."""
    from pathlib import Path
    from infra import config
    from tools.action_drafts import create_draft
    from tools.reviewed_drafts import working_root

    workspace = Path(config.WORKSPACE).resolve()
    path = Path(body["path"]).resolve()
    root = working_root(body["thread_id"]).resolve()
    relative = path.relative_to(workspace)
    root.mkdir(parents=True, exist_ok=True)
    attachments = []
    for item in body["attachments"]:
        source = Path(item["path"]).resolve()
        source.relative_to(workspace)
        target = root / source.name
        if source.is_file() and not item.get("unavailable"):
            target.write_bytes(source.read_bytes())
        attachments.append({"name": item["name"], "path": target.name, "size": item["size"]})
    draft = create_draft(body["thread_id"], "email", str(relative), path.read_bytes(), {"attachments": attachments})
    return {"draft_id": draft["draft_id"]}


@router.post("/settle-email-draft")
def settle_email_draft(body: dict) -> dict:
    """Settle a disposable draft through the same state writers used by delivery."""
    from tools.action_drafts import claim_for_send, discard_draft, mark_sent

    draft_id = body["draft_id"]
    if body["state"] == "sent":
        claim_for_send(draft_id)
        mark_sent(draft_id, "e2e-provider-accepted")
    elif body["state"] == "discarded":
        discard_draft(draft_id)
    else:
        raise HTTPException(400, "Unsupported draft state")
    return {"state": body["state"]}
