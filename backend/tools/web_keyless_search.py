"""Keyless web search in a helper process."""
import asyncio
import logging
import sys

from infra.agent_pool import _encode, _read_frame
from infra.agent_pool_worker import worker_environment
from tools.web_search_outcome import FAILED, REASON_TIMEOUT, SearchOutcome

# Bounds a hung outbound search; matches the existing keyless search limit.
TIMEOUT_SECONDS = 14
logger = logging.getLogger(__name__)


async def _drain_stderr(stream, tail):
    while chunk := await stream.read(4096):
        tail.extend(chunk)
        del tail[:-8192]


async def _reap(spawn, drain, tail):
    try:
        proc = await spawn
    except OSError:
        return
    if drain is None and proc.stderr is not None:
        drain = asyncio.create_task(_drain_stderr(proc.stderr, tail))
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await proc.wait()
    if drain is not None:
        await drain


async def _one_shot(payload: dict) -> dict:
    """Run one framed call and own its child through cancellation and reaping."""
    spawn = asyncio.create_task(asyncio.create_subprocess_exec(
        sys.executable, "-m", "infra.agent_pool_child", stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=worker_environment(),
    ))
    tail = bytearray()
    drain = None
    error = None
    try:
        proc = await asyncio.shield(spawn)
        if proc.stderr is not None:
            drain = asyncio.create_task(_drain_stderr(proc.stderr, tail))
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
        answer = result["payload"]
        if "fallback" in answer or "declined" in answer:
            raise ValueError(f"keyless child returned {'fallback' if 'fallback' in answer else 'declined'}")
        SearchOutcome(**answer)
        return answer
    except Exception as exc:
        error = exc
        case = "missing or incomplete frame" if isinstance(exc, asyncio.IncompleteReadError) else str(exc)
        raise RuntimeError(f"keyless child failed: {case}") from exc
    finally:
        cleanup = asyncio.create_task(_reap(spawn, drain, tail))
        interrupted = False
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                interrupted = True
        cleanup.result()
        if error is not None:
            logger.warning("Keyless child failed: %r; stderr tail: %s", error, tail.decode(errors="replace"))
        if interrupted:
            raise asyncio.CancelledError


async def keyless_search(query: str, count: int = 5) -> SearchOutcome:
    """Search once within the caller's existing timeout."""
    from infra import agent_pool_route

    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            payload = {"query": query, "count": count, "timeout": TIMEOUT_SECONDS}
            answer = agent_pool_route.FALLBACK
            if agent_pool_route.enabled():
                answer = await agent_pool_route.call(
                    "keyless_search", agent_pool_route.target_payload(**payload),
                    agent_id="web_search", thread_id="web_search"
                )
            if answer is agent_pool_route.FALLBACK:
                answer = await _one_shot(payload)
            if not isinstance(answer, dict):
                raise ValueError("non-dict keyless answer")
            if "fallback" in answer or "declined" in answer:
                raise ValueError(f"keyless child returned {'fallback' if 'fallback' in answer else 'declined'}")
            return SearchOutcome(**answer)
    except TimeoutError:
        return SearchOutcome(FAILED, REASON_TIMEOUT)
    except Exception as exc:
        logger.warning("Keyless search failed: %r", exc)
        raise RuntimeError(f"keyless search failed: {exc}") from exc
