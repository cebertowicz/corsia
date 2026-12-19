"""The one rule for whether a CORSIA tool result reports an error."""

from __future__ import annotations

import functools
from collections.abc import Callable, Coroutine
from typing import Any, ParamSpec

P = ParamSpec("P")


class ToolResultText(str):
    """A tool result's text carrying the tool's own verdict on whether it failed.

    Text to every consumer; ``failed`` is read by ``is_error_result``. Any
    rebuild of the string (concatenation, slicing, ``str()``, a regex
    substitution) returns a plain ``str`` without the flag, so a consumer that
    transforms a result and keeps its verdict rewraps it with ``carry_failure``.
    """

    failed: bool

    def __new__(cls, value: str, failed: bool) -> "ToolResultText":
        instance = super().__new__(cls, value)
        instance.failed = failed
        return instance

    def __getnewargs__(self) -> tuple[str, bool]:  # type: ignore[override]
        """Preserve the verdict across copy/pickle."""
        return str(self), self.failed


def reported_failure(result: object) -> bool | None:
    """The verdict a tool set on its own text result, or None when it set none."""
    failed = getattr(result, "failed", None) if isinstance(result, str) else None
    return failed if isinstance(failed, bool) else None


# A stored tool-result row's metadata key for the verdict its tool reported itself.
# Written only for a typed result; a row without it was judged by the prefix rule.
FAILURE_REPORTED = "failure_reported"


def stored_failure(metadata: dict) -> bool | None:
    """The verdict a stored row's tool reported itself, or None when its row has none."""
    failed = metadata.get(FAILURE_REPORTED)
    return failed if isinstance(failed, bool) else None


def is_error_result(result: object) -> bool:
    """Whether a CORSIA tool result reports failure.

    A tool that says whether it failed (``ToolResultText``) is taken at its
    word. Any other tool reports failure by returning text that starts with
    "Error". Settlement, dispatch outcomes, the harness bridges and the
    tool-row display all read a result's error state through this predicate.
    """
    failed = reported_failure(result)
    if failed is not None:
        return failed
    return isinstance(result, str) and result.startswith("Error")


def reports_own_failure(
    execute: Callable[P, Coroutine[Any, Any, str]],
) -> Callable[P, Coroutine[Any, Any, str]]:
    """Give every plain text an async ``execute`` returns the tool's own verdict.

    A return the tool already typed keeps its verdict. Any other plain text is
    text the tool authored itself (a refusal, a policy or exception message, a
    confirmation), and keeps the verdict the prefix rule gave it: failed when
    it starts with "Error".
    """

    @functools.wraps(execute)
    async def typed(*args: P.args, **kwargs: P.kwargs) -> str:
        result = await execute(*args, **kwargs)
        if type(result) is not str:
            return result
        return ToolResultText(result, failed=result.startswith("Error"))

    return typed


def carry_failure(source: object, text: Any) -> Any:
    """``text``, a transformed copy of ``source``, keeping the verdict ``source`` carried."""
    failed = reported_failure(source)
    if failed is None or type(text) is not str:
        return text
    return ToolResultText(text, failed)
