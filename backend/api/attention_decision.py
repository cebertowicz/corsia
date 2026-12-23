"""A signed-in person's read of one raised decision, by its id.

The Needs-you queue (``api.attention``) is ranked, cut to a cap, and leaves out
a decision whose plan or item is paused, though that decision stays answerable.
So whether one named decision still waits is read here, from the decision's own
record, and never taken from the queue's membership. The row is the one the
queue would carry, built by the same code; rows read are bounded by the one id.
"""

from fastapi import APIRouter, Depends

from infra.auth import require_user
from infra.database import get_db
from infra.db_async import run_read
from plans import public

router = APIRouter()


def decision_for(decision_id: str, user_id: str, *, db) -> dict | None:
    """The queue's row for this decision if this person may answer it now, else None.

    The gate is the one a person's answer passes (``public.resolve_decision``,
    then raised), so a decision reads exactly when it can be answered: never
    wider, never narrower. It reads the one decision, its plan, its owner's
    thread and its source task, whatever else the person owns. Rank, the
    response cut and a pause are not applied. Every reason for None answers
    alike, so nothing about a decision the person may not see is disclosed.
    """
    actor = public.PlanActor(None, user_id, None, kind='user')
    try:
        _plan, decision, _source, _actor = public.resolve_decision(db, decision_id, actor)
    except (PermissionError, public.PlanError):
        return None
    if decision['state'] != 'raised':
        return None
    identity = {'integration': 'local', 'type': public.DECISION_TYPE, 'external_id': decision['id']}
    item = public.annotate_attention([{'identity': identity, 'external_id': decision['id']}], db=db)[0]
    if item['renderer'] != 'decision':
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
