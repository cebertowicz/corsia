"""What an agent reads when a connected app answers in a format its tool did not declare (#4568).

A real client session talks to a real server in memory, so an upgrade of the
client library that rewords its errors fails here.
"""

from __future__ import annotations

import pytest
from mcp import types
from mcp.server.lowlevel import Server
from mcp.shared.memory import create_connected_server_and_client_session

from tools.mcp import MCPToolWrapper

DOWN = "server unavailable or protocol failed; check the MCP service and configuration"
ANSWERED = (
    "Error: MCP tool 'mcp_app_add': the server answered, but its result failed the check against the tool's "
    "declared format; the call may already have taken effect, so check before calling it again."
)
SUM = {"type": "object", "properties": {"sum": {"type": "integer"}}, "required": ["sum"]}


async def _call(schema: dict, structured: dict | None) -> tuple[str, int]:
    """Call one tool that declares ``schema`` and returns ``structured``; also say how often it ran."""
    server: Server = Server("app")
    tool = types.Tool(name="add", inputSchema={"type": "object"}, outputSchema=schema)
    ran = 0

    async def list_tools(_request):
        return types.ServerResult(types.ListToolsResult(tools=[tool]))

    async def call_tool(_request):
        nonlocal ran
        ran += 1
        return types.ServerResult(types.CallToolResult(
            content=[types.TextContent(type="text", text="private server text")], structuredContent=structured,
        ))

    server.request_handlers[types.ListToolsRequest] = list_tools
    server.request_handlers[types.CallToolRequest] = call_tool
    async with create_connected_server_and_client_session(server) as session:
        return str(await MCPToolWrapper(session, "app", tool).execute()), ran


@pytest.mark.asyncio
@pytest.mark.parametrize(("schema", "structured"), [
    pytest.param(SUM, {"sum": "five"}, id="wrong type"),
    pytest.param(SUM, None, id="no structured result"),
    pytest.param({"type": "no-such-type"}, {"sum": 5}, id="declared format is itself invalid"),
])
async def test_a_result_that_fails_its_format_check_says_the_app_answered(schema, structured) -> None:
    assert await _call(schema, structured) == (ANSWERED, 1)


@pytest.mark.asyncio
async def test_a_result_in_its_declared_format_is_returned() -> None:
    assert await _call(SUM, {"sum": 5}) == ("private server text", 1)


@pytest.mark.parametrize("error", [
    ConnectionRefusedError(),
    RuntimeError("Unsupported protocol version from the server: 1"),
    RuntimeError("Event loop is closed"),
])
def test_other_failures_still_read_as_the_server_being_unavailable(error) -> None:
    from tools.mcp_config import safe_error

    assert safe_error(error) == DOWN
