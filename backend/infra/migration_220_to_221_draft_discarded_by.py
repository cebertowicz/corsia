"""Schema 220 -> 221: who closed a discarded draft.

``action_drafts.state`` stays the one lifecycle fact; ``discarded_by`` only says
whether the person's Don't send or an agent's withdrawal closed a ``discarded``
draft. Every row already discarded was closed by the person: the agent verb did
not exist when it was written.

``ADD COLUMN`` only, never a rename-rebuild: ``activity_draft_acknowledgements``
has a foreign key to ``action_drafts``, which a rebuild would break.
"""

from __future__ import annotations

from infra.action_drafts_schema import ACTION_DRAFTS_DISCARDED_BY_COLUMN_SQL


def migrate_220_to_221(db) -> None:
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "action_drafts" not in tables:
        return
    columns = {row[1] for row in db.execute("PRAGMA table_info(action_drafts)")}
    if "discarded_by" not in columns:
        db.execute(ACTION_DRAFTS_DISCARDED_BY_COLUMN_SQL)
    # Only rows with no closer yet, so a re-run never turns an agent's withdrawal into the person's.
    db.execute("UPDATE action_drafts SET discarded_by='person' WHERE state='discarded' AND discarded_by IS NULL")
