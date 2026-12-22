"""The retention sweep's Activity placement-row pass: rows whose ask has been gone for 30 days.

Run last by ``core.thread_lifecycle_trims.run_trims``; the rows themselves belong to ``plans``.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from core.thread_lifecycle import RetentionReport


def activity_keys(db, user_id: str) -> set[str]:
    """Every key a full unscoped Activity read lists for this person: tasks and notifications."""
    from api.attention import activity_lists

    rows, notifications, _, _ = activity_lists(db, user_id, view="activity")
    return {str(row["key"]) for row in rows} | {str(row["key"]) for row in notifications}


def trim_ask_places(db, now: datetime, report: RetentionReport) -> None:
    """Remove orphan placement rows; a failed pass is logged, counted and doesn't stop the sweep."""
    from plans.public import remove_orphan_ask_places

    try:
        orphan_pass = remove_orphan_ask_places(db, activity_keys, now=now)
    except Exception:  # noqa: BLE001 - the trims before this have already run; the next night retries
        report.ask_places_trim_errors += 1
        logger.exception("retention: the Activity placement-row pass failed")
        return
    report.ask_places_removed += orphan_pass.removed
    report.ask_places_trim_errors += orphan_pass.errors
