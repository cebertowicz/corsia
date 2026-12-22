"""google_workspace, the Messages tools and github_agent_account say when nothing was done, whatever their first word.

Their refusals mostly don't start with "Error", so the prefix rule read them as done
(corsia#4149): a gws command refused before it ran, Messages off a Mac, a GitHub CLI
install or sign-in that failed. Each now reports failed itself. gws's own output
reads done whatever it starts with; only its exit code fails it.
"""

from __future__ import annotations

import json

import pytest

from connections.account_errors import AccountError
from infra.tool_result_errors import is_error_result, reported_failure
from tests.test_github_agent_account import agent as agent
from tests.test_google_workspace import FakeGws, recorded, use
from tests.test_google_workspace import tool as tool
from tests.test_google_workspace import workspace as workspace
from tools import gws_messages, messages_db
from tools import google_workspace as gw
from tools import messages_texts as texts
from tools.gws_run import Completed, GwsUnavailable

_HINT = "Analyze the error above"


async def _call(monkeypatch, tool, params: dict) -> str:
    """One call through ``ToolRegistry.execute``; thread identity and the reply reminder are faked."""
    from tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(tool)

    async def _context(self):
        return {"id": "thread-CUR", "project_id": None}, None

    async def _reminder(result, _name, _params):
        return result

    monkeypatch.setattr(ToolRegistry, "_load_thread_context", _context)
    monkeypatch.setattr("tools.registry.remind_current_turn", _reminder)
    return await registry.execute(tool.name, params)


def _failed(result: str) -> None:
    assert reported_failure(result) is True
    assert is_error_result(result)


def _done(result: str) -> None:
    assert reported_failure(result) is False
    assert not is_error_result(result)


# --- google_workspace ------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(("preview", "args", "expected"), [
    ("gmail_send_helper", ["gmail", "+send"], gws_messages.MAIL),
    ("drive_empty_trash", ["drive", "files", "emptyTrash"], gws_messages.TRASH),
    ("docs_delete_unguarded", ["docs", "documents", "batchUpdate"], gws_messages.DOCS_GUARD),
    ("drive_list", ["auth", "login"], gws_messages.NO_PREVIEW),
    ("drive_list", ["drive", "files", "get", "--output", "x"], gws_messages.PATHS),
])
async def test_a_gws_command_refused_before_it_runs_reads_failed(tool, monkeypatch, preview, args, expected):
    fake = use(monkeypatch, FakeGws(recorded(preview)))

    result = await _call(monkeypatch, tool, {"args": args})

    assert result == expected  # the text is unchanged
    assert not expected.startswith("Error")  # the case the prefix rule got wrong
    _failed(result)
    assert _HINT not in result  # google_workspace names its own remedy
    assert fake.real_runs() == []


@pytest.mark.asyncio
async def test_a_preview_that_prints_no_request_reads_failed(tool, monkeypatch):
    use(monkeypatch, FakeGws("{}"))

    result = await _call(monkeypatch, tool, {"args": ["calendar", "+agenda"]})

    assert result == gws_messages.NO_PREVIEW
    _failed(result)


@pytest.mark.asyncio
async def test_a_missing_gws_and_an_unsaved_delete_read_failed(tool, monkeypatch):
    async def missing(words, **kwargs):
        raise GwsUnavailable(gws_messages.NOT_FOUND)

    monkeypatch.setattr(gw, "run_gws", missing)
    result = await _call(monkeypatch, tool, {"args": ["drive", "files", "list"]})
    assert result == gws_messages.NOT_FOUND
    _failed(result)

    use(monkeypatch, FakeGws(recorded("calendar_event_delete"), Completed(1, "", "not found")))
    result = await _call(monkeypatch, tool, {"args": ["calendar", "events", "delete"]})
    assert result == gws_messages.NOT_SAVED.format(detail="not found")
    _failed(result)


@pytest.mark.asyncio
async def test_an_account_refusal_reads_failed(tool, monkeypatch):
    def refuse(selector, thread_id):
        raise AccountError("Google isn't connected. Call google_connect and give the person the link.")

    monkeypatch.setattr(gw, "_account", refuse)
    use(monkeypatch, FakeGws(recorded("drive_list")))

    result = await _call(monkeypatch, tool, {"args": ["drive", "files", "list"]})

    assert result.startswith("Google isn't connected.")
    _failed(result)


@pytest.mark.asyncio
async def test_gws_output_that_starts_with_error_reads_done(tool, monkeypatch):
    cell = "Error rate,3%"
    use(monkeypatch, FakeGws(recorded("sheets_update"), cell))

    result = await _call(monkeypatch, tool, {"args": ["sheets", "spreadsheets", "values"]})

    assert result == cell  # the text is unchanged, and no hint is added
    _done(result)


@pytest.mark.asyncio
async def test_a_gws_command_that_exits_non_zero_still_reads_failed(tool, monkeypatch):
    use(monkeypatch, FakeGws(recorded("calendar_insert"), Completed(2, "", "quota exceeded")))

    result = await _call(monkeypatch, tool, {"args": ["calendar", "events", "insert"]})

    assert result.startswith("Error: ")
    _failed(result)


# --- Messages --------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "params"), [
    ("messages_chats", {}),
    ("messages_read", {"chat_id": "1"}),
    ("messages_search", {"query": "a"}),
    ("messages_connect", {}),
    ("messages_draft", {"chat_id": "1", "body": "hi"}),
    ("messages_send", {"draft_id": "d1", "revision": "r1"}),
])
async def test_every_messages_tool_off_a_mac_reads_failed(monkeypatch, name, params):
    from tools.messages_draft_tools import MessagesDraftTool, MessagesSendTool
    from tools.messages_tools import MessagesChatsTool, MessagesConnectTool, MessagesReadTool, MessagesSearchTool

    tools = {tool.name: tool for tool in (
        MessagesChatsTool(), MessagesReadTool(), MessagesSearchTool(), MessagesConnectTool(),
        MessagesDraftTool(), MessagesSendTool(),
    )}
    monkeypatch.setattr(messages_db, "is_mac", lambda: False)

    result = await _call(monkeypatch, tools[name], params)

    assert result == texts.NOT_A_MAC
    _failed(result)
    assert _HINT not in result


# --- github_agent_account --------------------------------------------------------


@pytest.mark.asyncio
async def test_a_failed_install_reads_failed_and_a_good_one_done(agent, monkeypatch):
    from tools import managed_runtime
    from tools.github_agent_account import GitHubAgentAccountTool

    def unavailable(_kind):
        raise managed_runtime.ManagedRuntimeError("download failed")

    monkeypatch.setattr(managed_runtime, "ensure_runtime", unavailable)
    result = await _call(monkeypatch, GitHubAgentAccountTool(), {"action": "install"})
    assert json.loads(result) == {"state": "failed", "reason": "download failed"}  # still JSON: no hint appended
    _failed(result)

    monkeypatch.setattr(managed_runtime, "ensure_runtime", lambda _kind: agent.gh)
    result = await _call(monkeypatch, GitHubAgentAccountTool(), {"action": "install"})
    assert json.loads(result)["state"] == "installed"
    _done(result)


@pytest.mark.asyncio
async def test_a_connect_whose_login_exits_reads_failed_and_its_check_done(agent, monkeypatch):
    from tools import github_agent_account

    monkeypatch.setenv("LOGIN_MODE", "early_exit")
    tool = github_agent_account.GitHubAgentAccountTool()

    connected = await _call(monkeypatch, tool, {"action": "connect"})
    assert json.loads(connected)["signin"]["status"] == "failed"
    _failed(connected)

    checked = await _call(monkeypatch, tool, {"action": "check"})  # a check reports the sign-in; it did its job
    assert json.loads(checked)["signin"]["status"] == "failed"
    _done(checked)


@pytest.mark.asyncio
async def test_status_reads_done_whatever_the_account_state(agent, monkeypatch):
    from tools.github_agent_account import GitHubAgentAccountTool

    result = await _call(monkeypatch, GitHubAgentAccountTool(), {"action": "status"})

    assert json.loads(result)["state"] != "ready"
    _done(result)


@pytest.mark.asyncio
async def test_an_unknown_action_still_reads_failed_and_names_its_fix(agent, monkeypatch):
    from tools.github_agent_account import GitHubAgentAccountTool

    result = await _call(monkeypatch, GitHubAgentAccountTool(), {"action": "nope"})

    # The registry refuses it before the tool runs; that refusal lists the actions, so no hint follows it.
    assert result.startswith("Error: Invalid parameters for tool 'github_agent_account': action must be one of")
    assert is_error_result(result)
    assert _HINT not in result
