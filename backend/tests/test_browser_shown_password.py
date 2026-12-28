"""A page visit on which any check saw a shown password field keeps to the commands allowed after a finished sign-in.

These run the real page check, step transitions and re-probe. The page is a stand-in, and so is the plan row, except in
the tests that take the person-step tests' `plan`, which writes real rows.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
from functools import partial

import pytest

from host_access import browser_control, browser_login_fill as fill, browser_login_ready, browser_pane, browser_pane_state
from host_access import browser_saved_fills, browser_shown_password as shown, browser_step_lifecycle as lifecycle
from host_access.browser_cdp import PAGE_PROBE_MAX_MESSAGE, PasswordProbe
from host_access.browser_session_state import BrowserSessionError
from infra import saved_login_results
from tests.plan_close_next_helpers import HUMAN, close_params, plan_update
from tests.test_browser_person_step import PAGE, THREAD, Page, _steps, plan  # noqa: F401 - the fixture
from test_browser_login_fill import SITE, USER, world  # noqa: F401 - the fixture the ready one builds on
from test_browser_login_ready import THREAD as FILL_THREAD, ready  # noqa: F401 - the fixture with the real login
from ws import browser_clipboard

FIELD = frozenset({42})
NONE: frozenset[int] = frozenset()


class SwapPage(Page):
    """A sign-in page whose password field can go while the visit stays."""

    def swap(self) -> None:
        self.show(self.now.visit)


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    registries = (lifecycle._steps, lifecycle._answers, lifecycle._sessions, lifecycle._probe_locks,
                  browser_control._guarded_visits, browser_saved_fills._saved_fills, browser_saved_fills._tried_fills,
                  browser_pane_state._panes, browser_pane_state._pane_probes, browser_pane_state._pane_reports,
                  shown._visits, shown._checks)
    for registry in registries:
        registry.clear()
    yield
    for registry in registries:
        registry.clear()


@pytest.fixture
def rows(monkeypatch) -> list:
    """Every step the lifecycle would write to the person's plan, recorded instead."""
    opened: list = []

    async def open_step(thread_id, step):
        step.node_id = f"row-{len(opened)}"
        lifecycle._steps[thread_id] = step
        opened.append(step)

    async def nothing(*_args, **_kwargs):
        return None

    monkeypatch.setattr(lifecycle, "_step_row_state", lambda _node: None)
    monkeypatch.setattr(lifecycle, "_open_step", open_step)
    monkeypatch.setattr(lifecycle, "_settle_step", nothing)
    monkeypatch.setattr(lifecycle, "_emit", nothing)
    monkeypatch.setattr(lifecycle, "REPROBE_AFTER_INPUT", 0.01)
    return opened


async def _refused(page, *args, thread=THREAD, **kwargs) -> str:
    with pytest.raises(BrowserSessionError) as refusal:
        await browser_control.check_page_access(thread, page.agent_probe, args, **kwargs)
    return str(refusal.value)


async def _assert_held(page, thread=THREAD, **kwargs) -> None:
    """Only the commands allowed after a finished sign-in run on the page."""
    for command in (("screenshot",), ("get", "value", "@e1"), ("eval", "1")):
        assert await _refused(page, *command, thread=thread, **kwargs) in {
            browser_control.FILLED_FIELD_REFUSED, browser_control.PASSWORD_READ_REFUSED}, command
    assert await _refused(page, "screenshot", thread=thread, **kwargs) == browser_control.FILLED_FIELD_REFUSED
    access = await browser_control.check_page_access(thread, page.agent_probe, ("snapshot",), **kwargs)
    assert access.filled_field_visit  # its field values are hidden


async def _checked(thread=THREAD) -> None:
    while (checks := shown._checks.get(thread)) is not None:
        await asyncio.wait_for(asyncio.wait({check.task for check in checks.values() if check.task}), 1)


# A command's own check


@pytest.mark.asyncio
async def test_a_field_swapped_after_a_tab_list_keeps_the_page_held(rows):
    page = SwapPage()
    page.show("visit-one", FIELD)
    assert await _refused(page, "tab") == browser_control.PASSWORD_PAGE_NO_STEP
    page.swap()
    await _assert_held(page)
    assert rows == [] and not lifecycle.held_pages(THREAD)  # no task, and back and forward don't load afresh for it
    page.show("visit-two")
    assert not (await browser_control.check_page_access(THREAD, page.agent_probe, ("screenshot",))).filled_field_visit


@pytest.mark.asyncio
async def test_a_field_the_re_probe_sees_in_another_tab_keeps_that_tab_held(plan):
    page = SwapPage()
    browser_control.pane_connected(THREAD, "pane", None, page.pane_probe)
    await browser_control.declare_person_step(THREAD, page.agent_probe, "Enter the code")
    held = lifecycle._steps[THREAD]
    page.show("visit-two", FIELD, target="ws://another-tab.test")
    await page.reprobed()
    assert shown.noted(THREAD, "visit-two")
    assert lifecycle._steps[THREAD] is held and not browser_control.password_page(THREAD)  # the step is as it was


@pytest.mark.asyncio
async def test_a_field_swapped_after_a_ready_saved_login_keeps_the_page_held(rows):
    async def lookup(_visit):
        return SITE, USER

    page = SwapPage()
    page.show("visit-one", FIELD)
    named = browser_control.PASSWORD_SAVED_LOGIN.format(site=SITE, username=USER)
    assert await _refused(page, "snapshot", login_ready=lookup) == named
    page.swap()
    await _assert_held(page, login_ready=lookup)
    assert rows == []


@pytest.mark.asyncio
async def test_a_ready_saved_login_still_fills_on_a_noted_page(ready, rows):
    page = SwapPage()
    page.show("visit-one", frozenset({7}))
    lookup = partial(browser_login_ready.ready_login, FILL_THREAD, ready.owner.runtime, None, PAGE)
    named = browser_control.PASSWORD_SAVED_LOGIN.format(site=SITE, username=USER)
    assert await _refused(page, "snapshot", thread=FILL_THREAD, login_ready=lookup) == named
    assert shown.noted(FILL_THREAD, "visit-one")
    text = await fill.fill_saved_login(FILL_THREAD, ready.login_id)
    assert text == saved_login_results.FILLED.format(site=SITE, username=USER) and rows == []


@pytest.mark.asyncio
async def test_a_sign_in_task_that_cannot_be_saved_keeps_the_page_held(rows, monkeypatch):
    async def failing(_thread, _step):
        raise RuntimeError("the store is locked")

    monkeypatch.setattr(lifecycle, "_open_step", failing)
    page = SwapPage()
    page.show("visit-one", FIELD)
    assert await _refused(page, "snapshot") == browser_control.PASSWORD_PAGE_UNRECORDED
    page.swap()
    await _assert_held(page)


@pytest.mark.asyncio
async def test_an_open_that_does_not_leave_keeps_the_page_held_and_the_next_open_still_goes(rows):
    page = SwapPage()
    page.now = PasswordProbe("visit-one", "accounts.example.test", FIELD, PAGE, present_nodes=FIELD, shown_nodes=FIELD,
                             address="this-page")
    going = {"navigation_url": "https://other.test/"}
    await browser_control.check_page_access(THREAD, page.agent_probe, ("open", "https://other.test/"), **going)
    page.swap()  # the other address never loaded, so this is still the same page
    await _assert_held(page)
    await browser_control.check_page_access(THREAD, page.agent_probe, ("open", "https://other.test/"), **going)
    assert rows == []


@pytest.mark.asyncio
async def test_the_first_page_of_a_new_browser_session_is_noted_though_the_old_answers_go(rows):
    page = SwapPage()
    lifecycle._sessions[THREAD] = "session-one"
    lifecycle._answers[THREAD] = {("password", "visit-old"): lifecycle.Answer(1, True)}
    page.show("visit-one", FIELD)
    assert await _refused(page, "tab", session="session-two") == browser_control.PASSWORD_PAGE_NO_STEP
    assert not lifecycle._answers.get(THREAD)
    page.swap()
    await _assert_held(page, session="session-two")


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [
    lifecycle.Answer(2, True), lifecycle.Answer(1, finished=True), lifecycle.Answer(1, nodes=FIELD)])
async def test_a_note_leaves_what_the_person_answered_as_it_was(rows, answer):
    page = SwapPage()
    page.show("visit-one", FIELD)
    lifecycle._answers[THREAD] = {("password", "visit-one"): answer}
    try:
        await browser_control.check_page_access(THREAD, page.agent_probe, ("tab",))
    except BrowserSessionError:
        pass  # refused or not, by the answer: only what becomes of the answer matters here
    assert shown.noted(THREAD, "visit-one")
    assert lifecycle._answers[THREAD] == {("password", "visit-one"): answer}


# While the person holds the page


@pytest.mark.asyncio
@pytest.mark.parametrize("seen_by", ["a command", "the pane's re-probe"])
async def test_a_field_shown_during_a_code_step_keeps_the_page_held_after_it(plan, seen_by):
    page = SwapPage()
    if seen_by == "the pane's re-probe":
        browser_control.pane_connected(THREAD, "pane", None, page.pane_probe)
    await browser_control.declare_person_step(THREAD, page.agent_probe, "Enter the code")
    page.show("visit-one", FIELD)
    if seen_by == "a command":
        assert (await _refused(page, "snapshot")).startswith(browser_control.PERSON_STEP)
    else:
        await page.reprobed()
    page.swap()
    [step] = _steps(plan["db"])
    db = plan["db"]
    plan_update(db, plan["plan"].id, "mark_done", close_params(db, "mark_done", step["id"]), actor=HUMAN)
    await _assert_held(page)
    assert not lifecycle.has_step(THREAD)


# While the person types


@pytest.mark.asyncio
async def test_typing_on_a_page_no_command_has_checked_keeps_it_held(rows):
    page = SwapPage()
    browser_control.pane_connected(THREAD, "pane", None, page.pane_probe)
    page.show("visit-one", FIELD)
    browser_control.person_input(THREAD, typed=True)
    await _checked()
    page.swap()
    await _assert_held(page)
    assert rows == [] and not lifecycle.held_pages(THREAD)


@pytest.mark.asyncio
async def test_typing_on_a_page_with_no_password_field_holds_nothing(rows):
    page = SwapPage()
    browser_control.pane_connected(THREAD, "pane", None, page.pane_probe)
    browser_control.person_input(THREAD, typed=True)
    await _checked()
    assert page.pane_probes == 1
    assert not (await browser_control.check_page_access(THREAD, page.agent_probe, ("screenshot",))).filled_field_visit


@pytest.mark.asyncio
async def test_the_first_key_is_checked_at_once_and_the_rest_at_the_re_probes_pace(rows, monkeypatch):
    monkeypatch.setattr(lifecycle, "REPROBE_AFTER_INPUT", 0.1)
    clock, looks, page = asyncio.get_running_loop().time, [], SwapPage()

    async def probe(_known):
        looks.append(clock())
        return page.now

    browser_control.pane_connected(THREAD, "pane", None, probe)
    first = clock()
    for _ in range(40):
        browser_control.person_input(THREAD, typed=True)
        last = clock()
        await asyncio.sleep(0.01)
        assert looks  # the first look waited for nothing
    await _checked()
    assert looks[0] - first < 0.1 and looks[-1] > last
    # The clock may round a rest down by a hair; back-to-back looks would be about 0.01 s apart.
    assert all(later - sooner > 0.09 for sooner, later in zip(looks, looks[1:]))


@pytest.mark.asyncio
@pytest.mark.parametrize("during", ["the rest", "a look"])
async def test_a_paste_is_looked_at_without_a_rest_before_it(rows, monkeypatch, during):
    """The field appeared after the last look began, and is gone again before the next paced one."""
    monkeypatch.setattr(lifecycle, "REPROBE_AFTER_INPUT", 60)
    page, looks, release = SwapPage(), [], asyncio.Event()

    async def probe(_known):
        found = page.now
        looks.append(found)
        if during == "a look" and len(looks) == 1:
            await release.wait()
        return found

    browser_control.pane_connected(THREAD, "pane", None, probe)
    browser_control.person_input(THREAD, typed=True)
    await asyncio.sleep(0.01)
    page.show("visit-one", FIELD)
    browser_control.person_input(THREAD, typed=True)
    await asyncio.sleep(0.01)
    assert len(looks) == 1  # a key waits for the pace
    await browser_pane.before_person_input(THREAD, "clipboard_paste", {"text": "made-up"}, "pane")
    release.set()
    await asyncio.sleep(0.01)
    assert len(looks) == 2 and shown.noted(THREAD, "visit-one")
    page.swap()
    await _assert_held(page)
    shown.forget(THREAD)


@pytest.mark.asyncio
async def test_a_noted_visit_gets_no_more_checks_and_the_next_visit_does(rows, monkeypatch):
    page = SwapPage()

    async def visit(asked):
        assert asked == PAGE
        return page.now.visit

    monkeypatch.setattr(shown, "_visit", visit)
    browser_control.pane_connected(THREAD, "pane", None, page.pane_probe, page=lambda: PAGE)
    page.show("visit-one", FIELD)
    for _ in range(3):
        browser_control.person_input(THREAD, typed=True)
        await _checked()
    assert page.pane_probes == 1
    page.show("visit-two", FIELD)
    browser_control.person_input(THREAD, typed=True)
    await _checked()
    assert page.pane_probes == 2 and shown.noted(THREAD, "visit-two")


@pytest.mark.asyncio
async def test_a_later_visit_is_looked_at_however_large_its_frame_tree(rows, monkeypatch):
    page, caps = SwapPage(), []

    class Client:
        def __init__(self, endpoint, *, max_size=2**20):
            assert endpoint == PAGE
            caps.append(max_size)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def call(self, _method):
            return {"frameTree": {"frame": {"loaderId": page.now.visit}}}

    monkeypatch.setattr(shown, "CdpClient", Client)
    browser_control.pane_connected(THREAD, "pane", None, page.pane_probe, page=lambda: PAGE)
    shown.note(THREAD, dataclasses.replace(page.now, visit="an-earlier-visit", shown_nodes=FIELD))
    page.show("visit-two", FIELD)
    browser_control.person_input(THREAD, typed=True)
    await _checked()
    assert caps == [PAGE_PROBE_MAX_MESSAGE] and shown.noted(THREAD, "visit-two")


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "event", "looks"), [
    ("input_keyboard", {"eventType": "keyDown", "key": " "}, True),
    ("input_keyboard", {"eventType": "keyUp", "key": " "}, False),
    ("clipboard_paste", {"text": "made-up"}, True),
    ("clipboard_selection", {"id": 1}, False)])
async def test_a_look_starts_before_a_key_or_paste_is_sent_and_does_not_hold_it(rows, kind, event, looks):
    page, started = SwapPage(), asyncio.Event()

    async def stuck(_known):
        started.set()
        await asyncio.Event().wait()

    browser_control.pane_connected(THREAD, "pane", None, stuck)
    page.show("visit-one", FIELD)
    await asyncio.wait_for(browser_pane.before_person_input(THREAD, kind, event, "pane"), 1)
    await asyncio.sleep(0)
    assert started.is_set() is looks
    shown.forget(THREAD)


# A command while a look is under way


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", [PAGE, None], ids=["its tab", "a tab the pane can't name yet"])
@pytest.mark.parametrize("ends", ["answers", "fails", "is stopped"])
async def test_a_command_waits_for_the_look_under_way_on_its_tab(rows, ends, asked):
    page, seen, release = SwapPage(), asyncio.Event(), asyncio.Event()

    async def slow(_known):
        found = page.now
        seen.set()
        await release.wait()
        if ends == "fails":
            raise RuntimeError("gone")
        return found

    browser_control.pane_connected(THREAD, "pane", None, slow, page=lambda: asked)
    page.show("visit-one", FIELD)
    browser_control.person_input(THREAD, typed=True)
    await asyncio.wait_for(seen.wait(), 1)
    page.swap()
    command = asyncio.create_task(browser_control.check_page_access(THREAD, page.agent_probe, ("screenshot",)))
    await asyncio.wait({command}, timeout=0.05)
    assert not command.done()
    if ends == "is stopped":
        shown.forget(THREAD)
    release.set()
    if ends == "answers":
        with pytest.raises(BrowserSessionError) as refusal:
            await asyncio.wait_for(command, 1)
        assert str(refusal.value) == browser_control.FILLED_FIELD_REFUSED
    else:
        assert not (await asyncio.wait_for(command, 1)).filled_field_visit
    await _checked()
    assert shown._checks == {}


@pytest.mark.asyncio
async def test_a_command_waits_while_a_look_asks_which_visit_the_tab_shows(rows, monkeypatch):
    page, asked, release = SwapPage(), asyncio.Event(), asyncio.Event()

    async def visit(_target):
        asked.set()
        await release.wait()
        return page.now.visit

    monkeypatch.setattr(shown, "_visit", visit)
    browser_control.pane_connected(THREAD, "pane", None, page.pane_probe, page=lambda: PAGE)
    shown.note(THREAD, dataclasses.replace(page.now, visit="an-earlier-visit", shown_nodes=FIELD))
    browser_control.person_input(THREAD, typed=True)
    await asyncio.wait_for(asked.wait(), 1)
    command = asyncio.create_task(_refused(page, "screenshot"))
    await asyncio.wait({command}, timeout=0.05)
    assert not command.done()
    page.show("visit-two", FIELD)
    release.set()
    await asyncio.wait_for(command, 1)
    await _checked()


@pytest.mark.asyncio
@pytest.mark.parametrize(("asked", "command"), [("ws://another-tab.test", "screenshot"), (PAGE, "close")])
async def test_a_look_at_another_tab_or_a_close_holds_no_command(rows, asked, command):
    page, seen = SwapPage(), asyncio.Event()

    async def stuck(_known):
        seen.set()
        await asyncio.Event().wait()

    browser_control.pane_connected(THREAD, "pane", None, stuck, page=lambda: asked)
    browser_control.person_input(THREAD, typed=True)
    await asyncio.wait_for(seen.wait(), 1)
    access = await asyncio.wait_for(browser_control.check_page_access(THREAD, page.agent_probe, (command,)), 1)
    assert not access.filled_field_visit
    shown.forget(THREAD)


@pytest.mark.asyncio
@pytest.mark.parametrize(("args", "refused"), [
    (("screenshot",), browser_control.PASSWORD_PAGE), (("tab",), browser_control.PASSWORD_PAGE_NO_STEP)], ids=["screenshot", "tab-list"])
async def test_a_command_that_waited_checks_the_page_again(rows, args, refused):
    """The field appeared while the command waited, for a look that had begun before it."""
    page, seen, release = SwapPage(), asyncio.Event(), asyncio.Event()

    async def slow(_known):
        found = page.now
        seen.set()
        await release.wait()
        return found

    browser_control.pane_connected(THREAD, "pane", None, slow, page=lambda: PAGE)
    browser_control.person_input(THREAD, typed=True)
    await asyncio.wait_for(seen.wait(), 1)
    command = asyncio.create_task(_refused(page, *args))
    await asyncio.wait({command}, timeout=0.05)
    assert not command.done()
    page.show(page.now.visit, FIELD)
    release.set()
    assert (await asyncio.wait_for(command, 1)).startswith(refused)
    await _checked()


@pytest.mark.asyncio
async def test_a_command_checks_the_page_once_with_no_look_and_waits_for_only_one(rows):
    page, looks = SwapPage(), []

    async def slow(_known):
        looks.append(asyncio.Event())
        await looks[-1].wait()
        return page.now

    browser_control.pane_connected(THREAD, "pane", None, slow, page=lambda: PAGE)
    checks = []

    async def probe(known):
        checks.append(len(looks))
        if len(checks) == 3:  # The second check of the command that waited: another look is under way by now.
            browser_control.person_input(THREAD, typed=True)
            await asyncio.sleep(0.05)
        return await page.agent_probe(known)

    await browser_control.check_page_access(THREAD, probe, ("screenshot",))
    assert checks == [0]
    browser_control.person_input(THREAD, typed=True)
    await asyncio.sleep(0)
    command = asyncio.create_task(browser_control.check_page_access(THREAD, probe, ("screenshot",)))
    await asyncio.sleep(0.05)
    looks[0].set()
    assert not (await asyncio.wait_for(command, 1)).filled_field_visit
    assert checks == [0, 1, 1] and len(looks) == 2
    shown.forget(THREAD)


@pytest.mark.asyncio
async def test_a_tab_that_never_answers_stops_no_look_at_another(rows):
    other, page, now, asked = "ws://another-tab.test", SwapPage(), [PAGE], []

    async def probe(_known):
        asked.append(now[0])
        if now[0] == PAGE:
            await asyncio.Event().wait()
        return page.now

    browser_control.pane_connected(THREAD, "pane", None, probe, page=lambda: now[0])
    browser_control.person_input(THREAD, typed=True)
    await asyncio.sleep(0.05)
    now[0] = other
    page.show("visit-two", FIELD, target=other)
    browser_control.person_input(THREAD, typed=True)
    await asyncio.sleep(0.05)
    assert asked == [PAGE, other] and shown.noted(THREAD, "visit-two")
    page.show("visit-two", target=other)
    await asyncio.wait_for(_assert_held(page), 1)
    assert set(shown._checks[THREAD]) == {PAGE}  # its look is still out, and is the only one
    shown.forget(THREAD)


@pytest.mark.asyncio
async def test_a_look_asks_no_tab_but_the_one_typed_in(rows):
    """The person typed again during the rest, then went to another tab: that one is looked at when they type there."""
    page, now = SwapPage(), [PAGE]
    browser_control.pane_connected(THREAD, "pane", None, page.pane_probe, page=lambda: now[0])
    browser_control.person_input(THREAD, typed=True)
    await asyncio.sleep(0)
    assert page.pane_probes == 1
    browser_control.person_input(THREAD, typed=True)
    now[0] = "ws://another-tab.test"
    await _checked()
    assert page.pane_probes == 1


@pytest.mark.asyncio
async def test_one_check_runs_at_a_time_and_a_key_during_it_gets_one_more(rows):
    """The first look began before the field was shown; the keys after it came while that look was out."""
    looks, release = [], asyncio.Event()

    async def slow(_known):
        looks.append(page.now)
        found = page.now
        await release.wait()
        return found

    page = SwapPage()
    browser_control.pane_connected(THREAD, "pane", None, slow)
    browser_control.person_input(THREAD, typed=True)
    await asyncio.sleep(0)
    page.show("visit-one", FIELD)
    for _ in range(5):
        browser_control.person_input(THREAD, typed=True)
    await asyncio.sleep(0)
    assert len(looks) == 1
    release.set()
    await _checked()
    assert len(looks) == 2 and shown.noted(THREAD, "visit-one")
    browser_control.person_input(THREAD, typed=True)
    await _checked()
    assert len(looks) == 3


@pytest.mark.asyncio
async def test_typing_while_the_person_holds_a_step_is_looked_at_too(plan, monkeypatch):
    """The field was shown and gone between two of the step's own re-probes."""
    monkeypatch.setattr(lifecycle, "REPROBE_AFTER_INPUT", 60)
    monkeypatch.setattr(lifecycle, "REPROBE_EVERY", 60)
    page = SwapPage()
    browser_control.pane_connected(THREAD, "pane", None, page.pane_probe)
    await browser_control.declare_person_step(THREAD, page.agent_probe, "Enter the code")
    page.show("visit-one", FIELD)
    browser_control.person_input(THREAD, typed=True)
    await asyncio.sleep(0.01)
    assert page.pane_probes == 1 and shown.noted(THREAD, "visit-one")
    page.swap()
    [step] = _steps(plan["db"])
    db = plan["db"]
    plan_update(db, plan["plan"].id, "mark_done", close_params(db, "mark_done", step["id"]), actor=HUMAN)
    await _assert_held(page)
    shown.forget(THREAD)


@pytest.mark.asyncio
async def test_typing_with_no_pane_to_ask_does_nothing(rows):
    browser_control.person_input(THREAD, typed=True)
    await _checked()
    assert shown._visits == {} and shown._checks == {}


@pytest.mark.asyncio
async def test_a_check_that_fails_logs_only_its_type_and_the_next_key_checks_again(rows, caplog):
    page = SwapPage()
    page.show("visit-one", FIELD)
    answers = [RuntimeError("words from the page"), None]

    async def flaky(_known):
        if (error := answers.pop(0)) is not None:
            raise error
        return page.now

    browser_control.pane_connected(THREAD, "pane", None, flaky)
    with caplog.at_level(logging.DEBUG):
        browser_control.person_input(THREAD, typed=True)
        await _checked()
    assert "RuntimeError" in caplog.text and "words from the page" not in caplog.text
    assert not shown.noted(THREAD, "visit-one")
    browser_control.person_input(THREAD, typed=True)
    await _checked()
    assert shown.noted(THREAD, "visit-one")


@pytest.mark.asyncio
@pytest.mark.parametrize("close", ["the close hook", "a close hook that failed"])
async def test_closing_the_browser_drops_the_notes_and_stops_a_check(rows, close):
    page, started = SwapPage(), asyncio.Event()

    async def stuck(_known):
        started.set()
        await asyncio.Event().wait()

    browser_control.pane_connected(THREAD, "pane", None, stuck)
    page.show("visit-one", FIELD)
    shown.note(THREAD, page.now)
    browser_control.person_input(THREAD, typed=True)
    await asyncio.wait_for(started.wait(), 1)
    [check] = [each.task for each in shown._checks[THREAD].values()]
    if close == "the close hook":
        await lifecycle.step_event(THREAD, lifecycle.Event("session_ended", session="session-one"))
    else:
        lifecycle.discard_session(THREAD)
    await asyncio.wait({check}, timeout=1)
    assert check.cancelled()
    assert shown._visits == {} and shown._checks == {}


# The two ways the person's typing reaches the page


@pytest.mark.asyncio
@pytest.mark.parametrize("delivered", [True, False])
async def test_a_paste_that_reached_the_page_starts_a_check(rows, monkeypatch, delivered):
    async def paste(_thread, _connection, _text):
        if not delivered:
            raise OSError("gone")

    monkeypatch.setattr(browser_pane, "clipboard_paste", paste)
    monkeypatch.setattr(browser_clipboard, "emit_product_event", lambda *_args, **_kwargs: None)
    page = SwapPage()
    page.show("visit-one", FIELD)
    browser_control.pane_connected(THREAD, "pane", None, page.pane_probe)
    await browser_clipboard.handle(THREAD, "pane", {"type": "clipboard_paste", "text": "made-up"}, lambda _message: None)
    await _checked()
    assert shown.noted(THREAD, "visit-one") is delivered
