"""Connected-app tools and the web tools say whether they failed; their text's first word does not.

Each call runs through ``ToolRegistry.execute`` with its real stamping, credential
redaction, connected-app observation and reply reminder, then reads the verdict
the way a consumer does: in memory, in the stored row, and on reload.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.turn_core import TurnIdentity
from infra.tool_result_errors import is_error_result, reported_failure
from tools.mcp_stamp import result_stamp

_REMOTE = {"url": "https://mcp.example.com/v1/"}
_STAMP = {"mcp_app": "https://mcp.example.com", "mcp_tool": "search_issues"}
# A connected app's successful answer that happens to start with "Error".
_ERROR_TEXT = "Error: rate limit reached at 10:02 (from the issue body)"
THREAD = "typed-mcp-web-thread"
# The registry's generic hint, added to a failed result unless its tool's errors describe themselves.
_HINT = "\n\n[Analyze the error above and try a different approach.]"


def _wrapper(output: str = "result text", *, is_error: bool = False):
    from tools.mcp import MCPToolWrapper

    definition = SimpleNamespace(
        name="search_issues", description="upstream tool", inputSchema={"type": "object", "properties": {}},
    )
    session = SimpleNamespace(
        call_tool=AsyncMock(return_value=SimpleNamespace(content=[output], isError=is_error)),
    )
    return MCPToolWrapper(session, "alias", definition, config=_REMOTE, app_id="app-1")


class _Seen:
    """What the registry's connected-app observation and reply reminder decided."""

    def __init__(self) -> None:
        self.observed_is_error: list[bool] = []
        self.event_identity_read = False


def _run(monkeypatch, tool, params: dict | None = None, *, turn: str, remind: bool = True) -> tuple[str, _Seen]:
    """One call through ``ToolRegistry.execute``; only identity, gates and the DB reads are faked."""
    from events import connectors
    from infra import state
    from registry import tool_result_observation
    from tools import post_update_reminder
    from tools.registry import ToolRegistry

    seen = _Seen()

    async def context():
        return {"id": THREAD, "user_id": "user-1"}, None

    async def run_the_tool(tool, _name, model_params, _execution_params, _thread_context):
        return await tool.execute(**model_params)

    async def none(*_args):
        return None

    async def wants(*_args, **_kwargs):
        return remind

    def observe(_thread, _tool, _args, _content, *, is_error, **_kwargs):
        seen.observed_is_error.append(is_error)
        return ["[observer notice]"], None

    def registered():
        seen.event_identity_read = True
        return []

    registry = ToolRegistry()
    registry.register(tool)
    monkeypatch.setattr(registry, "_load_thread_context", context)
    monkeypatch.setattr(registry, "_authorized_execute", run_the_tool)
    monkeypatch.setattr(registry, "_restart_drain_refusal", none)
    monkeypatch.setattr("tools.registry.mcp_reach_refusal", none)
    monkeypatch.setattr(post_update_reminder, "run_in_db", wants)
    monkeypatch.setattr(tool_result_observation, "observe_with_warning", observe)
    monkeypatch.setattr(connectors, "registered_connectors", registered)
    thread = state._current_thread_id.set(THREAD)
    identity = state._current_turn_identity.set(TurnIdentity(turn, 1))
    try:
        result = asyncio.run(registry.execute(tool.name, params or {}))
    finally:
        state._current_turn_identity.reset(identity)
        state._current_thread_id.reset(thread)
    return result, seen


# --- connected apps -----------------------------------------------------------


def test_a_connected_app_s_success_starting_with_error_is_not_a_failed_call(isolated_db, monkeypatch):
    from tools.post_update_reminder import REMINDER

    result, seen = _run(monkeypatch, _wrapper(_ERROR_TEXT), turn="typed-mcp-error-text")

    assert result.startswith(_ERROR_TEXT + "\n\n[observer notice]")
    assert result_stamp(result) == _STAMP
    assert is_error_result(result) is False
    assert reported_failure(result) is False
    # The observation, the event-identity record and the reminder read the same verdict.
    assert seen.observed_is_error == [False]
    assert seen.event_identity_read is True
    assert result.endswith(REMINDER)


def test_a_connected_app_s_is_error_answer_is_still_a_failed_call(isolated_db, monkeypatch):
    from tools.post_update_reminder import REMINDER_FIRST_LINE

    result, seen = _run(monkeypatch, _wrapper("upstream said no", is_error=True), turn="typed-mcp-is-error")

    assert result.startswith("Error: upstream said no")
    assert result_stamp(result) == _STAMP
    assert is_error_result(result) is True
    assert seen.observed_is_error == [True]
    assert seen.event_identity_read is False
    assert REMINDER_FIRST_LINE not in result
    assert _HINT not in result  # a connected app's errors describe themselves


def test_a_connected_app_s_ordinary_answer_is_a_success_with_its_stamp(isolated_db, monkeypatch):
    from tools.post_update_reminder import REMINDER

    result, seen = _run(monkeypatch, _wrapper("three issues found"), turn="typed-mcp-ordinary")

    assert result.startswith("three issues found")
    assert result_stamp(result) == _STAMP
    assert is_error_result(result) is False
    assert seen.observed_is_error == [False]
    assert result.endswith(REMINDER)


def test_a_connected_app_refusal_keeps_the_prefix_verdict(isolated_db, monkeypatch):
    wrapper = _wrapper()
    wrapper._session.call_tool.side_effect = RuntimeError("upstream failed")

    result, _seen = _run(monkeypatch, wrapper, turn="typed-mcp-refusal")

    assert result.startswith("Error: MCP tool")
    assert result_stamp(result) == _STAMP
    assert is_error_result(result) is True


def test_the_stamp_and_the_verdict_survive_copy():
    import copy
    import pickle

    from tools.mcp_stamp import ConnectedAppResult

    typed = ConnectedAppResult(_ERROR_TEXT, dict(_STAMP), failed=False)
    untyped = ConnectedAppResult("Error: x", dict(_STAMP))
    for clone in (copy.copy(typed), copy.deepcopy(typed), pickle.loads(pickle.dumps(typed))):
        assert (result_stamp(clone), reported_failure(clone)) == (_STAMP, False)
    # A stamped result that set no verdict keeps the prefix rule.
    assert reported_failure(pickle.loads(pickle.dumps(untyped))) is None
    assert is_error_result(untyped) is True


# --- web tools ----------------------------------------------------------------


def _no_key(monkeypatch):
    monkeypatch.setattr("infra.key_store.resolve_builtin", lambda _name: None)


@pytest.mark.parametrize(("outcome", "first_line", "failed"), [
    (("failed", "network"), "Web search failed: network.", True),
    (("key_refused", None), "Web search: key refused.", True),
    (("works", None), "No results for: q", False),
])
def test_web_search_says_whether_it_failed(isolated_db, monkeypatch, outcome, first_line, failed):
    from tools import web
    from tools.web_search_outcome import SearchOutcome

    _no_key(monkeypatch)
    monkeypatch.setattr(web, "keyless_search", AsyncMock(return_value=SearchOutcome(*outcome)))

    result, _seen = _run(monkeypatch, web.WebSearchTool(), {"query": "q"}, turn=f"typed-search-{outcome[0]}")

    assert result.splitlines()[0] == first_line
    assert is_error_result(result) is failed
    if failed:
        # The text agents' instructions key on arrives exactly as the tool wrote it.
        assert result == first_line
        assert reported_failure(result) is True


def test_web_search_results_are_a_success(isolated_db, monkeypatch):
    from tools import web
    from tools.web_search_outcome import WORKS, SearchOutcome

    _no_key(monkeypatch)
    hit = SearchOutcome(WORKS, results=[{"title": "Error: a page title", "url": "https://x"}])
    monkeypatch.setattr(web, "keyless_search", AsyncMock(return_value=hit))

    result, _seen = _run(monkeypatch, web.WebSearchTool(), {"query": "q"}, turn="typed-search-results")

    assert result.startswith("Results for: q")
    assert is_error_result(result) is False


def test_a_web_search_key_store_error_is_still_a_failed_call(isolated_db, monkeypatch):
    from infra.key_store import KeyStoreError
    from tools import web

    def broken(_name):
        raise KeyStoreError("saved keys are unreadable")

    monkeypatch.setattr("infra.key_store.resolve_builtin", broken)

    result, _seen = _run(monkeypatch, web.WebSearchTool(), {"query": "q"}, turn="typed-search-keystore")

    assert result == "Error: saved keys are unreadable"
    assert is_error_result(result) is True


@pytest.mark.parametrize("tool_class", ["WebSearchTool", "WebFetchTool"])
def test_a_web_tool_s_invalid_parameters_carry_no_generic_hint(isolated_db, monkeypatch, tool_class):
    from tools import web

    tool = getattr(web, tool_class)()
    result, _seen = _run(monkeypatch, tool, {}, turn=f"typed-invalid-{tool.name}")

    assert result.startswith(f"Error: Invalid parameters for tool '{tool.name}'")
    assert _HINT not in result
    assert is_error_result(result) is True


class _Client:
    """An ``httpx.AsyncClient`` stand-in: one canned answer or one raised error, no network."""

    answer: object = None

    def __init__(self, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def get(self, url, **_kwargs):
        import httpx

        if isinstance(self.answer, Exception):
            raise self.answer
        return httpx.Response(200, headers={"content-type": "text/plain"}, text=self.answer,
                              request=httpx.Request("GET", url))


@pytest.mark.parametrize(("url", "answer", "error"), [
    ("ftp://example.com/file", None, "URL validation failed: Only http/https allowed, got 'ftp'"),
    ("https://example.com/", ConnectionError("connection refused"), "connection refused"),
])
def test_a_web_fetch_error_is_a_failed_call(isolated_db, monkeypatch, url, answer, error):
    from tools import web

    client = type("Client", (_Client,), {"answer": answer})
    monkeypatch.setattr(web.httpx, "AsyncClient", client)

    result, _seen = _run(monkeypatch, web.WebFetchTool(), {"url": url}, turn=f"typed-fetch-{url[:3]}")

    # The tool's JSON arrives unchanged, with nothing after it.
    assert result == json.dumps({"error": error, "url": url}, ensure_ascii=False)
    assert is_error_result(result) is True
    assert reported_failure(result) is True


def test_a_fetched_page_starting_with_error_is_a_success(isolated_db, monkeypatch):
    from tools import web

    page = "Error: this page's text starts with Error"
    monkeypatch.setattr(web.httpx, "AsyncClient", type("Client", (_Client,), {"answer": page}))

    result, _seen = _run(monkeypatch, web.WebFetchTool(), {"url": "https://example.com/"}, turn="typed-fetch-page")

    body = json.loads(result.split("\n\n[CORSIA reminder", 1)[0])
    assert body["text"] == page and "error" not in body
    assert _HINT not in result
    assert is_error_result(result) is False


# --- the stored row, on the native path and the harness path ------------------

STEP, CALL = "typed-mcp-web-step", "typed-mcp-web-call"
_TURN = TurnIdentity("typed-mcp-web-turn", 1)


@pytest.fixture
def native_step(isolated_db, monkeypatch):
    """One running native Turn whose Step declares one call to ``name``."""
    from core import step_handler
    from infra import database
    from infra.queries import insert_message

    def declare(name: str, arguments: dict):
        with database.write_transaction(None, scope="seed_mcp_web_typed_failure_test") as db:
            db.execute(
                "INSERT INTO threads (id,user_id,title,model,created_at,updated_at) "
                f"VALUES ('{THREAD}','fixture-user','t','test/model','t','t')",
            )
            db.execute(
                "INSERT INTO active_turns "
                "(id,thread_id,execution_epoch,model,status,started_at,boot_epoch) "
                f"VALUES ('{_TURN.turn_id}','{THREAD}',0,'test/model','running','t','fixture-boot')",
            )
            insert_message(THREAD, "user", "look it up", {"turn_id": _TURN.turn_id}, db=db)
            insert_message(THREAD, "assistant", "", {"turn_id": _TURN.turn_id, "llm_tool_calls": [{
                "id": CALL, "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }]}, msg_id=STEP, db=db)

        async def broadcast(_frame):
            return None

        async def run_job(function, *args, **kwargs):
            return function(*args, **kwargs)

        monkeypatch.setattr(step_handler, "run_in_db", run_job)
        handler = step_handler.StepHandler(THREAD, {"model": "test/model"}, broadcast, _TURN.turn_id)
        handler.bind_turn_identity(_TURN)
        handler.tool_step_id = STEP
        handler.tool_calls = [{"id": CALL, "name": name, "args": json.dumps(arguments), "result": None}]
        return handler

    return declare


def _stored_row() -> tuple[str, dict]:
    from infra import database

    db = database.get_db()
    try:
        [row] = db.execute(
            "SELECT content,metadata FROM messages WHERE thread_id=? AND role='tool'", (THREAD,),
        ).fetchall()
    finally:
        db.close()
    return row["content"], json.loads(row["metadata"])


def _reload_outcome(name: str, arguments: dict) -> str | None:
    from tools.tool_display import settled_display_call

    content, metadata = _stored_row()
    return settled_display_call({"name": name, "args": dict(arguments)}, content, metadata).get("outcome")


def test_the_stored_connected_app_row_for_error_shaped_text_is_not_an_error(native_step, monkeypatch):
    wrapper = _wrapper(_ERROR_TEXT)
    handler = native_step(wrapper.name, {})
    result, _seen = _run(monkeypatch, wrapper, turn="typed-mcp-stored", remind=False)

    portable = asyncio.run(handler.handle("tool_complete", {"id": CALL, "name": wrapper.name, "result": result}))

    metadata = _stored_row()[1]
    assert "is_error" not in metadata and metadata["is_error_from_tool"] is True
    assert {key: metadata[key] for key in _STAMP} == _STAMP
    assert portable.is_error is False
    assert _reload_outcome(wrapper.name, {}) == "done"


def test_the_stored_web_fetch_error_row_reads_failed(native_step, monkeypatch):
    from tools import web

    arguments = {"url": "ftp://example.com/file"}
    handler = native_step("web_fetch", arguments)
    result, _seen = _run(monkeypatch, web.WebFetchTool(), arguments, turn="typed-fetch-stored", remind=False)

    asyncio.run(handler.handle("tool_complete", {"id": CALL, "name": "web_fetch", "result": result}))

    content, metadata = _stored_row()
    assert content == json.dumps(
        {"error": "URL validation failed: Only http/https allowed, got 'ftp'", "url": arguments["url"]},
        ensure_ascii=False,
    )
    assert metadata["is_error"] is True and metadata["is_error_from_tool"] is True
    assert _reload_outcome("web_fetch", arguments) == "failed"


def test_the_harness_row_for_a_connected_app_s_error_shaped_text_reads_done(native_step, monkeypatch):
    from subagents.harness_tool_bridge import _persist_delivery
    from tools.tool_display import SettledResult, project_tool_display

    wrapper = _wrapper(_ERROR_TEXT)
    native_step(wrapper.name, {})
    result, _seen = _run(monkeypatch, wrapper, turn="typed-mcp-harness", remind=False)

    delivery = _persist_delivery(
        thread_id=THREAD, turn_identity=_TURN, invocation_id="typed-mcp-invocation",
        provider_tool_call_id=CALL, assistant_step_id=STEP, name=wrapper.name,
        arguments={}, content=result,
    )

    assert project_tool_display(wrapper.name, {}, SettledResult.from_result(delivery)).outcome == "done"
    assert _reload_outcome(wrapper.name, {}) == "done"
    assert {key: _stored_row()[1][key] for key in _STAMP} == _STAMP
