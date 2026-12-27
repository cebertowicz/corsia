"""The one place a document fork (a comment side run, an artifact review) gets the agent's last send.

A fork starts as an exact copy of what the agent last sent its model, taken when it starts, whether the
agent is mid-turn or idle; a turn is never a boundary. The one thing a copy leaves out is an assistant step
whose tool calls don't all have results yet: the provider refuses a call with no result, so the copy ends
before that step, which is the agent's last send. Once every result is in, the step and its results are
included, and so is a finished answer.

The provider's own file is the record of what was sent: Claude Code's transcript and Codex's rollout are
cut at the newest history row the file proves, so a database row the file doesn't have yet is passed over,
and a file record the database doesn't have yet ends the copy one send early, still an exact cached prefix.
That holds inside a message too: one whose saved rows are only its thinking, or that goes on in the file to a
call they don't have, is left out whole. One saved as far as its text is copied, finished or not: until its
call is written, nothing in the rows or the file tells it from an answer.
A Codex session just opened from a memory save proves no row yet, so its copy ends on the send that opened it.
Native's last send is held by its loop (``core.native_last_send.last_send``) and frozen the way memory saves
freeze it. No caller passes a cut: this module picks it.

When no exact copy can be made the fork keeps today's cold start, and says why at warning level with the
case's name, so cold starts can be counted. A copy that can be made but can't launch starts cold only where
it did before: see ``invoke``. A request with no cold source (a comment side run's, always; a review's
when the agent's history couldn't be read for one) never starts cold: where it would, the fork is refused
(``NoColdStart``) after its copy was tried.
"""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import replace

from loguru import logger

#: How many of the newest cut rows are tried, newest first, before the copy is called unprovable. A row is
#: passed over when the provider file doesn't have all of its step yet (the row, another result of the same
#: step, or Codex's receipt after it), or already has more of the row's own message than the history had when
#: it was read. That is the last step or two of a running turn, and a step gives one row however many calls
#: it made, so eight leaves room to spare while bounding the reads. In a Codex file longer than its scan, a
#: row the file doesn't have reads as ``boundary_outside_tail``, the same as a row further back; an older row
#: can still be in the tail, so it is passed over too, one tail read per row.
NEWEST_CUTS = 8
_PASS_OVER = ("boundary_not_found:", "boundary_outside_tail:", "receipt_missing:", "results_unwritten:",
              "message_unsaved:", "tool_output_missing")


def file_behind(case: str) -> bool:
    """Whether ``case`` says only that the provider's file and the history don't yet agree on the newest step,
    so a copy looked for after a later step can be found. Every other case would be the same then."""
    return case.startswith(_PASS_OVER)


#: A copy of another account's send: every fork kind starts cold, as it did when the account was checked first.
ANOTHER_ACCOUNT = "warm_fork_home_mismatch"


class NoColdStart(RuntimeError):
    """No exact copy could be launched, and the request has no cold source to start from instead."""

    def __init__(self, case: str):
        super().__init__(f"no exact copy and no cold source: {case}")
        self.case = case


async def last_send(thread_id: str, *, target, binary: str | None):
    """The frozen exact copy of the thread's last send for ``target``'s harness, or the case name when none
    can be made."""
    if target.harness == "native":
        return _native(thread_id, target)
    if binary is None:
        return "no_binary"
    cuts = await asyncio.to_thread(_cuts, thread_id)
    if not cuts:
        return "nothing_sent"
    if target.harness == "claude-code":
        return await _claude_code(thread_id, cuts, target, binary)
    if target.harness == "codex":
        return await _codex(thread_id, cuts, target)
    return f"harness_unsupported:{target.harness}"


def _native(thread_id: str, target):
    from core.fork_native_warm import capture_live_warm_source
    from core.native_last_send import last_send as held_send

    held = held_send(thread_id)
    if held is None:
        return "native_nothing_held"
    if held.provider_input_tokens is None or held.rendered_input_tokens is None:
        return "native_not_measured"
    return capture_live_warm_source(
        thread_id, None, messages=held.messages, tools=held.tools, reasoning_effort=held.reasoning_effort,
        preserve_thinking=target.preserve_thinking_default, provider_input_tokens=held.provider_input_tokens,
        rendered_input_tokens=held.rendered_input_tokens,
    )


def _cuts(thread_id: str) -> list:
    """The newest rows a copy may end on, newest first, each as (HistoryBoundary, DurableBoundaryMessage).

    A copy may end on a user row, an answer, or the last result of a step whose every call has its result;
    never on an assistant step with calls, nor at or after a step with a call still unanswered, nor on a
    message with no text saved yet, only thinking. The rows of one provider message are one step.
    """
    from core.fork_capture import provider_messages, warm_boundary
    from history.projection import render_portable_history
    from history.types import HistoryBoundary
    from infra.database import get_db

    db = get_db()
    try:
        projection = render_portable_history(thread_id, db=db, include_unfinished_turn=True)
    finally:
        db.close()
    rows = list(projection.messages)
    answered = {row.tool_call_id for row in rows if row.role == "tool" and row.tool_call_id}
    open_steps = [row.seq for row in rows if row.role == "assistant" and _call_ids(row) - answered]
    limit = min(open_steps, default=None)
    sent_in = provider_messages(rows)
    last_result = {sent_in.get(row.assistant_step_id): row.seq for row in rows if row.role == "tool"}
    with_text = {sent_in[row.message_id] for row in rows if row.role == "assistant" and row.content}
    cuts: list[tuple[HistoryBoundary, object]] = []
    for row in reversed(rows):
        if len(cuts) == NEWEST_CUTS:
            break
        if (limit is not None and row.seq >= limit) or row.role not in {"user", "assistant", "tool"}:
            continue
        if (row.role == "assistant" and (_call_ids(row) or sent_in[row.message_id] not in with_text)) or (
                row.role == "tool" and last_result.get(sent_in.get(row.assistant_step_id)) != row.seq):
            continue
        boundary = HistoryBoundary(thread_id, projection.history_epoch, row.seq, row.message_id)
        durable = warm_boundary(projection, boundary)
        if durable is not None:
            cuts.append((boundary, durable))
    return cuts


def _call_ids(row) -> set[str]:
    return {str(call["id"]) for call in (row.tool_calls or ()) if isinstance(call, dict) and call.get("id")}


async def _claude_code(thread_id: str, cuts: list, target, binary: str):
    from core import fork_cc
    from core.fork_cc_boundary import _boundary_prefix_bytes_from_path

    identity = await fork_cc._live_identity(thread_id) or await asyncio.to_thread(
        fork_cc._registered_identity, thread_id)
    if identity is None:
        return "no_session"
    provider_id, _invocation, _claude_dir, transcript = identity[:4]
    reason = "nothing_sent"
    for boundary, durable in cuts:
        try:
            cut = await asyncio.to_thread(_boundary_prefix_bytes_from_path, transcript, durable, provider_id)
        except OSError:
            return "transcript_unreadable"
        if isinstance(cut, int):
            return await fork_cc.capture_or_refusal(
                thread_id, boundary, target=target, binary=binary, prefix_bytes=cut)
        if not cut.startswith(_PASS_OVER):
            return cut
        reason = cut
    return reason


async def _codex(thread_id: str, cuts: list, target):
    from core import fork_codex
    from core.fork_codex_root import boundary_prefix_bytes, opening_send_prefix_bytes

    registered = await asyncio.to_thread(fork_codex._registered_rollout, thread_id)

    async def capture(boundary, prefix_bytes: int):
        return await fork_codex.capture_or_refusal(
            thread_id, boundary, target=target, prefix_bytes=prefix_bytes, measured=str(registered.rollout))

    reason = "nothing_sent"
    for boundary, durable in cuts:
        cut = await asyncio.to_thread(boundary_prefix_bytes, registered, durable)
        if isinstance(cut, int):
            return await capture(boundary, cut)
        if not cut.startswith(_PASS_OVER):
            return cut
        reason = cut
    # A memory save gives Codex a new session, whose file names none of the rows it was opened with. Until
    # its first reply is complete, what it was opened with is the last send.
    opening = await asyncio.to_thread(opening_send_prefix_bytes, registered)
    if isinstance(opening, int):
        return await capture(cuts[0][0], opening)
    return f"{reason},{opening}"


async def fork_request(cold, kind):
    """``cold`` with the exact copy of the agent's last send as its warm source, or the case's name when none
    can be made (``invoke`` decides what that start is). A native copy that doesn't fit the model is refused
    the way Claude Code's launch refuses one (``WarmForkUnusable``)."""
    source = await last_send(cold.thread_id, target=cold.target, binary=cold.binary)
    if isinstance(source, str):
        return source
    warm = replace(cold, warm_source=source)
    if cold.target.harness == "native":
        from core.fork_native import warm_input_fits

        from core.fork_types import WarmForkUnusable

        warm = replace(warm, reasoning_effort=source_effort(cold))
        if not await warm_input_fits(warm, kind=kind):
            raise WarmForkUnusable("native fork copy exceeds selected context window")
    return warm


def source_effort(request):
    from core.native_last_send import last_send as held_send

    held = held_send(request.thread_id)
    return held.reasoning_effort if held is not None else request.reasoning_effort


async def _launching(started, mode: str, case: str = "") -> None:
    """Tell ``started`` a launch is next; a callback that writes (the start note) is committed first."""
    result = started(mode, case)
    if inspect.isawaitable(result):
        await result


async def _cold(cold, kind, case: str, started, mode: str):
    if cold.cold_source is None:
        started("not_started", case)
        raise NoColdStart(case)
    logger.warning("{} fork {} starts cold, no exact copy: {}", kind.name, cold.fork_id, case)
    await _launching(started, mode, case)
    return cold


async def invoke(cold, cancel_event, kind, *, started=lambda mode, case="": None):
    """Run the fork from the agent's last send. Every refusal of a copy comes before the fork starts.

    A copy that changed before launch is taken again once; changed again, the fork starts cold. A copy of
    another account's send starts cold. Any other refusal (a copy that doesn't fit the model, a changed
    sign-in) is raised: a review fork then fails and goes back to its reviewer. Every cold start needs the
    request's cold source; without one it is refused (``NoColdStart``), so a side run, which carries none,
    never starts cold. ``started`` hears how each launch
    starts, 'warm', 'cold', 'cold_after_warm' or 'not_started', with the case that made it cold."""
    from core.fork_runtime import invoke_fork
    from core.fork_types import WARM_PREFIX_CHANGED, WarmForkUnusable

    retried = False
    while True:
        cold_launch = False
        try:
            request = await fork_request(cold, kind)
            if isinstance(request, str):
                request = await _cold(cold, kind, request, started, "cold")
            else:
                await _launching(started, "warm")
            cold_launch = request is cold
            return await invoke_fork(request, cancel_event, kind=kind)
        except WarmForkUnusable as refusal:
            reason = refusal.reason
            if cold_launch:
                raise  # a cold start's own refusal: there is no copy to leave out
            if reason == WARM_PREFIX_CHANGED and not retried:
                retried = True
                continue
            if reason not in (WARM_PREFIX_CHANGED, ANOTHER_ACCOUNT):
                raise
        await _cold(cold, kind, str(reason), started, "cold_after_warm")
        return await invoke_fork(cold, cancel_event, kind=kind)
