"""The saved-login check before the person's step: R9's refusal names browser_fill, and no row opens (cebertowicz/corsia#4213).

The page is a faked probe and the step store the password-guard tests' (test_browser_password_guard); the fill
integration uses the fill executor tests' world (test_browser_login_fill). "No row" means no step and no plan
write: _open_step, the only door to the person's Needs you list, is recorded and stays empty.
"""
from __future__ import annotations

import asyncio
import contextlib
import threading
from functools import partial
from types import SimpleNamespace

import pytest

from host_access import (
    browser_cdp, browser_control, browser_login_fill as fill, browser_login_ready, browser_pane_state,
    browser_saved_fills, browser_session_commands as commands, browser_step_lifecycle as lifecycle, browser_steps,
)
from host_access.browser_cdp import PasswordProbe
from host_access.browser_cli import CommandResult
from host_access.browser_session_state import BrowserSessionError
from infra import saved_login_fills, saved_login_results
from test_browser_login_fill import SITE, USER, world  # noqa: F401 - the fixture the ready one builds on
from test_browser_login_ready import THREAD as FILL_THREAD, ready  # noqa: F401 - the fixture with the real login
THREAD = "thread-guard"
ENDPOINT = "ws://127.0.0.1:9/devtools/page/T1"
PAGE = "ws://127.0.0.1:9/devtools/page/T1"


def _probe(visit: str = "visit-one", shown=frozenset({42}), address: str = "") -> PasswordProbe:
    return PasswordProbe(visit, "example.test", shown, target=PAGE, present_nodes=frozenset({42}),
                         shown_nodes=shown, address=address)


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    monkeypatch.setattr(lifecycle, "_step_row_state", lambda _node_id: None)
    for state in (lifecycle._steps, lifecycle._answers, lifecycle._sessions, lifecycle._probe_locks,
                  browser_control._guarded_visits, browser_saved_fills._saved_fills, browser_saved_fills._tried_fills):
        state.clear()
    browser_pane_state._panes.clear()
    yield
    for state in (lifecycle._steps, lifecycle._answers, lifecycle._sessions, lifecycle._probe_locks,
                  browser_control._guarded_visits, browser_saved_fills._saved_fills, browser_saved_fills._tried_fills):
        state.clear()
    browser_pane_state._panes.clear()


@pytest.fixture
def opened(monkeypatch) -> list:
    """Every step the lifecycle would open, recorded instead of written to the person's plan."""
    steps: list = []

    async def open_step(_thread_id, step):
        steps.append(step)
        lifecycle._steps[_thread_id] = step
        step.node_id = "recorded-step"

    async def settle_step(_thread_id, step):
        return None

    monkeypatch.setattr(lifecycle, "_open_step", open_step)
    monkeypatch.setattr(lifecycle, "_settle_step", settle_step)
    return steps


async def _lookup(*_args) -> tuple[str, str]:
    return (SITE, USER)


@pytest.mark.asyncio
async def test_a_probe_with_one_ready_login_is_refused_naming_the_fill_and_opens_no_row(opened):
    async def probe(_known):
        return _probe()

    with pytest.raises(BrowserSessionError) as refused:
        await browser_control.check_page_access(THREAD, probe, ("snapshot",), login_ready=_lookup)
    assert str(refused.value) == browser_control.PASSWORD_SAVED_LOGIN.format(site=SITE, username=USER)
    assert opened == [] and not lifecycle.has_step(THREAD)
    # The page's read guard is still recorded, as if the step had opened.
    assert browser_control._guarded_visits[THREAD]["visit-one"].seen_nodes == frozenset({42})

    async def hidden(_known):  # the field hidden: the guard, not a step or the lookup, refuses the script now
        return _probe(shown=frozenset())

    with pytest.raises(BrowserSessionError, match="has shown a password field"):
        await browser_control.check_page_access(THREAD, hidden, ("eval", "document.body.innerText"))


@pytest.mark.asyncio
async def test_a_declare_still_opens_the_step_and_never_reaches_the_lookup(opened):
    async def probe(_known):
        return _probe()

    # Today's hand-over: the declare opens the password step and tells the agent the page is the person's.
    # declare_person_step carries no saved-login lookup at all, so no ready login can turn it away.
    with pytest.raises(BrowserSessionError) as refused:
        await browser_control.declare_person_step(THREAD, probe, "Sign in to example.test yourself.")
    assert str(refused.value).startswith(browser_control.PASSWORD_PAGE)
    assert len(opened) == 1 and opened[0].visit == "visit-one"
    assert lifecycle.password_page(THREAD)


@pytest.mark.asyncio
async def test_a_fill_already_tried_on_this_visit_gives_todays_step_and_refusal(ready, opened):
    browser_saved_fills.mark_tried_fill(FILL_THREAD, None, "visit-one")

    async def probe(_known):
        return _probe()

    with pytest.raises(BrowserSessionError) as refused:
        await browser_control.check_page_access(
            FILL_THREAD, probe, ("snapshot",),
            login_ready=partial(browser_login_ready.ready_login, FILL_THREAD, ready.owner.runtime, None, ENDPOINT))
    assert str(refused.value).startswith(browser_control.PASSWORD_PAGE)
    assert [step.visit for step in opened] == ["visit-one"]


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [("tab",), ("tab", "list")])
async def test_a_tab_list_with_no_ready_login_keeps_its_own_refusal_and_opens_no_row(ready, opened, command):
    ready.grant = False  # the login is saved, but this agent may not fill it

    async def probe(_known):
        return _probe()

    lookup = partial(browser_login_ready.ready_login, FILL_THREAD, ready.owner.runtime, None, ENDPOINT)
    with pytest.raises(BrowserSessionError) as refused:
        await browser_control.check_page_access(FILL_THREAD, probe, command, login_ready=lookup)
    assert str(refused.value) == browser_control.PASSWORD_PAGE_NO_STEP
    assert opened == [] and not lifecycle.has_step(FILL_THREAD)
    assert browser_control._guarded_visits[FILL_THREAD]["visit-one"].seen_nodes == frozenset({42})


@pytest.mark.asyncio
async def test_a_tab_list_after_a_fill_tried_on_this_visit_never_names_the_fill_again(ready, opened):
    browser_saved_fills.mark_tried_fill(FILL_THREAD, None, "visit-one")

    async def probe(_known):
        return _probe()

    lookup = partial(browser_login_ready.ready_login, FILL_THREAD, ready.owner.runtime, None, ENDPOINT)
    with pytest.raises(BrowserSessionError) as refused:
        await browser_control.check_page_access(FILL_THREAD, probe, ("tab",), login_ready=lookup)
    assert str(refused.value) == browser_control.PASSWORD_PAGE_NO_STEP and opened == []


@pytest.mark.asyncio
async def test_the_lookup_is_not_called_for_anything_else(opened):
    calls: list[str] = []

    async def counting(_visit: str) -> tuple[str, str]:
        calls.append(_visit)
        return (SITE, USER)

    async def probe(_known):
        return _probe()

    # browser_open to another address leaves the page: today's R9 with no refusal text, no lookup.
    async def leaving(_known):
        return _probe(address="doc-1")
    await browser_control.check_page_access(THREAD, leaving, ("open", "https://other.test/"),
                                            login_ready=counting, navigation_url="https://other.test/")
    assert opened == []

    # A declined page: today's decline, no lookup, no step, for a tab list too.
    lifecycle._answers[THREAD] = {("password", "visit-one"): lifecycle.Answer(0, declined=True)}
    for command in (("snapshot",), ("tab",)):
        with pytest.raises(BrowserSessionError) as refused:
            await browser_control.check_page_access(THREAD, probe, command, login_ready=counting)
        assert str(refused.value) == browser_control.PASSWORD_DECLINED and opened == []

    # A page the person finished: today's R14 lets the command run, no lookup.
    lifecycle._answers[THREAD] = {("password", "visit-one"): lifecycle.Answer(1, nodes=frozenset({42}))}
    await browser_control.check_page_access(THREAD, probe, ("snapshot",), login_ready=counting)
    assert opened == []

    # A step already open: today's R7 refusal, no lookup, for a tab list too.
    lifecycle._steps[THREAD] = browser_steps.PasswordStep("visit-one", "example.test", PAGE)
    for command in (("snapshot",), ("tab",)):
        with pytest.raises(BrowserSessionError) as refused:
            await browser_control.check_page_access(THREAD, probe, command, login_ready=counting)
        assert str(refused.value).startswith(browser_control.PASSWORD_PAGE) and opened == []
    assert calls == []


@pytest.mark.asyncio
async def test_the_tried_mark_dies_when_the_guard_sees_another_visit(ready, opened):
    browser_saved_fills.mark_tried_fill(FILL_THREAD, "s1", "L1")
    lookup = partial(browser_login_ready.ready_login, FILL_THREAD, ready.owner.runtime, None, ENDPOINT)
    async def same(_known):
        return _probe(visit="L1")
    with pytest.raises(BrowserSessionError) as refused:
        await browser_control.check_page_access(FILL_THREAD, same, ("snapshot",), session="s1", login_ready=lookup)
    assert str(refused.value).startswith(browser_control.PASSWORD_PAGE)  # today's step on this visit
    assert ("s1", "L1") in browser_saved_fills._tried_fills.values()

    async def other(_known):
        return _probe(visit="L2", shown=frozenset())
    await browser_control.check_page_access(FILL_THREAD, other, ("snapshot",), session="s1", login_ready=lookup)
    assert browser_saved_fills._tried_fills == {}  # the page moved on: the mark is gone


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [("snapshot",), ("tab",), ("tab", "list")])
async def test_a_look_or_a_tab_list_then_the_fill_leaves_no_row_in_needs_you(ready, opened, command):
    """The success the repair is for: the agent is refused toward browser_fill, fills, and the person is never asked."""
    async def probe(_known):
        return _probe(shown=frozenset({7}))

    with pytest.raises(BrowserSessionError) as refused:
        await browser_control.check_page_access(
            FILL_THREAD, probe, command,
            login_ready=partial(browser_login_ready.ready_login, FILL_THREAD, ready.owner.runtime, None, ENDPOINT))
    assert str(refused.value) == browser_control.PASSWORD_SAVED_LOGIN.format(site=SITE, username=USER)
    assert opened == [] and not lifecycle.has_step(FILL_THREAD)

    text = await fill.fill_saved_login(FILL_THREAD, ready.login_id)
    assert text == saved_login_results.FILLED.format(site=SITE, username=USER)
    assert opened == [] and not lifecycle.has_step(FILL_THREAD)
    # The fill marked this page tried before it began, so a later command is never refused toward the fill again.
    assert ("s1", "L1") in browser_saved_fills._tried_fills.values()


@pytest.mark.asyncio
async def test_an_approval_ending_between_the_refusal_and_the_fill_asks_the_person(ready, monkeypatch, opened):
    async def probe(_known):
        return _probe(shown=frozenset({7}))

    with pytest.raises(BrowserSessionError) as refused:
        await browser_control.check_page_access(
            FILL_THREAD, probe, ("snapshot",),
            login_ready=partial(browser_login_ready.ready_login, FILL_THREAD, ready.owner.runtime, None, ENDPOINT))
    assert str(refused.value) == browser_control.PASSWORD_SAVED_LOGIN.format(site=SITE, username=USER)

    ready.grant = False  # the approval ends before the fill's own check
    monkeypatch.setattr(saved_login_fills, "_approvals", {})
    text = await fill.fill_saved_login(FILL_THREAD, ready.login_id)
    assert text == fill.ASKED.format(site=SITE, username=USER)
    assert opened == []


@pytest.mark.asyncio
async def test_run_action_wires_the_ready_lookup_into_the_guard(ready, monkeypatch):
    """The production route: a browser command reaches the page check with this thread's own saved-login lookup."""
    captured: dict = {}

    async def fake_access(_thread, _probe, _args, **kwargs):
        captured.update(kwargs)
        return browser_control.PageAccess(None, False, False)

    monkeypatch.setattr(browser_control, "check_page_access", fake_access)

    @contextlib.asynccontextmanager
    async def inert_history(*_args, **_kwargs):
        yield None

    monkeypatch.setattr(commands.browser_history, "after_history_move", inert_history)

    ready.owner.runtime.record.binding = None
    ready.owner.runtime.record.saved_sign_in = False

    async def admitted(_runtime, _args, *, lease_id, timeout):
        return CommandResult(0, "ok", ""), False

    ready.owner._run_admitted = admitted
    ready.owner._model_result = lambda result, _record: result.stdout
    ready.owner.session_identity = lambda _thread_id: "s1"

    await commands._run_action(ready.owner, ready.owner.runtime, FILL_THREAD, ("snapshot",), None, 30.0, False)
    assert captured["login_ready"] is not None
    assert await captured["login_ready"]("visit-one") == (SITE, USER)


async def _check_while(monkeypatch, during) -> str:
    """One snapshot whose real lookup reaches its browser command, where `during(command_lock)` runs.

    The command lock is taken as browser_sessions takes it: by each command, and by a close around end_session.
    """
    command_lock = asyncio.Lock()

    async def command():
        await during(command_lock)
        async with command_lock:
            return "ws://127.0.0.1:9/devtools/browser/B"

    async def endpoint(run, _message):
        return await run()

    async def probe(_known):
        return _probe(visit="L1")

    monkeypatch.setattr(browser_cdp, "browser_endpoint", endpoint)
    runtime = SimpleNamespace(record=SimpleNamespace(session="s1", site_profile=None))
    lookup = partial(browser_login_ready.ready_login, FILL_THREAD, runtime, command, ENDPOINT)
    with pytest.raises(BrowserSessionError) as refused:
        async with asyncio.timeout(5):  # far under the lookup's own limit: waiting on each other's lock fails here
            await browser_control.check_page_access(FILL_THREAD, probe, ("snapshot",), session="s1", login_ready=lookup)
    assert lifecycle._lookups == {}
    return str(refused.value)


@pytest.mark.asyncio
async def test_a_close_during_the_lookup_isnt_held_up_and_opens_no_step(ready, monkeypatch, opened):
    closing: list[asyncio.Task] = []

    async def closes(command_lock):
        holds = asyncio.Event()

        async def close():
            async with command_lock:
                holds.set()
                await commands.end_session(FILL_THREAD, "s1")

        closing.append(asyncio.create_task(close()))
        await holds.wait()

    assert await _check_while(monkeypatch, closes) == browser_control.BROWSER_CLOSED
    await closing[0]
    assert opened == [] and not lifecycle.has_step(FILL_THREAD) and FILL_THREAD not in lifecycle._sessions


@pytest.mark.asyncio
async def test_a_lookup_whose_own_command_ends_the_session_opens_no_step(ready, monkeypatch, opened):
    async def fails(command_lock):  # _run_admitted: a failed command reaps its browser under the command lock
        async with command_lock:
            await commands.end_session(FILL_THREAD, "s1")
        raise BrowserSessionError("reaped")

    assert await _check_while(monkeypatch, fails) == browser_control.BROWSER_CLOSED
    assert opened == [] and not lifecycle.has_step(FILL_THREAD)


@pytest.mark.asyncio
async def test_a_close_while_the_check_before_the_lookup_is_deciding_opens_no_step(ready, monkeypatch, opened):
    """The close arrives before the lookup starts: the first decision still holds the step lock, reading a row."""
    older = browser_steps.PasswordStep("L0", "example.test", PAGE, session="s1", node_id="older-step")
    lifecycle._steps[FILL_THREAD] = older
    lifecycle._sessions[FILL_THREAD] = "s1"
    reading, read_on, closing = threading.Event(), threading.Event(), []

    def row_state(_node_id):
        reading.set()
        assert read_on.wait(5)

    async def interrupted(*_args, **_kwargs):
        return None

    monkeypatch.setattr(lifecycle, "_step_row_state", row_state)
    monkeypatch.setattr(lifecycle, "_wake_interrupted", interrupted)

    async def closes_first():
        assert await asyncio.to_thread(reading.wait, 5)
        closing.append(asyncio.create_task(commands.end_session(FILL_THREAD, "s1")))
        while not lifecycle._probe_locks[FILL_THREAD]._waiters:  # until the close is waiting for the step lock
            await asyncio.sleep(0)
        read_on.set()

    async def gone(_command_lock):
        await closing[0]
        raise BrowserSessionError("the browser is no longer open")

    ordering = asyncio.create_task(closes_first())
    assert await _check_while(monkeypatch, gone) == browser_control.BROWSER_CLOSED
    await ordering
    assert opened == [] and not lifecycle.has_step(FILL_THREAD) and FILL_THREAD not in lifecycle._sessions


@pytest.mark.asyncio
async def test_a_close_queued_behind_the_second_decision_opens_no_step(opened):
    """The lookup has answered, and its decision is already waiting for the step lock when the browser closes."""
    tasks: list[asyncio.Task] = []

    async def lookup(_visit):
        lock = lifecycle._probe_locks[THREAD]
        await lock.acquire()  # another event is being decided

        async def closes_next():
            while len(lock._waiters or ()) < 1:  # until the second decision is waiting
                await asyncio.sleep(0)
            tasks.append(asyncio.create_task(commands.end_session(THREAD, "s1")))
            while len(lock._waiters or ()) < 2:  # and the close behind it
                await asyncio.sleep(0)
            lock.release()

        tasks.append(asyncio.create_task(closes_next()))

    async with asyncio.timeout(5):
        decision = await lifecycle.step_event(
            THREAD, lifecycle.Event("probe", _probe(), session="s1"), login_ready=lookup)
        for task in tasks:  # the first adds the close
            await task
    assert decision.refusal == "session_ended" and opened == []
    assert not lifecycle.has_step(THREAD) and THREAD not in lifecycle._sessions and lifecycle._lookups == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("visit", ["L1", "L2"])
async def test_a_step_opened_during_the_lookup_is_kept_and_refuses_as_today(ready, monkeypatch, opened, visit):
    """A pane's re-probe can open the step meanwhile, on this page or on a newer one this check never saw."""
    async def reprobes(_command_lock):
        await lifecycle.step_event(FILL_THREAD, lifecycle.Event("probe", _probe(visit=visit), session="s1"))

    assert (await _check_while(monkeypatch, reprobes)).startswith(browser_control.PASSWORD_PAGE)
    assert [step.visit for step in opened] == [visit]
    assert lifecycle._steps[FILL_THREAD] is opened[0]
