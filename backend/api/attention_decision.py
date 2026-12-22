"""A signed-in person's read of one raised decision, by its id.

The Needs-you queue (``api.attention``) is ranked, cut to a cap, and leaves out
a decision whose plan or item is paused, though that decision stays answerable.
So whether one named decision still waits is read here, from the decision's own
record, and never taken from the queue's membership. The row is the one the
queue would carry, built by the same code; rows read are bounded by the one id.
"""

import json

from fastapi import APIRouter, Depends

from infra.auth import may_access_artifact, require_user
from infra.database import get_db
from infra.db_async import run_read
from plans import public
from registry import artifact_record as AR

router = APIRouter()


def decision_for(decision_id: str, user_id: str, *, db) -> dict | None:
    """The queue's row for this decision if it waits on this person, else None.

    The same rules as the queue's rows: raised, owned by a thread the person may
    reach (an ownerless identity is refused, as in ``_authorized_raised``),
    answerable, and under a plan Activity shows them. Rank, the response cut and
    a pause are not applied. Every reason for None answers alike, so nothing
    about a decision the person may not see is disclosed.
    """
    row = public.decision_identity_row(db, decision_id)
    if row is None:
        return None
    try:
        metadata = json.loads(row['metadata'] or '{}')
    except (ValueError, TypeError):
        return None
    if not isinstance(metadata, dict) or metadata.get('attention_state') != 'raised':
        return None
    identity = {'integration': 'local', 'type': public.DECISION_TYPE, 'external_id': decision_id}
    record = AR.register_or_resolve(identity, db=db)
    if record.owner_thread is None or not may_access_artifact(record.owner_thread, user_id, db=db):
        return None
    annotated = public.annotate_attention([{'identity': identity, 'external_id': decision_id}], db=db)
    item = annotated[0]
    if item['renderer'] != 'decision':
        return None
    plan_id = item['detail']['plan_id']
    visible, _ = public.activity_visible_plan_ids_and_paused(
        [plan_id], actor=public.PlanActor(None, user_id, None, kind='user'), db=db,
    )
    if plan_id not in visible:
        return None
    return {key: item[key] for key in ('external_id', 'renderer', 'detail')}


@router.get('/decisions/{decision_id}')
async def get_decision(decision_id: str, user: dict = Depends(require_user)):
    """One waiting decision as its queue row, or null when it does not wait on the caller."""
    def read():
        db = get_db()
        try:
            return decision_for(decision_id, user['id'], db=db)
        finally:
            db.close()
    return await run_read(read)
