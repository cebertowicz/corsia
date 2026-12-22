"""google_workspace, the Messages tools and github_agent_account say when nothing was done, whatever their first word.

Their refusals mostly don't start with "Error", so the prefix rule read them as done
(corsia#4149): a gws command refused before it ran, Messages off a Mac, a GitHub CLI
install or sign-in that failed. Each now reports failed itself. gws's own output
reads done whatever it starts with; only its exit code fails it. Answers that did
their job without starting a new action (Messages waiting for the person, a move
to the trash, a sign-in waiting for its code) still read done.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from connections.account_errors import AccountError
from infra.tool_result_errors import is_error_result, reported_failure
from tests.messages_fixtures import make_chat_db
from tests.test_github_agent_account import BOT, PERSON, _signed_in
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


@pytest.mark.parametrize(("text", "next_step"), [
    (texts.NOT_A_MAC, "Tell the person if the task needs it."),
    (gws_messages.NO_PREVIEW, "Use a different command, or tell the person it can't be done here."),
    (gws_messages.CANT_UNDO, "Tell the person, who can decide whether to delete it in Google."),
    (gws_messages.NOT_FOUND, "Ask the person to reinstall CORSIA, which puts it back."),
    (gws_messages.NOT_SAVED.format(detail="not found"), "Fix the cause, then retry: not found"),
])
def test_each_newly_failed_refusal_names_its_next_step(text, next_step):
    # These read done before the typed verdict and carried no hint; failed, each needs its own next step.
    assert text.endswith(" " + next_step)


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


@pytest.mark.asyncio
async def test_a_delete_moved_to_the_trash_reads_done(tool, monkeypatch):
    use(monkeypatch, FakeGws(recorded("drive_delete"), {"drive files update": '{"id": "F1"}'}))

    result = await _call(monkeypatch, tool, {"args": ["drive", "files", "delete"],
                                             "params": {"fileId": "F1", "supportsAllDrives": True}})

    assert result == f'{gws_messages.TRASHED}\n{{"id": "F1"}}'
    _done(result)


@pytest.mark.asyncio
async def test_a_delete_whose_events_were_saved_first_reads_done(tool, workspace, monkeypatch):
    event = json.dumps({"id": "EV1", "summary": "Lunch"})
    use(monkeypatch, FakeGws(recorded("calendar_event_delete"),
                             lambda words: event if words[:3] == ["calendar", "events", "get"] else ""))

    result = await _call(monkeypatch, tool, {"args": ["calendar", "events", "delete"],
                                             "params": {"calendarId": "primary", "eventId": "EV1"}})

    [saved] = (workspace / "google-deletions" / "person@example.com").glob("*")
    assert result == gws_messages.SAVED_FIRST.format(where=saved.relative_to(workspace))
    _done(result)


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


@pytest.mark.asyncio
async def test_messages_added_and_waiting_for_the_person_reads_done(monkeypatch):
    from connections.messages import account
    from tools import messages_tools

    async def added(_thread_id):
        return {"state": "off"}, True

    monkeypatch.setattr(messages_db, "is_mac", lambda: True)
    # The CORSIA-thread check passes: run_in_db(conductor_user, ...) returns without raising.
    monkeypatch.setattr(messages_tools, "run_in_db", lambda function, *args: asyncio.sleep(0))
    monkeypatch.setattr(account, "connect", added)

    result = await _call(monkeypatch, messages_tools.MessagesConnectTool(), {})

    assert result == texts.WAITING  # its job was to add the row; the person turns it on
    _done(result)


@pytest.mark.asyncio
async def test_a_search_that_finds_nothing_reads_done(monkeypatch, tmp_path):
    from connections.messages import account
    from tools.messages_tools import MessagesSearchTool

    async def usable(_thread_id):
        return {"id": "messages-1"}

    monkeypatch.setattr(messages_db, "is_mac", lambda: True)
    monkeypatch.setattr(messages_db, "CHAT_DB", make_chat_db(tmp_path / "chat.db"))
    monkeypatch.setattr(account, "usable_for_thread", usable)

    result = await _call(monkeypatch, MessagesSearchTool(), {"query": "no text says this"})

    assert result == texts.NO_MATCH
    _done(result)


# --- github_agent_account --------------------------------------------------------


@pytest.mark.asyncio
async def test_a_failed_install_reads_failed_and_a_good_one_done(agent, monkeypatch):
    from tools import managed_runtime
    from tools.github_agent_account import GitHubAgentAccountTool

    def unavailable(_kind):
        raise managed_runtime.ManagedRuntimeError("download failed")

    monkeypatch.setattr(managed_runtime, "ensure_runtime", unavailable)
    result = await _call(monkeypatch, GitHubAgentAccountTool(), {"action": "install"})
    assert json.loads(result) == {  # still JSON: no hint appended
        "state": "failed", "reason": "download failed",
        "next": "retry install once; if it fails again, tell the person the reason",
    }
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
async def test_a_connect_waiting_for_its_code_reads_done(agent, monkeypatch):
    from connections import account_controls
    from tools.github_agent_account import GitHubAgentAccountTool

    connected = await _call(monkeypatch, GitHubAgentAccountTool(), {"action": "connect"})
    signin = json.loads(connected)["signin"]
    try:
        assert connected == json.dumps({"signin": {
            "account_id": signin["account_id"], "cause": None, "route": "browser", "status": "waiting",
            "user_code": "ABCD-1234", "verification_uri": "https://github.com/login/device",
        }}, sort_keys=True)
        _done(connected)
    finally:
        await account_controls.cancel_signin(signin["account_id"])


@pytest.mark.asyncio
async def test_a_connect_waiting_with_no_code_reads_failed_and_its_check_done(agent, monkeypatch):
    from connections import account_controls
    from tools import github_agent_account

    monkeypatch.setenv("LOGIN_MODE", "unrecognized")  # gh prints no device code
    monkeypatch.setattr(github_agent_account, "_PROMPT_SECONDS", 0.01)
    tool = github_agent_account.GitHubAgentAccountTool()

    connected = await _call(monkeypatch, tool, {"action": "connect"})
    signin = json.loads(connected)["signin"]
    try:
        assert connected == json.dumps({"signin": {
            "account_id": signin["account_id"], "cause": "prompt_unrecognized",
            "next": github_agent_account._PROMPT_NEXT, "route": "browser", "status": "waiting",
        }}, sort_keys=True)  # the person has nothing to enter; the JSON is as before
        _failed(connected)

        checked = await _call(monkeypatch, tool, {"action": "check"})  # only reports the same sign-in
        assert json.loads(checked)["signin"] == signin
        _done(checked)
    finally:
        await account_controls.cancel_signin(signin["account_id"])


@pytest.mark.asyncio
async def test_a_connect_again_once_a_late_code_arrived_reads_done(agent, monkeypatch, tmp_path):
    from connections import account_controls
    from tests.test_github_agent_account import _GH
    from tools import github_agent_account

    # gh prints its code only once the gate file exists, so the order is fixed, not timed.
    late = ("unrecognized) i=0; while [ ! -f \"$CODE_GATE\" ] && [ $i -lt 400 ]; do sleep 0.02; i=$((i+1)); done; "
            "echo \"! First copy your one-time code: ABCD-1234\";;")
    agent.gh.write_text(_GH.replace(
        "unrecognized) printf 'GitHub CLI is waiting for a browser response\\n' >&2;;", late))
    assert late in agent.gh.read_text()
    gate = tmp_path / "code-gate"
    monkeypatch.setenv("CODE_GATE", str(gate))
    monkeypatch.setenv("LOGIN_MODE", "unrecognized")
    monkeypatch.setattr(github_agent_account, "_PROMPT_SECONDS", 0.01)
    tool = github_agent_account.GitHubAgentAccountTool()

    first = await _call(monkeypatch, tool, {"action": "connect"})
    account_id = json.loads(first)["signin"]["account_id"]
    try:
        _failed(first)  # no code yet
        gate.write_text("")  # now gh prints it
        for _ in range(100):  # the sign-in's reader clears the cause once the code is printed
            if account_controls._SIGNINS[account_id].prompt is not None:
                break
            await asyncio.sleep(0.05)

        again = await _call(monkeypatch, tool, {"action": "connect"})

        assert again == json.dumps({"signin": {
            "account_id": account_id, "cause": None, "route": "browser", "status": "waiting",
            "user_code": "ABCD-1234", "verification_uri": "https://github.com/login/device",
        }}, sort_keys=True)
        _done(again)
    finally:
        await account_controls.cancel_signin(account_id)


@pytest.mark.asyncio
async def test_a_connect_whose_signin_finished_before_the_account_is_checked_reads_done(agent, monkeypatch):
    from connections import account_controls
    from tools.github_agent_account import GitHubAgentAccountTool

    prompt = account_controls.wait_for_prompt

    async def after_the_signin(account_id, *, timeout):
        # The person entered the code before the prompt was read.
        await asyncio.wait_for(asyncio.shield(account_controls._SIGNINS[account_id].task), 10)
        return await prompt(account_id, timeout=timeout)

    monkeypatch.setattr(account_controls, "wait_for_prompt", after_the_signin)
    agent.approve.write_text(BOT)

    connected = await _call(monkeypatch, GitHubAgentAccountTool(), {"action": "connect"})

    signin = json.loads(connected)["signin"]
    assert connected == json.dumps({"signin": {
        "account_id": signin["account_id"], "cause": None, "duplicate_of": None, "route": "browser",
        "status": "completed",
    }}, sort_keys=True)
    _done(connected)


@pytest.mark.asyncio
async def test_a_connect_with_two_account_rows_reads_failed(agent, monkeypatch):
    from infra.database import get_db
    from tools.github_agent_account import GitHubAgentAccountTool

    def two_rows():
        account = _signed_in()
        db = get_db()
        db.execute("INSERT INTO vendor_accounts (id,connection_id,name,source_home,runtime_home,state,identity_json,"
                   "created_at,updated_at) SELECT 'second',connection_id,'Second',source_home||'2',runtime_home||'2',"
                   "'signed_in','{}',created_at,updated_at FROM vendor_accounts WHERE id=?", (account["id"],))
        db.commit()

    await asyncio.to_thread(two_rows)

    connected = await _call(monkeypatch, GitHubAgentAccountTool(), {"action": "connect"})

    assert connected == json.dumps({
        "account_id": None, "cause": "multiple_accounts",
        "next": "ask the person to remove the extra agents' GitHub account, then connect", "state": "needs_auth",
    }, sort_keys=True)
    _failed(connected)

    # status and check report the same state as before, with no next step
    status = await _call(monkeypatch, GitHubAgentAccountTool(), {"action": "status"})
    assert status == json.dumps({"account_id": None, "cause": "multiple_accounts", "state": "needs_auth"},
                                sort_keys=True)
    checked = json.loads(await _call(monkeypatch, GitHubAgentAccountTool(), {"action": "check"}))
    assert "next" not in checked and checked["account"] == json.loads(status)


_RETRY = "retry connect once; if it fails again, read skill github (agent-account.md)"


@pytest.mark.asyncio
@pytest.mark.parametrize(("signin", "expected_next"), [
    ({"status": "cancelled", "cause": None}, "ask the person before starting it again"),
    ({"status": "refused", "cause": "github_signin_in_progress", "held_by": "other-account"},
     "another sign-in is already open; ask the person to finish or cancel it, then connect"),
    ({"status": "unavailable", "cause": "github_executable_missing"}, "install, then connect"),
    ({"status": "failed", "cause": "signin_timed_out"}, _RETRY),
    ({"status": "superseded", "cause": "account_changed"}, _RETRY),
    ({"status": "waiting", "cause": None}, _RETRY),  # no code yet, and no named cause
])
async def test_a_failed_connect_names_its_next_step_and_check_reports_the_signin_as_it_is(
    agent, monkeypatch, signin, expected_next,
):
    from connections import account_controls
    from tools.github_agent_account import GitHubAgentAccountTool

    answer = {"account_id": "agents", "route": "browser", **signin}

    async def started(_account_id, **_kwargs):
        return dict(answer)

    async def same(_account_id, **_kwargs):
        return dict(answer)

    monkeypatch.setattr(account_controls, "start_signin", started)
    monkeypatch.setattr(account_controls, "wait_for_prompt", same)
    monkeypatch.setattr(account_controls, "check_signin", same)

    connected = await _call(monkeypatch, GitHubAgentAccountTool(), {"action": "connect"})
    assert json.loads(connected) == {"signin": answer | {"next": expected_next}}
    _failed(connected)
    assert _HINT not in connected

    checked = await _call(monkeypatch, GitHubAgentAccountTool(), {"action": "check"})
    assert json.loads(checked)["signin"] == answer  # check is unchanged: no next is added
    _done(checked)


@pytest.mark.asyncio
async def test_a_connect_whose_cause_names_its_next_keeps_it(agent, monkeypatch):
    from connections import account_controls
    from tools import github_agent_account

    answer = {"account_id": "agents", "route": "browser", "status": "failed", "cause": "vendor_login_failed"}

    async def started(_account_id, **_kwargs):
        return dict(answer)

    monkeypatch.setattr(account_controls, "start_signin", started)

    connected = await _call(monkeypatch, github_agent_account.GitHubAgentAccountTool(), {"action": "connect"})

    assert json.loads(connected) == {"signin": answer | {"next": github_agent_account._LOGIN_FAILURE_NEXT}}
    _failed(connected)


@pytest.mark.asyncio
async def test_a_connect_that_must_sign_out_first_reads_failed(agent, monkeypatch):
    from connections import github_agent
    from tools.github_agent_account import GitHubAgentAccountTool

    account = await asyncio.to_thread(_signed_in, PERSON)  # the person's own login, in the agents' home
    await asyncio.to_thread(github_agent.verify_now)

    connected = await _call(monkeypatch, GitHubAgentAccountTool(), {"action": "connect"})

    assert connected == json.dumps({
        "account_id": account["id"], "cause": "person_account", "next": "sign_out, then connect as the agents' account",
        "state": "wrong_account",
    }, sort_keys=True)
    _failed(connected)


@pytest.mark.parametrize("status", [
    "waiting", "failed", "unavailable", "refused", "cancelled", "superseded", "a_new_status",
])
def test_a_connect_with_no_code_to_enter_and_no_finished_signin_reads_failed(status):
    from tools.github_agent_account import _failed as connect_failed

    assert connect_failed("connect", {"signin": {"status": status}})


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
