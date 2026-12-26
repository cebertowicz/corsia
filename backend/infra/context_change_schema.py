"""Schema for the one passive context-change journal."""

# A correction note's kind and the correction it names, read out of ``details_json``. A read must use
# these exact expressions to be served by the partial index below. Details that are not JSON are NULL
# here, so one malformed row fails neither an insert nor a read.
NOTE_DETAILS_KIND = "CASE WHEN json_valid(details_json) THEN json_extract(details_json,'$.kind') END"
NOTE_DETAILS_SUBJECT = "CASE WHEN json_valid(details_json) THEN json_extract(details_json,'$.correction_subject') END"

# The note index is the only record of which corrections an agent was asked to sort, and when. If
# journal rows are ever pruned, a pruned correction silently stops counting as asked.
CONTEXT_CHANGE_SCHEMA_SQL = f"""
    CREATE TABLE IF NOT EXISTS context_change_journal (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        object_kind TEXT NOT NULL,
        object_id TEXT NOT NULL,
        change_kind TEXT NOT NULL,
        summary TEXT NOT NULL,
        details_json TEXT,
        actor_thread_id TEXT,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_context_changes_object
        ON context_change_journal(object_kind, object_id, seq);
    CREATE INDEX IF NOT EXISTS idx_context_changes_correction_note
        ON context_change_journal({NOTE_DETAILS_SUBJECT}, created_at)
        WHERE {NOTE_DETAILS_KIND}='correction_note';
"""
