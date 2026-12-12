"""Schema fragment for durable document-feedback batching."""

DOC_FEEDBACK_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS doc_feedback_batches (
        id TEXT PRIMARY KEY,
        artifact_id TEXT NOT NULL REFERENCES artifact_identities(id),
        author_kind TEXT NOT NULL CHECK (author_kind IN ('agent','user')),
        author_id TEXT NOT NULL,
        recipient_id TEXT NOT NULL,
        delivery_policy TEXT NOT NULL DEFAULT 'immediate'
            CHECK (delivery_policy IN ('immediate','document-held','image-held')),
        state TEXT NOT NULL DEFAULT 'open'
            CHECK (state IN ('open','delivered','undelivered')),
        opened_at TEXT NOT NULL,
        last_item_at TEXT NOT NULL,
        closes_at TEXT NOT NULL,
        closed_reason TEXT CHECK (
            closed_reason IS NULL OR closed_reason IN (
                'submit','quiet','turn_end','send','leave','idle'
            )
        ),
        item_count INTEGER NOT NULL DEFAULT 0 CHECK (item_count >= 0),
        delivered_node_id TEXT REFERENCES plan_nodes(id),
        delivery_outcome TEXT CHECK (
            delivery_outcome IS NULL OR delivery_outcome IN ('node','ui','empty')
        ),
        undelivered_reason TEXT,
        attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        author_result_notified_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        -- The edit this batch held was checked at the clean end of the run it was given to (O6).
        edit_checked_at TEXT,
        -- The run this batch was last given to: a side run's fork id or the main run's turn id (O25).
        given_run TEXT,
        -- The input that carried it live to the main run: the turn that takes that input was given it (O26).
        given_message_id TEXT,
        -- 0 only for an edit delivered before schema 222 had a check step: no run is asked to check it,
        -- and its check time is unknown (O32).
        check_owed INTEGER NOT NULL DEFAULT 1
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_doc_feedback_batches_open
        ON doc_feedback_batches(author_kind, author_id, artifact_id, recipient_id, delivery_policy)
        WHERE state='open';
    CREATE INDEX IF NOT EXISTS idx_doc_feedback_batches_due
        ON doc_feedback_batches(state, closes_at);
    CREATE INDEX IF NOT EXISTS idx_doc_feedback_batches_author
        ON doc_feedback_batches(author_kind, author_id, state, updated_at);
    CREATE INDEX IF NOT EXISTS idx_doc_feedback_batches_recipient_open
        ON doc_feedback_batches(recipient_id, author_kind, author_id, delivery_policy, state);

    CREATE TABLE IF NOT EXISTS doc_feedback_batch_items (
        batch_id TEXT NOT NULL REFERENCES doc_feedback_batches(id) ON DELETE CASCADE,
        comment_id TEXT NOT NULL REFERENCES doc_comments(id) ON DELETE CASCADE,
        event TEXT CHECK (event IS NULL OR event='reopened'),
        event_at TEXT,
        event_by TEXT,
        -- The recipient replied in the item's thread, resolved, decided or acknowledged it (O6).
        answered_at TEXT,
        PRIMARY KEY (batch_id, comment_id)
    );
    CREATE INDEX IF NOT EXISTS idx_doc_feedback_batch_items_comment
        ON doc_feedback_batch_items(comment_id);

    CREATE TABLE IF NOT EXISTS doc_feedback_edit_items (
        batch_id TEXT PRIMARY KEY
            REFERENCES doc_feedback_batches(id) ON DELETE CASCADE,
        actor_display TEXT NOT NULL,
        prior_segments_diff TEXT NOT NULL DEFAULT '',
        baseline_sha256 TEXT NOT NULL,
        baseline_text TEXT NOT NULL,
        latest_sha256 TEXT NOT NULL,
        latest_text TEXT NOT NULL,
        save_count INTEGER NOT NULL CHECK (save_count >= 1),
        first_at TEXT NOT NULL,
        last_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS doc_comment_thread_views (
        user_id TEXT NOT NULL,
        root_id TEXT NOT NULL REFERENCES doc_comments(id),
        seen_at TEXT NOT NULL,
        -- Newest seen item: a reply or the root comment.
        seen_reply_id TEXT NOT NULL,
        PRIMARY KEY (user_id, root_id)
    );
"""

# Added by migration 221 -> 222 to tables that already exist; the fragment above has the same columns.
BATCH_EDIT_CHECKED_COLUMN_SQL = "ALTER TABLE doc_feedback_batches ADD COLUMN edit_checked_at TEXT"
ITEM_ANSWERED_COLUMN_SQL = "ALTER TABLE doc_feedback_batch_items ADD COLUMN answered_at TEXT"
BATCH_GIVEN_RUN_COLUMN_SQL = "ALTER TABLE doc_feedback_batches ADD COLUMN given_run TEXT"
BATCH_GIVEN_MESSAGE_COLUMN_SQL = "ALTER TABLE doc_feedback_batches ADD COLUMN given_message_id TEXT"
BATCH_CHECK_OWED_COLUMN_SQL = "ALTER TABLE doc_feedback_batches ADD COLUMN check_owed INTEGER NOT NULL DEFAULT 1"
# The batches a page task holds, read by what it still owes at every take and break; added by
# migration 221 -> 222 and by the fresh schema, not by the 71 -> 72 fragment above.
BATCH_DELIVERED_NODE_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_doc_feedback_batches_delivered_node ON doc_feedback_batches(delivered_node_id)"
)

# The one run that has a page task's items (page rule 3, O5): the agent's main run (one run
# whatever turn it is in, O35), a side run (its fork id), or no run while a failed side run waits
# for the agent's next break ('blocked', O16).
# Taken in the delivery's write transaction and let go by the release + re-read step; the page
# task's node id is the key, so one row is the claim. Created by migration 221 -> 222, not by the
# 71 -> 72 fragment above.
PAGE_CLAIMS_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS doc_page_claims (
        node_id TEXT PRIMARY KEY REFERENCES plan_nodes(id) ON DELETE CASCADE,
        thread_id TEXT NOT NULL,
        holder TEXT NOT NULL CHECK (holder IN ('main','fork','blocked')),
        fork_id TEXT,
        claimed_at TEXT NOT NULL,
        CHECK ((holder='fork') = (fork_id IS NOT NULL))
    );
    CREATE INDEX IF NOT EXISTS idx_doc_page_claims_thread ON doc_page_claims(thread_id, holder);
    CREATE UNIQUE INDEX IF NOT EXISTS idx_doc_page_claims_fork ON doc_page_claims(fork_id) WHERE fork_id IS NOT NULL;

    -- What happened on a page task while the agent's main run did not hear it live (O34): an item
    -- that landed while a side run or a blocked row had the page ('landed'), or a side run's end
    -- ('side_run'). The thread's next break reads its rows into one note and deletes them in the
    -- same transaction. A hard thread delete drops them with the thread. (No semicolons in these
    -- comments: migration 221 -> 222 splits this fragment on them.)
    CREATE TABLE IF NOT EXISTS doc_page_news (
        id TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
        node_id TEXT NOT NULL REFERENCES plan_nodes(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK (kind IN ('landed','side_run')),
        batch_id TEXT,
        text TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_doc_page_news_thread ON doc_page_news(thread_id);
"""
