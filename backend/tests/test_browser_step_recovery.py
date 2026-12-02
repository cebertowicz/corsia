"""Session teardown stays independent of plans and unavailable browser pages."""
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from host_access import browser_cdp, browser_control, browser_step_lifecycle as lifecycle
from host_access.browser_session_state import BrowserSessionCleanupError
from host_access.browser_steps import PersonStep
from tests.browser_process_fixture import synthetic_browser  # noqa: F401
from tests.test_browser_person_step import plan  # noqa: F401


def _open_step():
    step = PersonStep("visit", "example.test", "target", instruction="Choose your account", node_id="row")
    lifecycle._steps["thread"] = step
    return step


@pytest.mark.parametrize("failure", ["row_read", "hook"])
async def test_session_teardown_does_not_depend_on_plan_or_hook_success(plan, synthetic_browser, monkeypatch, caplog, failure):
    fake = synthetic_browser
    await fake.owner.run("thread", ["snapshot"])
    runtime = fake.owner._sessions["thread"]
    step = _open_step()

    def fail_read(_node_id):
        raise RuntimeError("plan database unavailable")

    async def fail_hook(*_args, **_kwargs):
        raise RuntimeError("session hook failed")

    monkeypatch.setattr(lifecycle, "_step_row_state", fail_read)
    if failure == "hook":
        monkeypatch.setattr(lifecycle, "step_event", fail_hook)
    await fake.owner.shutdown()
    assert runtime.record.terminal_state == "closed"
    assert fake.owner.live_count() == 0
    assert "thread" not in lifecycle._steps
    assert step.node_id == "row"
    if failure == "hook":
        assert "session hook failed" in caplog.text


@pytest.mark.parametrize("state", ["running", "resetting", "death_unverified"])
@pytest.mark.parametrize("failure", ["endpoint", "probe"])
async def test_unreachable_step_page_does_not_block_owned_close(plan, synthetic_browser, monkeypatch, state, failure):
    fake = synthetic_browser
    await fake.owner.run("thread", ["snapshot"])
    runtime = fake.owner._sessions["thread"]
    runtime.record = replace(runtime.record, terminal_state=state)
    _open_step()
    calls = []

    async def endpoint(_command):
        calls.append("endpoint")
        if failure == "endpoint":
            raise BrowserSessionCleanupError("page endpoint unavailable")
        return "ws://fixture"

    async def probe(_endpoint, _known):
        calls.append("probe")
        raise RuntimeError("page probe unavailable")

    monkeypatch.setattr(browser_cdp, "page_endpoint", endpoint)
    monkeypatch.setattr(browser_cdp, "page_password_probe", probe)
    assert await fake.owner.close_thread("thread") == "Browser session closed."
    assert runtime.record.terminal_state == "closed"
    assert "thread" not in lifecycle._steps
    if state != "running":
        assert calls == []


async def test_hook_failure_does_not_hide_teardown_failure_or_its_recovery(plan, synthetic_browser, monkeypatch):
    from host_access import browser_reporting

    owner = synthetic_browser.owner
    await owner.run("thread", ["snapshot"])
    runtime = owner._sessions["thread"]
    runtime.record = replace(runtime.record, terminal_state="resetting")
    _open_step()
    report = AsyncMock(return_value=("thread", "notice"))
    monkeypatch.setattr(browser_reporting, "report_cleanup", report)
    close = owner._request_close

    async def fail_hook(*_args, **_kwargs):
        raise RuntimeError("session hook failed")

    async def fail_close(_runtime):
        raise RuntimeError("producer close failed")

    monkeypatch.setattr(lifecycle, "step_event", fail_hook)
    monkeypatch.setattr(owner, "_request_close", fail_close)
    with pytest.raises(BrowserSessionCleanupError, match="could not be verified"):
        await owner.close_thread("thread")
    assert runtime.record.terminal_state == "death_unverified"
    report.assert_awaited_once_with("thread")
    assert "thread" not in lifecycle._steps
    monkeypatch.setattr(owner, "_request_close", close)
    await owner.close_thread("thread")
    assert runtime.record.terminal_state == "closed"


async def test_session_replacement_ignores_row_read_failure(plan, monkeypatch):
    from tests.test_browser_person_step import THREAD, Page

    page = Page()
    await browser_control.declare_person_step(THREAD, page.agent_probe, "Choose your account", session="old")
    step = lifecycle._steps[THREAD]

    def fail_read(_node_id):
        raise RuntimeError("plan database unavailable")

    monkeypatch.setattr(lifecycle, "_step_row_state", fail_read)
    await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",), session="new")
    assert THREAD not in lifecycle._steps
    assert step.node_id is not None


async def test_observer_runs_once_before_effects_and_is_optional(plan, monkeypatch):
    order = []

    def observer(result, clear_answers, guard_present):
        order.append("observer")
        assert result is None and clear_answers and not guard_present

    step = _open_step()
    monkeypatch.setattr(step, "ended", lambda _thread: order.append("ended"))
    await lifecycle.step_event("thread", lifecycle.Event("session_ended"), observer=observer)
    assert order == ["observer", "ended"]
    await lifecycle.step_event("thread", lifecycle.Event("session_ended"))
    assert order == ["observer", "ended"]


@pytest.mark.parametrize("kind", ["password", "person"])
async def test_a_step_its_session_outlived_closes_and_tells_the_agent_it_did_not_finish(plan, kind):
    """Closed, crashed or timed out: every session end runs this hook, and the step can no longer finish."""
    from host_access import browser_session_commands
    from host_access.browser_session_state import BrowserSessionError
    from tests.plan_close_next_helpers import row
    from tests.test_browser_person_step import THREAD, Page

    page, db = Page(), plan["db"]
    if kind == "password":
        page.show("visit-one", frozenset({42}))
        with pytest.raises(BrowserSessionError, match="asks for a password"):
            await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",), session="s1")
    else:
        await browser_control.declare_person_step(THREAD, page.agent_probe, "Choose your account", session="s1")
    node_id = lifecycle._steps[THREAD].node_id

    await browser_session_commands.end_session(THREAD, "s1", agent_close=True)

    assert THREAD not in lifecycle._steps
    assert row(db, node_id)["state"] == "closed"
    [wake] = db.execute(
        "SELECT content FROM messages WHERE thread_id=? AND id LIKE ?", (THREAD, f"plan-wake:task_closed:{node_id}:%"),
    ).fetchall()
    assert lifecycle.SESSION_ENDED_REASON in wake["content"]
    # The session's end is the only ending: a later session never settles or reopens the closed row.
    await lifecycle.step_event(THREAD, lifecycle.Event("session_ended", session="s1"))
    assert row(db, node_id)["state"] == "closed"


@pytest.mark.parametrize("event", ["session_ended", "changed"])
async def test_interrupted_step_remains_open_wakes_once_and_is_reused(plan, event):
    from tests.plan_close_next_helpers import row
    from tests.test_browser_person_step import THREAD, Page

    page, db = Page(), plan["db"]
    await browser_control.declare_person_step(THREAD, page.agent_probe, "Choose your account", session="s1")
    node_id = lifecycle._steps[THREAD].node_id
    title = row(db, node_id)["title"]
    if event == "changed":
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",), session="s2")
    else:
        await lifecycle.step_event(THREAD, lifecycle.Event("session_ended", session="s1"))
    await lifecycle.step_event(THREAD, lifecycle.Event("session_ended", session="s1"))
    assert row(db, node_id)["state"] == "pending"
    wakes = db.execute("SELECT content FROM messages WHERE thread_id=? AND content LIKE ?",
                       (THREAD, "%browser.person_step_interrupted%" )).fetchall()
    assert len(wakes) == 1
    assert (f'The shared browser restarted before the person finished a step you raised ("{title}"). '
            'The step is still in their Needs you. Open the same page in the browser again and raise '
            'the step again; it keeps the same step.') in wakes[0]["content"]
    await browser_control.declare_person_step(THREAD, page.agent_probe, "Choose your account", session="s2")
    assert lifecycle._steps[THREAD].node_id == node_id
    page.show("next-visit")
    await lifecycle._reprobe(THREAD, lifecycle._steps[THREAD])
    assert row(db, node_id)["state"] == "accepted"


@pytest.mark.parametrize("shutdown", [True, False])
async def test_interruption_wake_is_durable_and_only_drives_outside_shutdown(plan, monkeypatch, shutdown):
    from events import delivery
    from tests.test_browser_person_step import THREAD, Page

    page, db = Page(), plan["db"]
    await browser_control.declare_person_step(THREAD, page.agent_probe, "Choose your account", session="s1")
    node_id = lifecycle._steps[THREAD].node_id
    drives = []
    monkeypatch.setattr(delivery, "start_idle_after_commit", lambda _db, thread: drives.append(thread))
    await lifecycle.step_event(THREAD, lifecycle.Event("session_ended", session="s1", shutdown=shutdown))
    assert drives == ([] if shutdown else [THREAD])
    lifecycle._write_interruption_wake(THREAD, node_id, "s1", shutdown=True)
    assert db.execute("SELECT COUNT(*) FROM messages WHERE thread_id=? AND content LIKE ?",
                      (THREAD, "%browser.person_step_interrupted%")).fetchone()[0] == 1


async def test_interrupted_different_kind_gets_its_own_row(plan):
    from host_access.browser_session_state import BrowserSessionError
    from tests.plan_close_next_helpers import row
    from tests.test_browser_person_step import THREAD, Page

    page, db = Page(), plan["db"]
    await browser_control.declare_person_step(THREAD, page.agent_probe, "Choose your account", session="s1")
    first = lifecycle._steps[THREAD].node_id
    await lifecycle.step_event(THREAD, lifecycle.Event("session_ended", session="s1", shutdown=True))
    page.show("other-visit", frozenset({42}))
    with pytest.raises(BrowserSessionError, match="asks for a password"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",), session="s2")
    assert lifecycle._steps[THREAD].node_id != first
    assert row(db, first)["state"] == "pending"


async def test_interrupted_different_site_gets_its_own_row(plan):
    from tests.plan_close_next_helpers import row
    from tests.test_browser_person_step import THREAD, Page

    page, db = Page(), plan["db"]
    await browser_control.declare_person_step(THREAD, page.agent_probe, "Choose your account", session="s1")
    first = lifecycle._steps[THREAD].node_id
    await lifecycle.step_event(THREAD, lifecycle.Event("session_ended", session="s1", shutdown=True))
    page.now = replace(page.now, visit="other-visit", host="accounts.other.test")
    await browser_control.declare_person_step(THREAD, page.agent_probe, "Choose your account", session="s2")
    second = lifecycle._steps[THREAD].node_id
    assert second != first
    assert row(db, first)["state"] == "pending"
    assert "other.test" in row(db, second)["title"]


def test_session_end_decision_distinguishes_agent_close():
    step = PersonStep("visit", "example.test", "target", instruction="Choose")
    state = lifecycle.StepState(open=step, session="s1")
    assert lifecycle.decide(state, lifecycle.Event("session_ended", agent_close=True)).end == "unsettled"
    assert lifecycle.decide(state, lifecycle.Event("session_ended")).end == "interrupted"
    assert lifecycle.decide(state, lifecycle.Event("probe", session="s2")).end == "interrupted"
