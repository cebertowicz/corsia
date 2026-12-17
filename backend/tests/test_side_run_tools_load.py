"""A side run reads the schemas of its own tools with ``tools_load``, and nothing else through it.

A warm side run carries its agent's tool list, where the comment tools are only named in the
``tools_load`` index; loading one answers as a foreground load does and leaves the tool list and the
copied prefix as they were.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND, SIDE_RUN_TOOL_ALLOWLIST
from doceditor import page_claims
from infra.database import get_db
from page_claim_helpers import side_run_page
from prompts.comment_side_run import TOOL_REFUSAL


@pytest.fixture
def side_run(isolated_db, monkeypatch):
    """A side run holding its page, its request, and the full tool registry a foreground agent has."""
    from subagents.harness_tool_bridge import build_tool_registry

    monkeypatch.setattr(page_claims, "start_side_run", lambda *_args: None)
    db = get_db()
    try:
        _artifact, _root, _page, fork_id = side_run_page(db)
    finally:
        db.close()
    request = SimpleNamespace(fork_id=fork_id, thread_id="owner", working_dir="/workspace", turn_identity=None,
                              target=SimpleNamespace(catalog_id="test"), instruction="Work the page")
    return request, build_tool_registry()


def _load(request, registry, arguments: dict) -> str:
    from core.fork_tools import execute_fork_tool

    return asyncio.run(execute_fork_tool(
        COMMENT_SIDE_RUN_KIND, request, registry, asyncio.Event(), "tools_load", arguments))


def _foreground(registry, arguments: dict) -> str:
    """The same load made by the agent's main run."""
    from infra import state

    async def load() -> str:
        token = state._current_thread_id.set("owner")
        try:
            return await registry.execute("tools_load", arguments)
        finally:
            state._current_thread_id.reset(token)

    return asyncio.run(load())


def _loaded(result: str) -> list[str]:
    return [schema["name"] for schema in json.loads(result.split("\n", 1)[1].split("\n")[0])]


def test_a_side_run_loads_a_comment_tool_s_schema_exactly_as_a_foreground_load_does(side_run):
    request, registry = side_run
    foreground = _foreground(registry, {"names": ["doc_comment_update"]})

    result = _load(request, registry, {"names": ["doc_comment_update"]})

    assert result == foreground
    assert _loaded(result) == ["doc_comment_update"]


@pytest.mark.parametrize("arguments", [
    {"names": ["write_file"]},
    {"names": ["doc_comment_update", "delegate_task"]},
    {"server": "github"},
    {"pack": "browser"},
])
def test_a_load_reaching_past_the_side_run_s_own_tools_gets_the_general_refusal(side_run, arguments):
    request, registry = side_run

    assert _load(request, registry, arguments) == TOOL_REFUSAL


@pytest.mark.parametrize("arguments", [
    {"names": "bash"},
    {"names": ["bash"], "extra": True},
    {"pack": 3},
    {},
])
def test_a_malformed_load_is_answered_by_the_tool_s_own_check_and_loads_nothing(side_run, arguments):
    from infra.tool_result_errors import is_error_result

    request, registry = side_run

    result = _load(request, registry, arguments)

    assert is_error_result(result)
    assert "Loaded" not in result and '"name"' not in result


def test_a_pack_loads_only_the_side_run_s_own_tools_in_it(side_run):
    from tools.catalog import pack_members

    request, registry = side_run
    own = [name for name in pack_members()["documents"] if name in SIDE_RUN_TOOL_ALLOWLIST]
    assert "doc_comment_update" in own and set(pack_members()["documents"]) - set(own)

    result = _load(request, registry, {"pack": "documents"})

    assert _loaded(result) == own
    assert result == _foreground(registry, {"names": own})


def test_a_load_leaves_every_harness_s_tool_list_and_the_copied_prefix_as_they_were(side_run, monkeypatch):
    """The schema comes back as a tool result: Native's next request starts with the same messages and the
    same tools; the Claude Code bridge serves the same frozen list; Codex rebuilds the same list."""
    from core import fork_native_tools
    from core.fork_cc_bridge import definitions
    from core.fork_codex import _fork_tools
    from core.fork_native import _messages_and_tools
    from core.fork_native_warm import NativeWarmSource
    from infra import state
    from llm.router import LLMResponse, ToolCallRequest
    from tools.catalog import advertised_tool_definitions

    request, registry = side_run
    live = advertised_tool_definitions(registry)
    prefix = ({"role": "system", "content": "Original prefix"}, {"role": "user", "content": "Source turn"})
    request.warm_source = NativeWarmSource("owner", None, prefix, live, "test", 0, 0)
    request.tool_registry = registry
    messages, tools, _ = asyncio.run(_messages_and_tools(request, SimpleNamespace(tools=registry), COMMENT_SIDE_RUN_KIND))
    sent = json.dumps(messages, separators=(",", ":"))
    advertised = json.dumps(tools, separators=(",", ":"))
    handle = SimpleNamespace(request=request, tool_registry=registry, kind=COMMENT_SIDE_RUN_KIND)
    cc, codex = json.dumps(definitions(handle)), json.dumps(_fork_tools(request, "/workspace", COMMENT_SIDE_RUN_KIND)[1])

    async def fits(*_args):
        return True

    monkeypatch.setattr(fork_native_tools, "input_fits_off_loop", fits)
    call = ToolCallRequest(id="load", name="tools_load", arguments={"names": ["doc_comment_update"]})
    token = state._current_thread_id.set("owner")
    try:
        assert asyncio.run(fork_native_tools.run_tool_calls(
            SimpleNamespace(tools=registry), LLMResponse(content="", tool_calls=[call]), messages, asyncio.Event(),
            request, tools, kind=COMMENT_SIDE_RUN_KIND))
    finally:
        state._current_thread_id.reset(token)

    assert _loaded(messages[-1]["content"]) == ["doc_comment_update"]
    assert json.dumps(messages[:len(json.loads(sent))], separators=(",", ":")) == sent
    assert json.dumps(tools, separators=(",", ":")) == advertised == json.dumps(live, separators=(",", ":"))
    assert json.dumps(definitions(handle)) == cc
    assert json.dumps(_fork_tools(request, "/workspace", COMMENT_SIDE_RUN_KIND)[1]) == codex
