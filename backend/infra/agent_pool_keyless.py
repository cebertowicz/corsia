"""DDGS search implementation, imported only by helper processes."""
from dataclasses import asdict
import sys

from tools.web_search_outcome import FAILED, REASON_NETWORK, REASON_PROVIDER, REASON_TIMEOUT, WORKS, SearchOutcome

def _engine_error(exc: Exception) -> BaseException:
    inner = exc.args[0] if exc.args else None
    return inner if isinstance(inner, BaseException) else exc


def run_search(query: str, count: int, timeout: int) -> dict:
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise ValueError("invalid keyless search timeout")
    from ddgs import DDGS, base  # noqa: F401
    from ddgs.exceptions import DDGSException, TimeoutException  # noqa: F401

    if hasattr(sys, "_is_gil_enabled") and not sys._is_gil_enabled():
        return {"fallback": "keyless helper did not enable the GIL"}
    return _search_and_classify(query, count, timeout)


def _search_and_classify(query: str, count: int, timeout: int) -> dict:
    from ddgs import DDGS, base  # noqa: F401
    from ddgs.exceptions import DDGSException, TimeoutException

    try:
        results = DDGS(timeout=timeout).text(query, max_results=count)
        items = [{"title": item.get("title", ""), "url": item.get("href", ""),
                  "description": item.get("body", "")} for item in results]
        return asdict(SearchOutcome(WORKS, results=items))
    except DDGSException as exc:
        if str(exc) == "No results found.":
            return asdict(SearchOutcome(WORKS, results=[]))
        engine = _engine_error(exc)
        reason = REASON_TIMEOUT if isinstance(exc, TimeoutException) or isinstance(engine, TimeoutException) else (
            REASON_NETWORK if engine.__cause__ else REASON_PROVIDER
        )
        return asdict(SearchOutcome(FAILED, reason))
