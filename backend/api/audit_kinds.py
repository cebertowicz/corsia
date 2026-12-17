"""One source of truth for the kind of work an audit usage row carries.

Extracted from ``api.audit_usage_by_kind`` so every audit read that splits rows
by kind of work assigns a row a kind the same way: ``usage_by_kind`` and
``cache_gaps`` both read this CASE over their own ``u``/``t`` aliases.
"""

from __future__ import annotations

from api.audit_agent_hours import THREAD_KIND_SQL
from core.measurement_token_contract import (
    CHECKPOINT_SOURCE, CLAUDE_CODE_SOURCE, CODEX_SOURCE,
    HOST_ACCESS_ACTION_REVIEW_SOURCE, HOST_ACCESS_APPLICATION_REVIEW_SOURCE,
)

# The sources that carry their own kind. A turn's own calls split by thread the
# way agent_hours splits kind, by the same THREAD_KIND_SQL; the chat-title call
# is its own kind; a source named by none of these lands in 'other', so a source
# added later shows up instead of being counted as someone's work. A checkpoint
# is one kind whatever thread it ran in: its trigger split is a different
# question from the kind of work, and answered by the checkpoint ledger.
TURN_OWN_SOURCES = f"'conversation','{CLAUDE_CODE_SOURCE}','{CODEX_SOURCE}'"
KIND_CASE = (
    f"CASE WHEN u.source='{CHECKPOINT_SOURCE}' THEN 'checkpoint' "
    "WHEN u.source='artifact_review' THEN 'document_review' "
    f"WHEN u.source IN ('{HOST_ACCESS_APPLICATION_REVIEW_SOURCE}','{HOST_ACCESS_ACTION_REVIEW_SOURCE}') "
    "THEN u.source "
    "WHEN u.source='thread_title' THEN 'chat_naming' "
    f"WHEN u.source IN ({TURN_OWN_SOURCES}) THEN "
    f"{THREAD_KIND_SQL} "
    "ELSE 'other' END"
)
