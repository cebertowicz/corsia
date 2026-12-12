"""Durable terminal effects of a document review fork."""

from __future__ import annotations

import logging
from typing import Literal

from doceditor import review_requests
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db
from plans import public

logger = logging.getLogger(__name__)


class ReviewForkFailure(RuntimeError):
    """A named platform failure, distinct from the configured review limit."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def fork_ended(request_id: str) -> bool:
    """Whether this request no longer belongs to an executing fork."""
    db = get_db()
    try:
        row = db.execute("SELECT state FROM doc_review_requests WHERE id=?", (request_id,)).fetchone()
        return row is None or row["state"] != "forked"
    finally:
        db.close()


def startup_forked_requests() -> list[str]:
    """Return every durable fork that cannot survive a process restart."""
    db = get_db()
    try:
        rows = db.execute(
            "SELECT id FROM doc_review_requests WHERE state='forked' ORDER BY created_at,id"
        ).fetchall()
        return [str(row["id"]) for row in rows]
    finally:
        db.close()


def _escalate_in_db(request_id: str, reason: str, *, state: Literal["handed_back", "failed"] | None = None) -> list[str]:
    """Hand the review back and return the threads its continuation task woke."""
    db = get_db()
    try:
        woken: list[str] = []
        with write_transaction(db, scope="escalate_review_adapter") as connection:
            with public.collect_wake_recipients(connection, woken):
                review_requests.escalate_fork(connection, request_id, reason=reason, state=state)
        return woken
    finally:
        db.close()


def failure_reason(error) -> str:
    """Classify without persisting provider output or credential material."""
    from core.comment_side_run_kind import SideRunUsageLimit
    from core.fork_codex_control import ForkItemLimitReached
    from core.fork_runtime import ForkStepLimitReached
    from core.fork_failures import ForkBinaryResolutionError, ForkCredentialsUnavailable
    from doceditor.page_reviews import USAGE_LIMIT

    if isinstance(error, SideRunUsageLimit):
        return USAGE_LIMIT
    if isinstance(error, ForkItemLimitReached):
        return "completed_item_missing_identity" if error.identity_missing else "limit"
    if isinstance(error, ReviewForkFailure):
        return error.reason
    if isinstance(error, ForkStepLimitReached):
        return "limit"
    if isinstance(error, ForkCredentialsUnavailable):
        return "missing_credentials"
    if isinstance(error, ForkBinaryResolutionError):
        return "binary_resolution"
    return f"provider_error:{type(error).__name__}"


async def review_limit_or_failure_handler(
    request_id: str,
    error=None,
    *,
    reason: str | None = None,
    state: Literal["handed_back", "failed"] | None = None,
) -> None:
    if await run_in_db(fork_ended, request_id):
        if error is not None:
            logger.warning("artifact review raised after it ended request_id=%s", request_id, exc_info=error)
        return
    reason = reason or failure_reason(error)
    if reason == "limit":
        logger.warning("artifact review ended request_id=%s reason=%s", request_id, reason)
    else:
        logger.error("artifact review ended request_id=%s reason=%s", request_id, reason, exc_info=error)
    await public.drive_threads(await run_in_db(_escalate_in_db, request_id, reason, state=state))


async def reconcile_startup_reviews() -> list[str]:
    """Hand every forked request back because no runtime fork survives startup."""
    request_ids = await run_in_db(startup_forked_requests)
    for request_id in request_ids:
        await review_limit_or_failure_handler(
            request_id,
            reason="interrupted",
            state="handed_back",
        )
    return request_ids


async def preserve_on_shutdown(fork_id: str) -> None:
    """Leave request recovery to startup; shutdown must not wake the reviewer."""


def provider_failure(harness: str, detail: str, cause: str | None = None) -> None:
    """A review's provider error cannot count as its successful submission; an account usage limit
    is named as one, as a comment side run's is, so its page is blocked until the next break (O44)."""
    from core.comment_side_run_kind import provider_failure as side_run_failure

    side_run_failure(harness, detail, cause)


async def review_end_handler(request_id: str, result=None) -> None:
    if not await run_in_db(fork_ended, request_id):
        await review_limit_or_failure_handler(request_id, reason="review_completed_without_submission")
