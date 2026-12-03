"""Keyless web search in a helper process."""
import asyncio
import sys

from infra.agent_pool import _encode, _read_frame
from infra.agent_pool_worker import worker_environment
from tools.web_search_outcome import FAILED, REASON_PROVIDER, REASON_TIMEOUT, SearchOutcome

TIMEOUT_SECONDS = 14


async def _reap(spawn):
    try:
        proc = await spawn
    except OSError:
        return
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await proc.communicate()


async def _one_shot(payload: dict) -> dict:
    """Run one framed call and own its child through cancellation and reaping."""
    spawn = asyncio.create_task(asyncio.create_subprocess_exec(
        sys.executable, "-m", "infra.agent_pool_child", stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=worker_environment(),
    ))
    try:
        proc = await asyncio.shield(spawn)
        if proc.stdin is None or proc.stdout is None:
            raise RuntimeError("worker pipes unavailable")
        ready = await _read_frame(proc.stdout)
        if (set(ready) != {"version", "type", "priority"} or ready["version"] != 1
                or ready["type"] != "ready" or ready["priority"] not in ("lowered", "permission_denied", "failed")):
            raise ValueError("invalid worker readiness")
        identity = {"call_id": "keyless", "agent_id": "web_search", "thread_id": "web_search"}
        proc.stdin.write(_encode({"version": 1, "type": "call", "identity": identity,
                                  "operation": "keyless_search", "payload": payload}))
        await proc.stdin.drain()
        result = await _read_frame(proc.stdout)
        if (result.get("version") != 1 or result.get("type") != "result"
                or result.get("identity") != identity or not isinstance(result.get("payload"), dict)):
            raise ValueError("invalid worker result")
        return result["payload"]
    finally:
        cleanup = asyncio.create_task(_reap(spawn))
        interrupted = False
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                interrupted = True
        cleanup.result()
        if interrupted:
            raise asyncio.CancelledError


async def keyless_search(query: str, count: int = 5) -> SearchOutcome:
    """Search once within the caller's existing timeout."""
    from infra import agent_pool_route

    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            answer = agent_pool_route.FALLBACK
            if agent_pool_route.enabled():
                payload = agent_pool_route.target_payload(query=query, count=count)
                answer = await agent_pool_route.call(
                    "keyless_search", payload, agent_id="web_search", thread_id="web_search"
                )
            if answer is agent_pool_route.FALLBACK:
                answer = await _one_shot({"query": query, "count": count})
            if not isinstance(answer, dict) or "fallback" in answer or "declined" in answer:
                return SearchOutcome(FAILED, REASON_PROVIDER)
            return SearchOutcome(**answer)
    except TimeoutError:
        return SearchOutcome(FAILED, REASON_TIMEOUT)
    except (OSError, ValueError, TypeError, RuntimeError):
        return SearchOutcome(FAILED, REASON_PROVIDER)
