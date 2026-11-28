"""SearchHistory's read-only worker operation, using the parent's resolved target."""

from pathlib import Path
import os
import sqlite3


def search(payload):
    # Imports below may resolve configuration; never allow a bootstrap fallback.
    os.environ["CORSIA_WORKSPACE"] = payload["workspace"]
    os.environ["CORSIA_STATE_DIR"] = payload["state_root"]
    from infra.db_connection import _bulk_authorizer, register_message_sql_functions
    from infra.project_fence import HistoryFence
    from infra.thread_confinement import Reader
    from tools.query_helpers import history_match_digest, search_messages_fts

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
            time.sleep(4)
            marker.with_suffix(".finished").write_text("finished")
        reader = Reader.agent(payload["reader_thread_id"])
        fence = HistoryFence.for_reader(reader, db=db)
        thread_id = payload["thread_id"]
        refused = bool(thread_id and fence.wholly_fenced(db, thread_id) is not None)
        if refused:
            return {"refused": True, "notice": False, "matches": []}
        rows = search_messages_fts(
            db, payload["query"], thread_id=thread_id, sender=payload["sender"],
            limit=payload["limit"], reader=reader, fence=fence, identities_only=True,
        )
        return {
            "refused": False,
            "notice": fence.any_walled and not thread_id,
            "matches": [[row[0], history_match_digest(row[1], row[2], row[3]), row[4]] for row in rows],
        }
    finally:
        db.close()
