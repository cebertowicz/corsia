"""Start a disposable fork warm, on the agent's cached provider prefix, or cold.

One choice for each fork kind that may start warm: the document review fork and the comment side run.
A warm start resumes the agent's own provider session cut at its last finished turn: Claude Code from
the transcript prefix and Codex from the rollout prefix, each frozen with its digest and re-checked at
launch, so the fork's prefix is byte for byte the agent's. The cut is the agent's last finished turn, so a
turn still running only appends after it. The fork keeps the agent's tool list, so the cached prefix
holds, and its kind's allowlist refuses other calls when they are made. Native never
starts warm here: its warm prefix exists only inside the agent's own live loop, so capture refuses it.
Anything that rules warm out leaves the request as given, which is the cold start.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta


def _cold_only(request, warm_within_seconds: int | None, while_running: bool) -> bool:
    from connections.account_policy import thread_binding
    from core.artifact_review_runtime import has_running_turn
    from infra.database import get_db
    from infra.time import utc_now

    db = get_db()
    try:
        if has_running_turn(db, request.thread_id):
            # A running turn keeps calling the provider, so its cache counts as live.
            if not while_running:
                return True
        elif warm_within_seconds is not None:
            cutoff = (utc_now() - timedelta(seconds=warm_within_seconds)).isoformat()
            if db.execute(
                "SELECT 1 FROM active_turns WHERE thread_id=? AND ended_at>? LIMIT 1",
                (request.thread_id, cutoff),
            ).fetchone() is None:
                return True
        # The warm source is the agent's live session on the thread's bound account;
        # a fork that rolled over to another account starts cold instead.
        if request.vendor_account_id is None:
            return False
        binding = thread_binding(request.thread_id, request.target.harness, db=db)
        return binding is not None and str(binding["account_id"]) != request.vendor_account_id
    finally:
        db.close()


async def warm_or_cold(
    request, kind, *, warm_within_seconds: int | None = None, while_running: bool = False,
):
    """The request with the agent's warm source when one can be used, else the request as given.

    Cold when the agent has a running turn (unless ``while_running``), when ``warm_within_seconds`` is
    given, no turn is running and the agent's last turn ended longer ago than that, when the fork's
    account is not the thread's bound one, when the harness can't capture a prefix (native, or nothing
    to cut at), when Claude Code has no tool configuration to resume with, or when a native prefix would
    not fit.
    """
    from core.fork_render import capture_warm_fork_source

    if await asyncio.to_thread(_cold_only, request, warm_within_seconds, while_running):
        return request
    source = await capture_warm_fork_source(
        request.thread_id, request.cold_source.projection.sealed_boundary, target=request.target,
        binary=request.binary, reasoning_effort=request.reasoning_effort,
    )
    if source is None:
        return request
    if request.target.harness == "claude-code" and not source.invocation.mcp_config:
        return request
    warm = replace(request, warm_source=source)
    if request.target.harness == "native":
        from core.fork_native import warm_input_fits

        if not await warm_input_fits(warm, kind=kind):
            return request
    return warm
