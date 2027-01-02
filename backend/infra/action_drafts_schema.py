"""Drafts of outbound actions (email, calendar invites, texts) awaiting the person's reply.

``recorded_revision`` and ``recorded_at`` are written only by ``tools.action_drafts``.
While a draft is ``open``, ``recorded_revision`` is the version the agent last saved; the
action gate compares the document's current bytes and the person's newest message against
it, never against a file timestamp. A send claims the row in one statement, recording the
hash of the bytes that go out, so after a send the record names what actually went out.

``state`` is the one lifecycle fact; ``discarded_by`` only says who closed a
``discarded`` draft, and is NULL while the draft is not discarded.
"""

from __future__ import annotations

ACTION_DRAFTS_PATH_INDEX_SQL = "CREATE INDEX IF NOT EXISTS idx_action_drafts_kind_path ON action_drafts(kind, path)"

#: Added by migration 220 -> 221 with ``ALTER TABLE``, never by a table rebuild:
#: ``activity_draft_acknowledgements`` has a foreign key to ``action_drafts``.
ACTION_DRAFTS_DISCARDED_BY_COLUMN_SQL = (
    "ALTER TABLE action_drafts ADD COLUMN discarded_by TEXT"
    " CHECK (discarded_by IN ('person', 'agent'))"
)

#: Whether draft ``d`` in thread ``t`` still waits for the person: it is open, or its send is
#: unconfirmed and the person has not marked it Done. Activity lists by this and cleanup holds by it.
WAITING_DRAFT_SQL = """(d.state='open' OR (d.state='sending' AND NOT EXISTS (
    SELECT 1 FROM activity_draft_acknowledgements ack
     WHERE ack.user_id=t.user_id AND ack.draft_id=d.id)))"""

ACTION_DRAFTS_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS action_drafts (
        id                TEXT PRIMARY KEY,
        thread_id         TEXT NOT NULL REFERENCES threads(id),
        kind              TEXT NOT NULL CHECK (kind IN ('email', 'invite', 'message')),
        path              TEXT NOT NULL,
        target_json       TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(target_json)),
        state             TEXT NOT NULL DEFAULT 'open'
                          CHECK (state IN ('open', 'sending', 'sent', 'discarded')),
        recorded_revision TEXT NOT NULL,
        recorded_at       TEXT NOT NULL,
        created_at        TEXT NOT NULL,
        sent_at           TEXT,
        external_id       TEXT,
        discarded_by      TEXT CHECK (discarded_by IN ('person', 'agent'))
    );
""" + ACTION_DRAFTS_PATH_INDEX_SQL + ";\n"
