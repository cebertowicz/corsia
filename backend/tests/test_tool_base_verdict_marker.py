"""Every tool's result is typed as it returns: ``Tool`` marks each ``execute`` a class defines itself.

A typed result keeps the verdict its tool gave it; plain text keeps the one the
prefix rule gives it; a result of another text type (credential-safe content,
a media read) passes through as it was returned (corsia#4149).
"""

from __future__ import annotations

from typing import Any

import pytest

from core.media_reads import MediaToolResult
from host_access.credential_sanitizer import CredentialSafeText
from infra.tool_result_errors import ToolResultText, is_error_result, reported_failure
from tools.base import Tool


class _Echo(Tool):
    """Returns whatever ``result`` it is handed."""

    name = "echo"
    description = "echo"
    parameters: dict[str, Any] = {"type": "object", "properties": {}}

    async def execute(self, **kwargs: Any) -> str:
        return kwargs["result"]


class _Inherits(_Echo):
    """Defines no ``execute`` of its own."""


class _Delegates(_Echo):
    """Returns what its parent's ``execute`` returned."""

    async def execute(self, **kwargs: Any) -> str:
        return await super().execute(**kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize(("text", "failed"), [("Error: no such page", True), ("3 files", False)])
async def test_plain_text_gets_the_verdict_the_prefix_rule_gave_it(text, failed):
    result = await _Echo().execute(result=text)

    assert result == text
    assert type(result) is ToolResultText
    assert reported_failure(result) is failed


@pytest.mark.asyncio
async def test_a_subclass_without_its_own_execute_uses_its_parents_marked_one():
    # (a) Nothing is added to a class that defines no execute; the inherited one is marked once.
    assert "execute" not in _Inherits.__dict__
    assert _Inherits.execute is _Echo.execute
    assert not hasattr(_Echo.execute.__wrapped__, "__wrapped__")

    result = await _Inherits().execute(result="Error: no such page")
    assert reported_failure(result) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_a_subclass_returning_its_parents_typed_result_keeps_that_verdict(failed):
    # (b) The parent typed "Error.log" itself; the subclass's own marker does not re-judge it.
    typed = ToolResultText("Error.log", failed=failed)

    result = await _Delegates().execute(result=typed)

    assert result == "Error.log"
    assert reported_failure(result) is failed
    assert is_error_result(result) is failed


@pytest.mark.asyncio
@pytest.mark.parametrize("make", [
    lambda: CredentialSafeText("Error: the build broke"),
    lambda: MediaToolResult("[Image: Error.png — image/png, 3B]", object()),
])
async def test_other_text_types_pass_through_untouched(make):
    # (c) Credential-safe content and a media read are returned as the same object.
    returned = make()

    result = await _Echo().execute(result=returned)

    assert result is returned
    assert type(result) is type(returned)


@pytest.mark.asyncio
async def test_a_typed_result_keeps_its_verdict():
    # (d) A tool that says it succeeded is taken at its word, whatever its first word is.
    result = await _Echo().execute(result=ToolResultText("Error budget: 3 left", failed=False))

    assert reported_failure(result) is False
    assert not is_error_result(result)


@pytest.mark.asyncio
async def test_a_result_that_is_not_text_is_returned_as_it_was():
    payload = {"error": "kept as data"}

    assert await _Echo().execute(result=payload) is payload
