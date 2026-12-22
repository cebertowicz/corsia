"""These pin behaviour of the browser step lifecycle ahead of a refactor."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from host_access import browser_step_lifecycle as lifecycle
from host_access.browser_cdp import PasswordProbe
from host_access.browser_steps import PasswordStep, PersonStep

THREAD = "thread-lifecycle-pins"
PAGE = "target-1"


def _probe(visit="visit-one", visible=False, target=PAGE):
    nodes = frozenset({42}) if visible else frozenset()
    return PasswordProbe(visit, "accounts.example.test", nodes, target, present_nodes=nodes, shown_nodes=nodes)


def _person(page=None):
    return PersonStep("visit-one", "accounts.example.test", PAGE, session="session-one", instruction="Choose your account",
                      page=page)


def _password(page=None):
    return PasswordStep("visit-one", "accounts.example.test", PAGE, session="session-one", page=page)


def _state(step=None, **kwargs):
    return lifecycle.StepState(step, session="session-one", **kwargs)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    held = (lifecycle._steps, lifecycle._answers, lifecycle._sessions, lifecycle._probe_locks)
    for each in held:
        each.clear()
    monkeypatch.setattr(lifecycle, "_step_row_state", lambda _node: None)
    yield
    for each in held:
        each.clear()


# --- decide -------------------------------------------------------------------------------------------------

def test_pane_presence_events_ask_for_monitoring_to_start_or_stop():
    assert lifecycle.decide(lifecycle.StepState(), lifecycle.Event("pane_probe_available")).monitor is True
    assert lifecycle.decide(lifecycle.StepState(), lifecycle.Event("pane_probe_gone")).monitor is False


def test_a_person_step_that_ends_on_its_own_visit_keeps_the_read_guard_for_that_visit():
    same = lifecycle.decide(_state(_person(), row_state="accepted"),
                            lifecycle.Event("probe", _probe("visit-one"), session="session-one"))
    other = lifecycle.decide(_state(_person(), row_state="accepted"),
                             lifecycle.Event("probe", _probe("visit-two"), session="session-one"))
    assert same.rules == ("R3",) and same.guard_present is True
    assert other.rules == ("R3",) and other.guard_present is False


def test_a_session_change_onto_a_page_showing_a_password_field_ends_the_step_and_opens_a_password_step():
    decision = lifecycle.decide(
        _state(_person()), lifecycle.Event("probe", _probe("visit-two", visible=True), session="session-two"))
    assert decision.rules == ("R2", "R9")
    assert decision.end == "interrupted" and decision.clear_answers is True
    assert decision.open_kind == "password" and decision.refusal == "password" and decision.occurrence == 1


# --- step_event effects -------------------------------------------------------------------------------------

def _hold_reprobe(monkeypatch):
    """A re-probe loop that only waits, so a test sees whether one is running."""
    async def loop(_thread, _step):
        await asyncio.Event().wait()

    monkeypatch.setattr(lifecycle, "_reprobe_loop", loop)


@pytest.mark.asyncio
async def test_pane_presence_gone_stops_the_reprobe_of_a_step_that_has_no_page_probe_of_its_own(monkeypatch):
    _hold_reprobe(monkeypatch)
    step = _password(page=None)
    lifecycle._steps[THREAD] = step
    step.reprobe = asyncio.create_task(asyncio.Event().wait())
    task = step.reprobe
    await lifecycle.step_event(THREAD, lifecycle.Event("pane_probe_gone"))
    assert step.reprobe is None
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()


@pytest.mark.asyncio
async def test_pane_presence_gone_keeps_the_reprobe_of_a_step_that_has_its_own_page_probe(monkeypatch):
    _hold_reprobe(monkeypatch)
    step = _password(page=SimpleNamespace(probe=None, session=None, observer=None))
    lifecycle._steps[THREAD] = step
    step.reprobe = asyncio.create_task(asyncio.Event().wait())
    task = step.reprobe
    await lifecycle.step_event(THREAD, lifecycle.Event("pane_probe_gone"))
    assert step.reprobe is task and not task.done()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_pane_presence_available_starts_a_reprobe_for_an_open_step_with_no_running_one(monkeypatch):
    _hold_reprobe(monkeypatch)
    step = _password(page=SimpleNamespace(probe=None, session=None, observer=None))
    lifecycle._steps[THREAD] = step
    assert step.reprobe is None
    await lifecycle.step_event(THREAD, lifecycle.Event("pane_probe_available"))
    started = step.reprobe
    assert started is not None and not started.done()
    await lifecycle.step_event(THREAD, lifecycle.Event("pane_probe_available"))
    assert step.reprobe is started
    started.cancel()
    await asyncio.gather(started, return_exceptions=True)


@pytest.mark.asyncio
async def test_the_observer_hears_each_event_once_before_the_step_is_settled_or_removed(monkeypatch):
    seen = []
    step = _person()
    step.node_id = "node-1"
    lifecycle._steps[THREAD] = step

    async def settle(thread, settled):
        seen.append(("settle", thread, settled is step, THREAD in lifecycle._steps))

    monkeypatch.setattr(lifecycle, "_settle_step", settle)
    result = _probe("visit-two")

    def observer(*args):
        seen.append(("observer", args, THREAD in lifecycle._steps))

    decision = await lifecycle.step_event(THREAD, lifecycle.Event("probe", result, session="session-one"), observer=observer)
    assert decision.end == "settle"
    assert seen == [("observer", (result, False, False), True), ("settle", THREAD, True, True)]
    assert THREAD not in lifecycle._steps


@pytest.mark.asyncio
async def test_the_session_of_an_event_is_remembered_until_the_session_ends():
    await lifecycle.step_event(THREAD, lifecycle.Event("probe", _probe(), session="session-one"))
    assert lifecycle._sessions[THREAD] == "session-one"
    await lifecycle.step_event(THREAD, lifecycle.Event("probe", _probe(), session="session-two"))
    assert lifecycle._sessions[THREAD] == "session-two"
    await lifecycle.step_event(THREAD, lifecycle.Event("session_ended", session="session-two"))
    assert THREAD not in lifecycle._sessions


@pytest.mark.asyncio
async def test_a_declined_step_is_removed_remembered_as_declined_and_reported(monkeypatch):
    emitted = []

    async def emit(action, thread_id):
        emitted.append((action, thread_id))

    monkeypatch.setattr(lifecycle, "_emit", emit)
    monkeypatch.setattr(lifecycle, "_step_row_state", lambda _node: "declined")
    step = _person()
    step.node_id = "node-1"
    lifecycle._steps[THREAD] = step
    decision = await lifecycle.step_event(THREAD, lifecycle.Event("probe", _probe(), session="session-one"))
    assert decision.end == "declined" and decision.rules[0] == "R4"
    assert THREAD not in lifecycle._steps
    assert lifecycle._answers[THREAD][("person", "visit-one")] == lifecycle.Answer(1, True, frozenset(), False)
    assert emitted == [("person_step_declined", THREAD)]
