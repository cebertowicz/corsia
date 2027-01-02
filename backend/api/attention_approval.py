"""Prepare document approval copies before clearing attention."""

from infra.database import get_db
from plans import public
from registry import attention


def clear_with_approval(artifact_id: str, body, woken: list[str], by_person: bool):
    prepared = None
    if body.outcome == "answer" and body.verdict in {"approved", "approved_with_changes"}:
        db = get_db()
        try:
            prepared = public.prepare_bar_approval(artifact_id, body.doc_sha256, db=db)
        finally:
            db.close()
    try:
        return attention.clear_attention(
            artifact_id, outcome=body.outcome, condition=body.condition,
            reason=body.reason, verdict=body.verdict, note=body.note,
            hold_ids=body.hold_ids, require_hold_ids=True, drives=woken,
            by_person=by_person, approved_version=prepared,
        )
    except Exception:
        if prepared is not None:
            prepared.discard()
        raise
