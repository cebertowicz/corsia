"""Schema fragment for anchored document comments and suggestions."""

from infra.doc_feedback_schema import BATCH_DELIVERED_NODE_INDEX_SQL, DOC_FEEDBACK_SCHEMA_SQL, PAGE_CLAIMS_SCHEMA_SQL
from infra.doc_review_schema import DOC_REVIEW_SCHEMA_SQL
from infra.suggestion_history_schema import SUGGESTION_HISTORY_SCHEMA_SQL

#: One number per region on an image of a document.
REGION_NUMBER_INDEX_SQL = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_doc_comments_region_number "
    "ON doc_comments(artifact_id, COALESCE(image_src, ''), region_number) "
    "WHERE region_number IS NOT NULL"
)

#: User comments by time: the corrections scan reads its window's pending comments
#: newest first (``jobs.corrections_scanning``) without reading every comment ever
#: written.
USER_COMMENTS_BY_TIME_INDEX_SQL = """
    CREATE INDEX IF NOT EXISTS idx_doc_comments_user_created
        ON doc_comments(created_at, id) WHERE author_kind='user';
"""

#: Replies by their thread: deciding a suggestion and routing a reply read a thread's
#: replies on the request path. Its own constant so step 180 creates it from this one definition.
REPLIES_BY_PARENT_INDEX_SQL = """
    CREATE INDEX IF NOT EXISTS idx_doc_comments_parent
        ON doc_comments(parent_id) WHERE parent_id IS NOT NULL;
"""

#: The exact document text each comment's anchor was measured against, kept once per
#: distinct text. An anchor is offsets into this text, so a rewrite that deletes the
#: commented line can be re-measured against what was actually there instead of being
#: re-matched against the new text, which is how a comment used to land on a neighbour.
#: `digest` is sha256 of `text` and only narrows the lookup: the writer compares the
#: bytes before reusing a row, and different bytes sharing a digest keep separate rows
#: (doceditor.comment_snapshots.intern), so it is indexed, never unique.
DOC_COMMENT_SNAPSHOTS_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS doc_comment_snapshots (
        id INTEGER PRIMARY KEY,
        digest BLOB NOT NULL,
        text BLOB NOT NULL
    );
    CREATE INDEX IF NOT EXISTS snapshots_digest ON doc_comment_snapshots(digest);
"""

#: Anchors by their snapshot: listing a document resolves every anchor through its
#: snapshot, and collection asks which snapshots no anchor references any more.
ANCHORS_BY_SNAPSHOT_INDEX_SQL = """
    CREATE INDEX IF NOT EXISTS idx_doc_comments_snapshot
        ON doc_comments(snapshot_id) WHERE snapshot_id IS NOT NULL;
"""

#: Where a comment sits once people typed over the words it was made on (doceditor.typed_places). The comment's own
#: row keeps those words and wins wherever they can be placed, so typing them back finds the comment again.
#: ``snapshot_id`` is the document text these offsets count from.
TYPED_PLACES_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS doc_comment_typed_places (
        comment_id TEXT PRIMARY KEY REFERENCES doc_comments(id) ON DELETE CASCADE,
        snapshot_id INTEGER NOT NULL REFERENCES doc_comment_snapshots(id),
        from_off INTEGER NOT NULL,
        to_off INTEGER NOT NULL,
        anchor_text TEXT NOT NULL,
        anchor_prefix TEXT,
        anchor_suffix TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_doc_comment_typed_places_snapshot ON doc_comment_typed_places(snapshot_id);
"""

DOC_COMMENTS_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS doc_comments (
        id TEXT PRIMARY KEY,
        artifact_id TEXT NOT NULL,
        parent_id TEXT REFERENCES doc_comments(id),
        author TEXT NOT NULL,
        author_kind TEXT NOT NULL DEFAULT 'user',
        author_thread_id TEXT,
        body TEXT NOT NULL,
        anchor_text TEXT,
        from_off INTEGER,
        to_off INTEGER,
        anchor_prefix TEXT,
        anchor_suffix TEXT,
        review INTEGER NOT NULL DEFAULT 0,
        resolved INTEGER NOT NULL DEFAULT 0,
        replacement TEXT,
        decision TEXT,
        decided_by TEXT,
        decided_by_thread_id TEXT,
        decided_at TEXT,
        decision_event_id TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        -- An image region in fractions of the image (w = h = 0 is a point), numbered
        -- per image; image_src names the image inside a document, NULL when the
        -- artifact is the image. image_rev is the image's sha256 when placed.
        region_x REAL,
        region_y REAL,
        region_w REAL,
        region_h REAL,
        region_number INTEGER,
        image_rev TEXT,
        image_src TEXT,
        -- When the suggestion's author was told its text was changed; NULL while it can be applied.
        stranded_notified_at TEXT,
        -- 1 when the decision settled several suggestions at once, 0 for a single decision; NULL until decided.
        decided_in_bulk INTEGER,
        insert_after INTEGER NOT NULL DEFAULT 0,
        -- 1 while the suggestion's decision is what resolved it; any other change to `resolved` clears it.
        closed_by_decision INTEGER NOT NULL DEFAULT 0,
        -- The account an agent's tag of the person names: the account that agent works for
        -- (doceditor.comment_create_db). Never an agent tag, which stays a doc_comment_tags row.
        tagged_user_id TEXT,
        -- 1 while everyone's agreement is what resolved the thread; any other change to `resolved` clears it.
        closed_by_agreement INTEGER NOT NULL DEFAULT 0,
        -- The document text these offsets count from (doceditor.comment_snapshots).
        -- NULL for comments written before snapshots were kept, which are placed as before.
        snapshot_id INTEGER REFERENCES doc_comment_snapshots(id),
        -- How many times someone moved this comment to other words. A save or a page that took the
        -- comment's place before the last of them never puts it back (doceditor.live_publisher).
        -- Kept last, because an upgrade appends it here and a fresh schema and a migrated
        -- database are compared column by column in order.
        anchor_moves INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS idx_doc_comments_artifact
        ON doc_comments(artifact_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_doc_comments_decision_event
        ON doc_comments(decision_event_id)
        WHERE decision_event_id IS NOT NULL;
""" + f"    {REGION_NUMBER_INDEX_SQL};\n" + USER_COMMENTS_BY_TIME_INDEX_SQL + REPLIES_BY_PARENT_INDEX_SQL + ANCHORS_BY_SNAPSHOT_INDEX_SQL

# Feedback batches reference doc_comments, so they follow it.
# Tag and recipient state also follow their referenced comments.
COMMENT_RECIPIENT_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS doc_comment_tags (
        comment_id TEXT NOT NULL REFERENCES doc_comments(id) ON DELETE CASCADE,
        agent_id TEXT NOT NULL,
        agent_name TEXT NOT NULL,
        PRIMARY KEY (comment_id, agent_id)
    );
    CREATE TABLE IF NOT EXISTS doc_comment_mentions (
        comment_id TEXT NOT NULL,
        agent_id TEXT NOT NULL,
        start_offset INTEGER NOT NULL,
        end_offset INTEGER NOT NULL,
        FOREIGN KEY (comment_id, agent_id) REFERENCES doc_comment_tags(comment_id, agent_id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_doc_comment_mentions_comment ON doc_comment_mentions(comment_id, agent_id);
    CREATE TABLE IF NOT EXISTS doc_comment_recipient_state (
        root_id TEXT NOT NULL REFERENCES doc_comments(id) ON DELETE CASCADE,
        agent_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
        left_thread INTEGER NOT NULL DEFAULT 0,
        notifications INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (root_id, agent_id)
    );
    -- Who has acknowledged a thread: an agent's thread id, or 'ui' for the person (doceditor/comment_acks.py).
    CREATE TABLE IF NOT EXISTS doc_comment_acks (
        root_id TEXT NOT NULL REFERENCES doc_comments(id) ON DELETE CASCADE,
        actor_id TEXT NOT NULL,
        actor_name TEXT NOT NULL,
        acked_at TEXT NOT NULL,
        PRIMARY KEY (root_id, actor_id)
    );
"""
# An agent's write saved while someone else holds the thread's writer turn (doceditor/writer_line.py).
# A row lives only while it waits: it is deleted when it posts or drops out of line.
# root_id is a comment thread's root, or a document section's key ('section:<artifact>:<heading>',
# doceditor/writer_turns.section_key). It has no foreign key: a deleted thread drops its line with the
# agent told, not silently.
WRITER_LINE_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS doc_comment_writer_line (
        id TEXT PRIMARY KEY,
        root_id TEXT NOT NULL,
        artifact_id TEXT NOT NULL,
        agent_thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
        user_id TEXT NOT NULL,
        ops TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting','woken')),
        saved_at TEXT NOT NULL,
        wake_message_id TEXT,
        wakes INTEGER NOT NULL DEFAULT 0
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_doc_comment_writer_line_active
        ON doc_comment_writer_line(root_id, agent_thread_id);
    CREATE INDEX IF NOT EXISTS idx_doc_comment_writer_line_root
        ON doc_comment_writer_line(root_id, state, saved_at);
    CREATE INDEX IF NOT EXISTS idx_doc_comment_writer_line_agent
        ON doc_comment_writer_line(agent_thread_id, state);
"""
# What ``migration_199_to_200`` changed on each row it moved off a retired identity, so a move can be undone
# row by row (``scripts/migrations/reverse_comment_identity_move.py``). ``original`` is the JSON of the changed
# columns' values before the move; a row exists only while the move stands.
COMMENT_IDENTITY_MOVES_SQL = """
    CREATE TABLE IF NOT EXISTS comment_identity_moves (
        table_name TEXT NOT NULL CHECK (table_name IN (
            'doc_comments','doc_feedback_batches','doc_review_requests','doc_comment_writer_line',
            'doc_feedback_batch_folds','doc_feedback_batch_items','doc_feedback_edit_items')),
        row_id TEXT NOT NULL,
        original TEXT NOT NULL CHECK (json_valid(original)),
        moved_to TEXT NOT NULL,
        moved_at TEXT NOT NULL,
        PRIMARY KEY (table_name, row_id)
    );
"""
# Snapshots come first: doc_comments references them.
DOCUMENT_SCHEMA_SQL = (DOC_COMMENT_SNAPSHOTS_SCHEMA_SQL + DOC_COMMENTS_SCHEMA_SQL + TYPED_PLACES_SCHEMA_SQL + DOC_FEEDBACK_SCHEMA_SQL + DOC_REVIEW_SCHEMA_SQL
                       + COMMENT_RECIPIENT_SCHEMA_SQL + WRITER_LINE_SCHEMA_SQL + COMMENT_IDENTITY_MOVES_SQL
                       + SUGGESTION_HISTORY_SCHEMA_SQL + PAGE_CLAIMS_SCHEMA_SQL + BATCH_DELIVERED_NODE_INDEX_SQL + ";\n")
