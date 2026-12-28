"""Leave a document comment thread through the agent tool."""

import json

from doceditor import comment_recipients, comments as store, live_events
from doceditor.comment_action_errors import CommentActionError
from doceditor.comment_visibility import as_shown
from infra.auth import may_access_artifact
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db
from infra.write_effects import after_commit
from registry import models as registry_models


async def leave_comment_thread(
    comment_id: str, actor_thread_id: str, user_id: str, *, reader: dict | None = None,
) -> str:
    def _leave():
        db = get_db()
        try:
            with write_transaction(db, scope="leave_comment_thread") as connection:
                comment = store.get_comment(comment_id, db=connection)
                art = registry_models.get_artifact(comment["artifact_id"], db=connection) if comment else None
                if art is None or not may_access_artifact(art["parent_thread_id"], user_id, db=connection):
                    return None
                as_shown(connection, comment, actor_thread_id, reader=reader)
                comment_recipients.leave(connection, comment, actor_thread_id)
                root = comment_recipients.root_id(comment)
                after_commit(connection, lambda: live_events.emit("comment_thread_left", comment_id=root))
                return root
        finally:
            db.close()

    try:
        root = await run_in_db(_leave)
    except (CommentActionError, ValueError) as exc:
        return f"Error: {exc}"
    return json.dumps({"left": True, "comment_id": root}, sort_keys=True) if root else "Error: Comment not found"
