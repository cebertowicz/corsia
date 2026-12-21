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


# A stored tool-result row's metadata key saying its ``is_error`` was settled when the tool
# returned, so the row's content is not re-read. Written only for a typed result, including
# plain text ``settle_verdict_on_return`` typed by the prefix rule; a row without it was judged by
# the prefix rule when stored.
IS_ERROR_FROM_TOOL = "is_error_from_tool"


def is_error_from_tool(metadata: dict) -> bool:
    """Whether a stored row's ``is_error`` was settled when its tool returned."""
    return metadata.get(IS_ERROR_FROM_TOOL) is True


def is_error_result(result: object) -> bool:
    """Whether a CORSIA tool result reports failure.

    A typed result (``ToolResultText``) is taken at its word. Untyped text is
    failed when it starts with "Error". Settlement, dispatch outcomes, the harness bridges and the
    tool-row display all read a result's error state through this predicate.
    """
    failed = reported_failure(result)
    if failed is not None:
        return failed
    return isinstance(result, str) and result.startswith("Error")


def settle_verdict_on_return(
    execute: Callable[P, Coroutine[Any, Any, str]],
) -> Callable[P, Coroutine[Any, Any, str]]:
    """Type every plain text an async ``execute`` returns, with the verdict it already had.

    A return the tool already typed keeps its verdict. Any other plain text gets
    the prefix rule's verdict, failed when it starts with "Error", whoever wrote
    it: a tool that passes on outside content as plain text (a page's value,
    command output) still has that guess as its verdict until it types its own.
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
