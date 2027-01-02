"""Erase what agents recorded about a correction once its chat or its document is gone.

Erasing withdraws the sorting and closing records: what an agent wrote goes, and the bare record stays, so
a figure that asks only whether a correction was sorted doesn't move. The correction's own record, and any
instruction file, lesson or standard that came of it, are left alone.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from core.correction_learning import OUTCOME_EVENT, TRIAGE_EVENT
from core.corrections_recording import COMMENT_SUBJECT_PREFIX, CORRECTION_EVENT
from infra.database import write_transaction
from infra.outcome_events import retract_outcome_event
from registry.retirement_state import file_gone_sql

if TYPE_CHECKING:
    from core.thread_lifecycle import LifecycleConfig, RetentionReport

_KEPT_RECORD = f"e.event_name IN ('{TRIAGE_EVENT}','{OUTCOME_EVENT}') AND e.retracted_at IS NULL"
# A correction made on a document belongs to the document, which outlives the chat of the agent it reached.
_OF_A_CHAT = f"""
    SELECT DISTINCT e.dedupe_key FROM outcome_events f CROSS JOIN outcome_events e ON e.subject_key=f.subject_key
    WHERE f.agent_thread_id=? AND f.event_name='{CORRECTION_EVENT}'
      AND f.subject_key NOT LIKE '{COMMENT_SUBJECT_PREFIX}%' AND {_KEPT_RECORD}
"""
_OF_GONE_DOCUMENTS = f"""
    SELECT e.dedupe_key FROM artifact_identities d CROSS JOIN doc_comments c ON c.artifact_id=d.id
      CROSS JOIN outcome_events e ON e.subject_key='{COMMENT_SUBJECT_PREFIX}'||c.id
    WHERE {file_gone_sql('d')} AND julianday(d.updated_at)<julianday(?) AND {_KEPT_RECORD}
"""


def erase_chat_corrections(db, thread_id: str) -> None:
    """Erase the records about corrections made in this chat, in the write that clears the chat."""
    for (key,) in db.execute(_OF_A_CHAT, (thread_id,)).fetchall():
        retract_outcome_event(db, key)


def erase_gone_documents(db, now: datetime, cfg: LifecycleConfig, report: RetentionReport) -> None:
    """Erase the records about comments on a document whose file has stayed gone past the trim period.

    The identity's ``updated_at`` is when it was retired, or later, so a record can only go late. What is
    erased is read again inside the write: a file that came back since the first read keeps its records.
    """
    gone_before = ((now - timedelta(days=cfg.tool_trim_after_days)).astimezone(timezone.utc).isoformat(),)
    if db.execute(_OF_GONE_DOCUMENTS, gone_before).fetchone() is None:
        return
    with write_transaction(db, scope="erase_gone_document_corrections"):
        for (key,) in db.execute(_OF_GONE_DOCUMENTS, gone_before).fetchall():
            report.document_corrections_erased += retract_outcome_event(db, key)
