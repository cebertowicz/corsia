"""Read a document or image review bar for Activity."""
from doceditor import review_bar
from infra.database import get_db
from plans import public
from registry import artifact_record as AR


def _review_bar(artifact_id: str, user_id: str, *, db=None, row=None) -> dict | None:
    """The review bar's read for a document or image, or None for any other type."""
    from doceditor.person_comment_projection import comment_task_attention

    own_db = db is None
    db = db or get_db()
    try:
        if row is None:
            row = AR.identity_row_for(artifact_id, db=db)
        if row is None or row['type'] not in public.ASKABLE_TYPES:
            return None
        person_step = public.person_step_instructions(str(row['id']), db=db)
        comment_task = public.person_step_instructions(str(row['id']), db=db, comment_task=True)
        if comment_task is not None:
            comment_task['comment_attention'] = comment_task_attention(db, str(row['id']), user_id)
        return {
            'artifact_id': artifact_id, 'artifact_type': row['type'],
            **review_bar.round_state(db, str(row['id'])),
            **({'person_step': person_step} if person_step is not None else {}),
            **({'comment_task': comment_task} if comment_task is not None else {}),
        }
    finally:
        if own_db:
            db.close()
