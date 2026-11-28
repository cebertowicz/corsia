"""SearchHistory's read-only worker operation, using the parent's resolved target."""

from pathlib import Path
import os
import sqlite3


def search_in_db(db, payload):
    """Return ordered match identities with a digest for parent revalidation."""
    from infra.project_fence import HistoryFence
    from infra.thread_confinement import Reader
    from tools.query_helpers import history_match_digest, search_messages_fts

    reader = Reader.agent(payload["reader_thread_id"])
    fence = HistoryFence.for_reader(reader, db=db)
    rows = search_messages_fts(
        db, payload["query"], thread_id=payload["thread_id"], sender=payload["sender"],
        limit=payload["limit"], reader=reader, fence=fence, identities_only=True,
    )
    return {"matches": [[row[0], history_match_digest(row[1], row[2], row[3]), row[4]] for row in rows]}


def search(payload):
    # The caller resolves the target before entering either executor.
    from infra.db_connection import _bulk_authorizer, register_message_sql_functions

    path = Path(payload["db_path"])
    if not path.is_absolute():
        raise ValueError("database target must be absolute")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        db.row_factory = sqlite3.Row
        register_message_sql_functions(db)
        db.set_authorizer(_bulk_authorizer)
        if os.environ.get("CORSIA_TEST_MODE") == "1" and os.environ.get("CORSIA_SEARCH_TEST_MARKER"):
            # Deterministic proof that cancellation stops an already-started child.
            import time

            marker = Path(os.environ["CORSIA_SEARCH_TEST_MARKER"])
            pending = marker.with_suffix(".pending")
            pending.write_text(str(os.getpid()))
            pending.replace(marker.with_suffix(".started"))
            time.sleep(30)
            marker.with_suffix(".finished").write_text("finished")
        return search_in_db(db, payload)
    finally:
        db.close()
