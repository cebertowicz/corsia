"""The saved-fill session limit is decided when a command's turn comes, for a saved login and a saved item.

The fill runs as written against the stub page of its own test file, and the command goes through the real agent
command path (`browser_session_commands.run`) and page guard. The page then shows a later document, so only the
session limit can refuse the command.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from host_access import (
    browser_cdp, browser_cli, browser_control, browser_item_fill, browser_login_fill, browser_pane_state,
    browser_saved_fills, browser_session_commands,
)
from host_access.browser_cdp import PasswordProbe
from host_access.browser_session_state import BrowserRuntime, BrowserSessionError, BrowserSessionRecord
from tests import test_browser_item_fill as item_tests, test_browser_login_fill as login_tests
from tests.test_browser_item_fill import world as item_world  # noqa: F401 - a fixture, by name
from tests.test_browser_login_fill import world as login_world  # noqa: F401 - a fixture, by name


@pytest.fixture(params=["login", "item"])
def filling(request, monkeypatch):
    """One kind of fill, its thread, and a browser that records each command it runs."""
    w = request.getfixturevalue(f"{request.param}_world")
    if request.param == "item":
        item_tests._grant()
        thread, fill = item_tests.THREAD, lambda: browser_item_fill.fill_saved_item(item_tests.THREAD, item_tests.NAME, "@e5")
    else:
        thread, fill = login_tests.THREAD, lambda: browser_login_fill.fill_saved_login(login_tests.THREAD, w.login_id)
    runtime, ran = BrowserRuntime(BrowserSessionRecord(thread, "s1", binding=object())), []

    async def run_admitted(_runtime, args, **_kwargs):
        ran.append(tuple(args))
        return browser_cli.CommandResult(0, "ok", ""), False

    async def command(_owner, _runtime, _lease, args, _timeout):
        return (await run_admitted(_runtime, args))[0]

    async def later_page(_endpoint, _known):
        return PasswordProbe("a-later-document", "example.com", frozenset(), "target-1", present_nodes=frozenset(),
                             shown_nodes=frozenset())

    async def finished(*_args):
        return None

    w.owner.runtime, w.owner._queued_actions = runtime, 0
    w.owner._native = SimpleNamespace(version="0.31.3")
    w.owner._run_admitted = run_admitted
    w.owner._model_result = lambda result, _record: result.stdout
    w.owner.session_identity = lambda _thread: runtime.record.session
    monkeypatch.setattr(browser_session_commands, "_command", command)
    monkeypatch.setattr(browser_cli, "check_local_mode", lambda _args: {})
    monkeypatch.setattr(browser_cdp, "page_password_probe", later_page)
    monkeypatch.setattr(browser_pane_state, "has_pane", lambda _thread: False)
    monkeypatch.setattr(browser_pane_state, "agent_acted", lambda _thread: None)
    monkeypatch.setattr(browser_pane_state, "page_command_starting", lambda *_args: None)
    monkeypatch.setattr(browser_pane_state, "page_command_finished", finished)
    yield SimpleNamespace(owner=w.owner, thread=thread, fill=fill, ran=ran, monkeypatch=monkeypatch)
    browser_control._guarded_visits.pop(thread, None)


async def _sent_during_the_fill(filling, args: tuple[str, ...]) -> asyncio.Task[str]:
    """Run the fill, sending `args` once it holds the browser, and return the command's finished task."""
    sent: list[asyncio.Task[str]] = []

    async def endpoint(_command):
        if not sent:
            assert filling.owner.runtime.action_lock.locked()
            sent.append(asyncio.create_task(browser_session_commands.run(
                filling.owner, filling.thread, args, lease_id=None, timeout=5, show_window=None, session="s1")))
            while not filling.owner._queued_actions and not sent[0].done():
                await asyncio.sleep(0.001)
            assert not sent[0].done() and not browser_saved_fills.saved_fill_session(filling.thread, "s1")
        return "ws://127.0.0.1:9/devtools/page/T1"

    filling.monkeypatch.setattr(browser_cdp, "page_endpoint", endpoint)
    await filling.fill()
    assert browser_saved_fills.saved_fill_session(filling.thread, "s1")
    await asyncio.wait(sent)
    return sent[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [("eval", "1"), ("get", "text", "@e1"), ("network", "route", "**/*")], ids=lambda a: a[0])
async def test_a_command_sent_during_a_fill_meets_the_limit_the_fill_set(filling, args):
    sent = await _sent_during_the_fill(filling, args)
    assert isinstance(sent.exception(), BrowserSessionError)
    assert str(sent.exception()) == browser_saved_fills.SAVED_FILL_SESSION_REFUSED
    assert args not in filling.ran


@pytest.mark.asyncio
async def test_a_listed_command_sent_during_a_fill_still_runs(filling):
    sent = await _sent_during_the_fill(filling, ("get", "title"))
    assert sent.result() == "ok" and ("get", "title") in filling.ran
