"""Keyless web search in the helper pool, with a serialized fallback."""

import asyncio
import traceback
from dataclasses import asdict

from tools.html_parse_lock import HTML_PARSE_LOCK
from tools.web_search_outcome import FAILED, REASON_NETWORK, REASON_PROVIDER, REASON_TIMEOUT, WORKS, SearchOutcome

TIMEOUT_SECONDS = 14
FALLBACK_BACKEND = "duckduckgo"


def _search(query: str, count: int, backend: str | None = None) -> list[dict[str, str]]:
    from ddgs import DDGS
    from ddgs.exceptions import DDGSException

    try:
        kwargs: dict[str, int | str] = {"max_results": count}
        if backend is not None:
            kwargs["backend"] = backend
        results = DDGS(timeout=TIMEOUT_SECONDS).text(query, **kwargs)
    except DDGSException as exc:
        if str(exc) == "No results found.":
            return []
        raise
    return [{"title": item.get("title", ""), "url": item.get("href", ""),
             "description": item.get("body", "")} for item in results]


def _run_search(query: str, count: int, backend: str | None = None, *, require_gil: bool = False) -> dict:
    """Classify inside the executing process; never send an exception traceback across it."""
    import sys
    from ddgs.exceptions import DDGSException, TimeoutException

    # DDGS loads its engine base lazily; load it before checking the helper's GIL.
    if require_gil:
        from ddgs import base  # noqa: F401
    if require_gil and hasattr(sys, "_is_gil_enabled") and not sys._is_gil_enabled():
        return {"fallback": "keyless helper did not enable the GIL"}
    try:
        return asdict(SearchOutcome(WORKS, results=_search(query, count, backend)))
    except DDGSException as exc:
        engine = _engine_error(exc)
        reason = REASON_TIMEOUT if isinstance(exc, TimeoutException) or isinstance(engine, TimeoutException) else (
            REASON_NETWORK if engine.__cause__ else REASON_PROVIDER
        )
        return asdict(SearchOutcome(FAILED, reason))


def _fallback(query: str, count: int) -> dict:
    # DDGS auto runs several engines on separate threads. Explicitly select one
    # while holding the same lock used by page extraction. A missing name would
    # silently fall back to auto in DDGS, so refuse before invoking it.
    failure = None
    with HTML_PARSE_LOCK:
        from ddgs.engines import ENGINES
        if FALLBACK_BACKEND not in ENGINES.get("text", {}):
            return asdict(SearchOutcome(FAILED, REASON_PROVIDER))
        try:
            return _run_search(query, count, FALLBACK_BACKEND)
        except Exception as exc:
            traceback.clear_frames(exc.__traceback__)
            exc.__traceback__ = None
            failure = exc
    assert failure is not None
    raise failure


async def keyless_search(query: str, count: int = 5) -> SearchOutcome:
    """Search once; a timeout bounds the caller's wait, as before."""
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
                answer = await asyncio.to_thread(_fallback, query, count)
            return SearchOutcome(**answer)
    except TimeoutError:
        return SearchOutcome(FAILED, REASON_TIMEOUT)


def _engine_error(exc: Exception) -> BaseException:
    """DDGS wraps the last engine's exception as its first argument."""
    inner = exc.args[0] if exc.args else None
    return inner if isinstance(inner, BaseException) else exc
