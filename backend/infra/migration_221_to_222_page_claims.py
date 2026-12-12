"""Schema 221 -> 222: the page claim, and what is answered on a page task.

``doc_page_claims`` is the one run that has a page task's items (page rule 3, O5), and
``doc_page_news`` what happened on a page task that the agent's next break note tells it (O34).
``doc_feedback_batch_items.answered_at`` marks an item its recipient answered (O6), and
``doc_feedback_batches.edit_checked_at`` an edit checked at the clean end of the run it was
given to; ``given_run`` and ``given_message_id`` say which run that was (O25, O26). An index on
``doc_feedback_batches.delivered_node_id`` serves what a page task still owes. Existing rows
keep their values with the new columns empty, with one exception: an edit already delivered
before this step gets ``check_owed=0`` (O32). The old rules delivered it with no check step, so
no run would ever check it and it would hold its task open forever; it is not asked to be checked
now, and its check time stays unknown (NULL), since nobody checked it. An edit still waiting in
an open batch keeps ``check_owed=1`` and is given to the run that next takes the page.

Not additive: the backfill writes existing rows, so the runner takes the whole foreign-key check
for this step (``FULL_CHECK_STEPS`` in the additive-step proof). It logs its counts.
"""

from __future__ import annotations

import logging
import time

from infra.doc_feedback_schema import (
    BATCH_CHECK_OWED_COLUMN_SQL,
    BATCH_DELIVERED_NODE_INDEX_SQL,
    BATCH_EDIT_CHECKED_COLUMN_SQL,
    BATCH_GIVEN_MESSAGE_COLUMN_SQL,
    BATCH_GIVEN_RUN_COLUMN_SQL,
    ITEM_ANSWERED_COLUMN_SQL,
    PAGE_CLAIMS_SCHEMA_SQL,
)

log = logging.getLogger(__name__)

# A delivered batch held an edit when its count exceeds its comment rows: the edit's own row is
# deleted at delivery (the rule ``plans.feedback_join.held_items`` reads).
_DELIVERED_EDITS = """UPDATE doc_feedback_batches SET check_owed=0
    WHERE state='delivered'
      AND item_count > (SELECT COUNT(*) FROM doc_feedback_batch_items i WHERE i.batch_id=doc_feedback_batches.id)"""


def migrate_221_to_222(conn) -> None:
    started = time.monotonic()
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    changed = total = 0
    if "doc_feedback_batches" in tables:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(doc_feedback_batches)")}
        # Added in the fragment's column order, so a migrated table matches a fresh one.
        for column, statement in (("edit_checked_at", BATCH_EDIT_CHECKED_COLUMN_SQL),
                                  ("given_run", BATCH_GIVEN_RUN_COLUMN_SQL),
                                  ("given_message_id", BATCH_GIVEN_MESSAGE_COLUMN_SQL),
                                  ("check_owed", BATCH_CHECK_OWED_COLUMN_SQL)):
            if column not in columns:
                conn.execute(statement)
        # Only when this run added the column: a re-run never marks an edit delivered since.
        if "check_owed" not in columns and "doc_feedback_batch_items" in tables:
            changed = conn.execute(_DELIVERED_EDITS).rowcount
        total = conn.execute("SELECT COUNT(*) FROM doc_feedback_batches").fetchone()[0]
        conn.execute(BATCH_DELIVERED_NODE_INDEX_SQL)
    if "doc_feedback_batch_items" in tables and "answered_at" not in {
            row[1] for row in conn.execute("PRAGMA table_info(doc_feedback_batch_items)")}:
        conn.execute(ITEM_ANSWERED_COLUMN_SQL)
    for statement in PAGE_CLAIMS_SCHEMA_SQL.split(";"):
        if statement.strip():
            conn.execute(statement)
    log.info("page claims migration: delivered edits not owed a check rows changed=%d total=%d elapsed_ms=%.1f",
             changed, total, (time.monotonic() - started) * 1000)
