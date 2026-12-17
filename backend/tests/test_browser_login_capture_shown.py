"""The save offer on a sign-in whose password field stays in the page but out of sight, and the person's submit
that opens the password step itself when no agent command probed the page first."""
from __future__ import annotations

import asyncio
import time

import pytest

from host_access import browser_login_capture as capture, browser_pane, browser_pane_state, browser_steps
from host_access import browser_step_lifecycle as lifecycle
from tests.test_browser_login_capture import (  # noqa: F401 - holder and _clean_capture_state are fixtures
    KEY, MARKER, THREAD, FakePage, _clean_capture_state, agent_typed, drain_capture, holder, open_step, probe,
    settled_submit, use_page,
)
from tests.test_browser_pane import screencast  # noqa: F401 - autouse fixture: no real page screencast


def _step() -> browser_steps.PasswordStep:
    return browser_steps.PasswordStep("doc-1", "accounts.example.com", "ws://page", session="session-1",
                                      nodes=frozenset({7}))


@pytest.fixture
def no_plan(monkeypatch):
    """The lifecycle with its plan writes stubbed: a settled or opened step changes only in-memory state."""
    async def nothing(*_args):
        return None

    async def open_new(thread_id, step):
        lifecycle._steps[thread_id] = step

    monkeypatch.setattr(lifecycle, "_step_row_state", lambda _node_id: None)
    monkeypatch.setattr(lifecycle, "_settle_step", nothing)
    monkeypatch.setattr(lifecycle, "_open_step", open_new)
    monkeypatch.setattr(browser_steps, "publish_password_page", lambda *_args: None)
    monkeypatch.setitem(lifecycle._sessions, THREAD, "session-1")


@pytest.mark.asyncio
async def test_a_field_clipped_after_its_submit_settles_the_step_and_a_later_click_keeps_the_offer(
        monkeypatch, holder, no_plan):
    """The page keeps the password field laid out in a 0 px wrapper on its next screen: not shown, so the step
    settles and confirms the offer; the person's clicks on that screen are no longer submits inside the step."""
    page = use_page(monkeypatch, FakePage(fields={7: ("top", MARKER, "person")}))
    open_step(monkeypatch)
    await settled_submit(THREAD, KEY, "ws://page")
    clipped = probe(visit="doc-1", visible=frozenset({7}))
    clipped = type(clipped)(clipped.visit, clipped.host, clipped.visible_nodes, clipped.target,
                            present_nodes=clipped.present_nodes, shown_nodes=frozenset())
    await lifecycle.step_event(THREAD, lifecycle.Event("probe", clipped, session="session-1"))
    assert THREAD not in lifecycle._steps
    page.fields[7], page.hidden = ("top", "", "person"), {7}
    await settled_submit(THREAD, KEY, "ws://page")
    assert holder.names() == ["offer_login", "confirm_offer"]


@pytest.mark.asyncio
async def test_a_wrong_password_that_clears_a_shown_field_still_drops_the_offer(monkeypatch, holder, no_plan):
    page = use_page(monkeypatch, FakePage(fields={7: ("top", MARKER, "person")}))
    open_step(monkeypatch)
    await settled_submit(THREAD, KEY, "ws://page")
    await lifecycle.step_event(THREAD, lifecycle.Event("probe", probe(visit="doc-1", visible=frozenset({7})),
                                                       session="session-1"))
    assert isinstance(lifecycle._steps.get(THREAD), browser_steps.PasswordStep)
    page.fields[7] = ("top", "", "person")
    await settled_submit(THREAD, KEY, "ws://page")
    assert holder.names() == ["offer_login", "drop_offer"]


@pytest.mark.asyncio
async def test_a_submit_with_no_step_opens_the_password_step_before_its_read(monkeypatch, holder):
    """A sign-in the person does alone: their submit's own probe opens the step, then the same submit reads it."""
    use_page(monkeypatch, FakePage(fields={7: ("top", MARKER, "person")}))
    opened = []

    async def opens():
        opened.append(True)
        monkeypatch.setitem(lifecycle._steps, THREAD, _step())

    await capture.person_submit(THREAD, KEY, "ws://page", opens)
    await drain_capture()
    assert opened == [True]
    assert [call[:4] for call in holder.calls] == [("offer_login", KEY, "https://accounts.example.com", "person")]


@pytest.mark.asyncio
async def test_rule7_a_page_the_agent_typed_in_makes_no_offer_from_a_submit_whose_probe_opened_the_step(
        monkeypatch, holder):
    """The agent typed the email itself, so the person's later submit on that document is never offered."""
    use_page(monkeypatch, FakePage(fields={7: ("top", MARKER, "person")}))
    await agent_typed()

    async def opens():
        monkeypatch.setitem(lifecycle._steps, THREAD, _step())

    await capture.person_submit(THREAD, KEY, "ws://page", opens)
    await drain_capture()
    assert isinstance(lifecycle._steps.get(THREAD), browser_steps.PasswordStep)
    assert "offer_login" not in holder.names()


@pytest.mark.asyncio
async def test_a_held_step_skips_the_submit_probe(monkeypatch, holder):
    use_page(monkeypatch, FakePage(fields={7: ("top", MARKER, "person")}))
    open_step(monkeypatch)

    async def never():
        raise AssertionError("the submit probe ran with a step held")

    await capture.person_submit(THREAD, KEY, "ws://page", never)
    await drain_capture()
    assert holder.names() == ["offer_login"]


@pytest.mark.asyncio
async def test_the_submit_probe_and_the_read_share_one_capture_deadline(monkeypatch, holder):
    monkeypatch.setattr(capture, "CAPTURE_TIMEOUT", 0.2)
    use_page(monkeypatch, FakePage(fields={7: ("top", MARKER, "person")}))

    async def hangs():
        await asyncio.Future()

    started = time.monotonic()
    await capture.person_submit(THREAD, KEY, "ws://page", hangs)
    assert time.monotonic() - started < 0.4
    await drain_capture()
    assert "offer_login" not in holder.names()


@pytest.mark.asyncio
async def test_a_failed_submit_probe_logs_its_type_only_and_the_read_still_runs(monkeypatch, holder, caplog):
    use_page(monkeypatch, FakePage(fields={7: ("top", MARKER, "person")}, accounts={"top": "person@example.com"}))

    async def fails():
        raise RuntimeError(f"page said {MARKER}")

    with caplog.at_level("DEBUG"):
        await capture.person_submit(THREAD, KEY, "ws://page", fails)
        await drain_capture()
    assert "RuntimeError" in caplog.text and MARKER not in caplog.text
    assert holder.names() == ["note_username"]


# The pane's half: browser_pane._open_submit_step ------------------------------------------------------------


class Pane:
    def __init__(self, session="session-1"):
        self.probes, self.session_now, self.observed = 0, session, []

    async def probe(self, _known):
        self.probes += 1
        return probe(visit="doc-1", visible=frozenset({7}))

    def source(self) -> browser_pane_state.PageProbe:
        return browser_pane_state.PageProbe(self.probe, lambda: self.session_now,
                                            lambda *args: self.observed.append(args))


@pytest.fixture
def events(monkeypatch):
    seen = []

    async def step_event(thread_id, event, *, observer=None, page=None):
        seen.append((thread_id, event, observer, page))

    monkeypatch.setattr(lifecycle, "step_event", step_event)
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize("held", [
    browser_steps.PersonStep("doc-1", "accounts.example.com", "ws://page", instruction="Sign in", session="session-1"),
    _step(),
], ids=["person", "password"])
async def test_the_pane_probes_only_with_no_step_held(monkeypatch, events, held):
    """A person step is never turned into a password step by a submit: any held step skips the probe."""
    pane = Pane()
    monkeypatch.setattr(browser_pane_state, "pane_probes", lambda _thread: [pane.source()])
    monkeypatch.setitem(lifecycle._steps, THREAD, held)
    await browser_pane._open_submit_step(THREAD)
    assert pane.probes == 0 and events == []


@pytest.mark.asyncio
async def test_the_pane_probe_reaches_the_lifecycle_as_a_probe_event(monkeypatch, events):
    pane = Pane()
    source = pane.source()
    monkeypatch.setattr(browser_pane_state, "pane_probes", lambda _thread: [source])
    await browser_pane._open_submit_step(THREAD)
    [(thread_id, event, observer, page)] = events
    assert (thread_id, event.name, event.session, event.result.shown_nodes) == (THREAD, "probe", "session-1",
                                                                               frozenset({7}))
    assert observer is source.observer and page is None


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["no_pane", "session_ended"])
async def test_no_pane_or_an_ended_session_sends_no_event(monkeypatch, events, case):
    pane = Pane(session=None)
    monkeypatch.setattr(browser_pane_state, "pane_probes", lambda _thread: [] if case == "no_pane" else [pane.source()])
    await browser_pane._open_submit_step(THREAD)
    assert events == []


@pytest.mark.asyncio
async def test_a_deadline_mid_write_still_finishes_the_step_event(monkeypatch):
    """The capture deadline can land while the lifecycle writes the step's row; the write runs to its end."""
    pane, release, finished = Pane(), asyncio.Event(), []

    async def step_event(thread_id, event, *, observer=None, page=None):
        await release.wait()
        finished.append(event.name)

    monkeypatch.setattr(lifecycle, "step_event", step_event)
    monkeypatch.setattr(browser_pane_state, "pane_probes", lambda _thread: [pane.source()])
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(browser_pane._open_submit_step(THREAD), 0.05)
    release.set()
    for _ in range(20):
        if finished:
            break
        await asyncio.sleep(0.01)
    assert finished == ["probe"]
