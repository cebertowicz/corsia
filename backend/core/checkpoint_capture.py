"""Capture and install one provider checkpoint through the existing store."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import replace
from typing import TypeVar

from core.checkpoint_render import (
    carry_partial_narrative,
    carry_provider_error_partial,
    complete_lines,
    complete_narrative,
    usable_result,
    without_marker_label,
)
from core.fork_types import (
    FORK_CONTEXT_TRUNCATED,
    ProviderForkRejected,
    ProviderForkResult,
    is_partial_provider_error,
)
from core.checkpoint_types import (

    CheckpointRecord,
)
from infra import checkpoint_queries
from infra import checkpoints as checkpoint_store
from infra.app_loop import shutting_down
from infra.checkpoints import CheckpointTransitionError
from infra.db_async import run_in_db
from infra.lock_retry import WriteRefused, retry_until_committed
from infra.provider_usage import checkpoint_call_receipts
from infra.time import utc_now_iso

_T = TypeVar("_T")


class CheckpointNotFound(RuntimeError):
    """The requested retained checkpoint does not exist."""


async def read_checkpoint(checkpoint_id: str) -> CheckpointRecord:
    record = await run_in_db(checkpoint_queries.read, checkpoint_id)
    if record is None:
        raise CheckpointNotFound(f"checkpoint {checkpoint_id!r} does not exist")
    return record


def failure_text(error: BaseException) -> str:
    """The error text a checkpoint row stores, with anything SQLite cannot encode replaced."""
    detail = str(error).strip() or type(error).__name__
    return detail.encode("utf-8", "replace").decode("utf-8")


async def _pause_until_shutdown(delay: float) -> None:
    """Wait out a retry delay, but return within a second once shutdown begins.

    Shutdown joins every live attempt before it stops the later owners, so a
    long delay here would use up the time the service manager gives them.
    """
    loop = asyncio.get_running_loop()
    ends = loop.time() + delay
    while not shutting_down() and (left := ends - loop.time()) > 0:
        await asyncio.sleep(min(left, 1.0))


async def commit_end(checkpoint_id: str, write: Callable[[], _T]) -> _T:
    """Repeat an attempt's end write until it commits.

    Nothing else ends the row while the app runs, and every later Turn of the
    thread waits on it, so a held lock or a full disk must not lose the write.
    Repeating is safe: the write changes only a row that has not ended. At
    shutdown the failure is raised, and startup ends the row.
    """
    def attempt() -> _T | WriteRefused:
        try:
            return write()
        except CheckpointTransitionError:
            raise
        except Exception as error:
            if shutting_down():
                raise
            return WriteRefused(error)

    return await retry_until_committed(
        lambda: run_in_db(attempt), subject=f"checkpoint {checkpoint_id}",
        pause=_pause_until_shutdown,
    )


async def terminal_failure(checkpoint_id: str, error: BaseException) -> CheckpointRecord:
    detail, ended_at = failure_text(error), utc_now_iso()
    try:
        return await commit_end(
            checkpoint_id,
            lambda: checkpoint_store.fail(checkpoint_id, error=detail, ended_at=ended_at),
        )
    except CheckpointTransitionError:
        return await read_checkpoint(checkpoint_id)


async def capture_and_install(checkpoint_id: str, result: ProviderForkResult) -> CheckpointRecord:
    truncated = result.diagnostic == FORK_CONTEXT_TRUNCATED
    provider_error = is_partial_provider_error(result.diagnostic)
    if truncated or provider_error:
        result = replace(result, raw_body=without_marker_label(result.raw_body))
    # Gate on the provider's own output, before any carry-forward: a call
    # that produced no narrative text is a failed attempt, whether or not a
    # previous generation or staged edits exist. Staged edits alone no longer
    # earn an install, and a call that made no progress must not silently
    # re-stamp the previous narrative under a new generation (#1767). A cut-off
    # update that only echoed the marker label made no progress either, so the
    # label is dropped above, before this check.
    if not usable_result(result.raw_body):
        from loguru import logger

        logger.warning(
            "checkpoint.no_content checkpoint={} diagnostic={}",
            checkpoint_id, result.diagnostic,
        )
        return await terminal_failure(
            checkpoint_id, ProviderForkRejected("checkpoint provider produced no content"),
        )
    if truncated or provider_error:
        current = await read_checkpoint(checkpoint_id)
        previous = (
            await read_checkpoint(current.previous_generation_id)
            if current.previous_generation_id else None
        )
        if provider_error:
            # Never replaces the last complete narrative: only whole lines of the
            # assistant's output before the error are carried after it.
            partial = complete_lines(result.raw_body)
            if not usable_result(partial):
                return await terminal_failure(checkpoint_id, ProviderForkRejected(
                    "checkpoint provider error left no complete line"))
            body = carry_provider_error_partial(complete_narrative(previous), partial)
            result = replace(result, raw_body=body)
        else:
            body = carry_partial_narrative(complete_narrative(previous), result.raw_body)
            result = replace(result, raw_body=body)
    usage = (
        json.dumps(checkpoint_call_receipts(result.usage), sort_keys=True, separators=(",", ":"))
        if result.usage is not None else None
    )
    try:
        await run_in_db(
            checkpoint_store.capture, checkpoint_id,
            raw_result=result.raw_body, usage_json=usage,
            captured_at=utc_now_iso(), diagnostic=result.diagnostic,
        )
    except CheckpointTransitionError:
        current = await read_checkpoint(checkpoint_id)
        if current.status == "cancelled":
            return current
        raise
    return await run_in_db(checkpoint_store.install, checkpoint_id, installed_at=utc_now_iso())
