"""An agent's script runs on the tab CORSIA checked, and answers as agent-browser does."""
import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
import websockets

from host_access import browser_cli, browser_control, browser_wrapped_click
from host_access.browser_cli import render_model_result
from host_access.browser_session_state import BrowserSessionError

ADDRESS = "https://shop.example/basket"
CONTEXTS = [("frame-inside", True, "context-of-a-frame"), ("frame-1", False, "context-of-an-extension"), ("frame-1", True, "context-1")]


class Owner:
    """The session owner's part in a command: its admission, its lock and its count of work under way."""

    def __init__(self):
        self._active_commands, self.refusal = 0, None
        self.runtime = SimpleNamespace(command_lock=asyncio.Lock())

    def _assert_admitted(self, _runtime, _lease_id):
        if self.refusal:
            raise self.refusal

    async def _run_admitted(self, _runtime, args, **_kwargs):
        raise AssertionError(f"agent-browser was asked to run {args}")


@asynccontextmanager
async def _tab(answer, *, on_script=None, leaves=False, names_address=True, shows="document-1", contexts=CONTEXTS):
    """A tab's DevTools connection that gives ``answer`` to a script; the messages it was sent are in ``asked``.

    It shows the document ``shows``, and names ``contexts`` before it answers Runtime.enable, as Chrome does."""
    asked = []

    async def serve(socket):
        async for raw in socket:
            message = json.loads(raw)
            asked.append(message)
            if message["method"] == "Runtime.evaluate":
                if on_script:
                    on_script()
                if answer is None:
                    continue
                if answer == "closes":
                    return
                await socket.send(json.dumps({"id": message["id"], **answer}))
                if leaves:
                    return
                continue
            if message["method"] == "Runtime.enable":
                for frame, default, unique in contexts:
                    context = {"uniqueId": unique, "auxData": {"frameId": frame, "isDefault": default}}
                    await socket.send(json.dumps({"method": "Runtime.executionContextCreated", "params": {"context": context}}))
            if message["method"] == "Page.getFrameTree":
                tree = {"frame": {"id": "frame-1", "loaderId": shows, "url": ADDRESS}}
                await socket.send(json.dumps({"id": message["id"], "result": {"frameTree": tree}}))
            elif names_address or message["method"] != "Target.getTargetInfo":
                await socket.send(json.dumps({"id": message["id"], "result": {"targetInfo": {"url": ADDRESS}}}))

    async with websockets.serve(serve, "127.0.0.1", 0) as server:
        yield f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/devtools/page/1", asked


def _scripts(asked):
    return [message["params"] for message in asked if message["method"] == "Runtime.evaluate"]


async def _run(owner, endpoint, script="document.title", timeout=5, **held):
    return await browser_wrapped_click.click_or_run(owner, owner.runtime, None, endpoint, ("eval", script), lease_id=None,
                                                    timeout=timeout, **(held or {"document": "document-1"}))


def _value(value):
    return {"result": {"result": {"type": "object", "value": value}}}


def _thrown(**details):
    return {"result": {"result": {"type": "object"}, "exceptionDetails": details}}


@pytest.mark.asyncio
async def test_a_script_goes_to_the_checked_tab_and_never_through_agent_browser():
    owner = Owner()
    async with _tab(_value("Basket")) as (endpoint, asked):
        result, unfinished = await _run(owner, endpoint, "document.title")
    assert json.loads(result.stdout) == {"success": True, "data": {"origin": ADDRESS, "result": "Basket"}}
    assert (result.returncode, result.timed_out, unfinished) == (0, False, False)
    assert _scripts(asked) == [{"expression": "document.title", "returnByValue": True, "awaitPromise": True, "uniqueContextId": "context-1"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, shown", [
    (_value("two words"), "two words"),
    (_value({"a": [1, None]}), '{"a": [1, null]}'),
    (_value(False), "false"),
    ({"result": {"result": {"type": "undefined"}}}, "null"),
    ({"result": {"result": {"type": "number", "unserializableValue": "NaN"}}}, "null"),
    (_thrown(text="Uncaught", exception={"description": "Error: boom\n    at <anonymous>:1:7"}),
     "Error: agent-browser command failed: Evaluation error: Error: boom\n    at <anonymous>:1:7"),
    (_thrown(text="Uncaught (in promise)", exception={"type": "string", "value": "plain"}),
     "Error: agent-browser command failed: Evaluation error: Uncaught (in promise)"),
    ({"error": {"code": -32000, "message": "Object reference chain is too long"}},
     "Error: agent-browser command failed: CDP error (Runtime.evaluate): Object reference chain is too long"),
    ("closes", "Error: agent-browser command failed: CDP error (Runtime.evaluate): Inspected target navigated or closed"),
], ids=["text", "object", "false", "undefined", "not a number", "error", "thrown text", "refused by Chrome", "tab closes"])
async def test_the_agent_reads_what_agent_browser_would_have_said(answer, shown):
    async with _tab(answer) as (endpoint, _asked):
        result, _unfinished = await _run(Owner(), endpoint)
    assert render_model_result(result, redactions={}) == shown


@pytest.mark.asyncio
async def test_an_answer_of_several_megabytes_comes_back():
    async with _tab(_value("x" * 3_000_000)) as (endpoint, _asked):
        result, _unfinished = await _run(Owner(), endpoint)
    assert len(json.loads(result.stdout)["data"]["result"]) == 3_000_000


@pytest.mark.asyncio
async def test_a_tab_that_closes_after_its_answer_keeps_the_answer_and_names_no_address():
    async with _tab(_value("closed"), leaves=True) as (endpoint, _asked):
        result, _unfinished = await _run(Owner(), endpoint)
    assert json.loads(result.stdout)["data"] == {"origin": None, "result": "closed"}


@pytest.mark.asyncio
async def test_a_script_that_answered_keeps_its_answer_when_the_time_ends_before_the_address_is_read():
    async with _tab(_value("sent"), names_address=False) as (endpoint, asked):
        result, _unfinished = await _run(Owner(), endpoint, timeout=0.5)
    assert (result.timed_out, json.loads(result.stdout)["data"]) == (False, {"origin": None, "result": "sent"})
    assert len(_scripts(asked)) == 1


@pytest.mark.asyncio
async def test_a_script_that_never_ends_stops_waiting_at_the_commands_limit():
    owner = Owner()
    async with _tab(None) as (endpoint, _asked):
        result, _unfinished = await _run(owner, endpoint, timeout=0.2)
    assert result.timed_out
    assert render_model_result(result, redactions={}) == f"Error: {browser_cli.BROWSER_BUSY}"
    assert (owner._active_commands, owner.runtime.command_lock.locked()) == (0, False)


@pytest.mark.asyncio
async def test_a_script_counts_as_work_under_way_and_holds_the_sessions_lock():
    owner, seen = Owner(), []
    async with _tab(_value(1), on_script=lambda: seen.append((owner._active_commands, owner.runtime.command_lock.locked()))) as (endpoint, _asked):
        await _run(owner, endpoint)
    assert seen == [(1, True)]
    assert (owner._active_commands, owner.runtime.command_lock.locked()) == (0, False)


@pytest.mark.asyncio
async def test_a_session_that_is_closing_runs_no_script():
    owner = Owner()
    owner.refusal = BrowserSessionError("browser session admission is closed")
    async with _tab(_value(1)) as (endpoint, asked):
        with pytest.raises(BrowserSessionError, match="admission is closed") as refused:
            await _run(owner, endpoint)
    assert (asked, refused.value.may_have_run) == ([], False)


@pytest.mark.asyncio
async def test_a_checked_tab_that_has_gone_refuses_the_script_and_says_it_never_ran():
    async with _tab(_value(1)) as (endpoint, _asked):
        pass
    with pytest.raises(BrowserSessionError) as refused:
        await _run(Owner(), endpoint)
    assert (str(refused.value), refused.value.may_have_run) == (browser_control.PAGE_CHECK_FAILED, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("shows, contexts, document", [
    ("document-2", CONTEXTS, "document-1"),
    ("document-1", CONTEXTS[:2], "document-1"),
    ("document-1", CONTEXTS, ""),
    ("", CONTEXTS, ""),
], ids=["another document", "no context of the page's own", "no document was checked", "neither names its document"])
async def test_a_script_is_never_sent_unless_the_tab_shows_the_checked_document(shows, contexts, document):
    async with _tab(_value("Basket"), shows=shows, contexts=contexts) as (endpoint, asked):
        with pytest.raises(BrowserSessionError) as refused:
            await _run(Owner(), endpoint, document=document)
    assert _scripts(asked) == []
    assert (str(refused.value), refused.value.may_have_run) == (browser_control.PAGE_CHECK_FAILED, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("says", [
    {"code": -32602, "message": "uniqueContextId not found"},
    {"code": -32000, "message": "Cannot find context with specified id"},
], ids=["its page is gone", "Chrome keeps its page for Back"])
async def test_a_document_that_goes_as_the_script_is_sent_refuses_it_in_the_checks_own_words(says):
    async with _tab({"error": says}) as (endpoint, _asked):
        with pytest.raises(BrowserSessionError) as refused:
            await _run(Owner(), endpoint)
    assert (str(refused.value), refused.value.may_have_run) == (browser_control.PAGE_CHECK_FAILED, False)


@pytest.mark.asyncio
async def test_an_opens_own_move_runs_whatever_the_tab_shows():
    async with _tab(_value("navigating"), shows="document-2") as (endpoint, asked):
        await _run(Owner(), endpoint, document=None)
    assert _scripts(asked) == [{"expression": "document.title", "returnByValue": True, "awaitPromise": True}]
