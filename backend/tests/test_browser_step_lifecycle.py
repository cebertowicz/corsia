"""The decided transition table and complete session/answer journeys with real plan writes."""
import re
from dataclasses import replace
from types import SimpleNamespace

import pytest

from host_access import browser_cdp, browser_control, browser_step_lifecycle as lifecycle
from host_access.browser_cdp import PasswordProbe
from host_access.browser_field_values import hide_field_values
from host_access.browser_session_state import BrowserRuntime, BrowserSessionError, BrowserSessionRecord
from host_access.browser_sessions import BrowserSessionOwner
from host_access.browser_steps import PasswordStep, PersonStep
from tests.test_browser_person_step import PAGE, THREAD, Page, _steps, plan
from tests.plan_close_next_helpers import HUMAN, close_params, plan_update, row


def _probe(visit="visit-one", visible=False, target=PAGE):
    return PasswordProbe(visit, "accounts.example.test", frozenset({42}) if visible else frozenset(), target,
                         present_nodes=frozenset({42}) if visible else frozenset(), shown_nodes=frozenset({42}) if visible else frozenset())


def _person():
    return PersonStep("visit-one", "accounts.example.test", PAGE, session="session-one", instruction="Choose your account")


def _password():
    return PasswordStep("visit-one", "accounts.example.test", PAGE, session="session-one")


def _state(step=None, **kwargs):
    return lifecycle.StepState(step, session="session-one", **kwargs)


def _event(name="probe", visible=False, **kwargs):
    return lifecycle.Event(name, _probe(visible=visible), session="session-one", **kwargs)


@pytest.mark.parametrize("state,event,expected", [
    (_state(_person()), lifecycle.Event("session_ended", session="session-one"),
     {"rules": ("R1",), "end": "interrupted", "clear_answers": True}),
    (_state(_person()), lifecycle.Event("probe", _probe("visit-two"), session="session-two"),
     {"rules": ("R2",), "end": "interrupted", "clear_answers": True}),
    (_state(_person(), row_state="accepted"), _event(),
     {"rules": ("R3",), "end": "done", "answer": lifecycle.Answer(1), "forget_done": "visit-one"}),
    (_state(_person(), row_state="closed"), _event(),
     {"rules": ("R4",), "end": "declined", "answer": lifecycle.Answer(1, True)}),
    (_state(_person()), lifecycle.Event("probe", _probe("visit-two"), session="session-one"),
     {"rules": ("R5",), "end": "settle", "answer": lifecycle.Answer(1)}),
    (_state(_password()), _event(), {"rules": ("R6",), "end": "settle", "answer": lifecycle.Answer(1, finished=True)}),
    (_state(_person()), _event(), {"rules": ("R7",), "refusal": "person", "forget_done": "visit-one"}),
    (_state(answers={("password", "visit-one"): lifecycle.Answer(1, True)}), _event(visible=True),
     {"rules": ("R8",), "refusal": "password_declined"}),
    (_state(answers={("password", "visit-one"): lifecycle.Answer(1, nodes=frozenset({7}))}), _event(visible=True),
     {"rules": ("R9",), "open_kind": "password", "occurrence": 2, "refusal": "password", "forget_done": None}),
    (_state(answers={("person", "visit-one"): lifecycle.Answer(1, True)}), _event("declare"),
     {"rules": ("R10",), "refusal": "person_declined"}),
    (_state(answers={("person", "visit-one"): lifecycle.Answer(1)}), _event("declare"),
     {"rules": ("R11",), "open_kind": "person", "occurrence": 2}),
    (_state(_person()), _event("declare", visible=True), {"rules": ("R12",)}),
    (_state(_password()), _event("declare"), {"rules": ("R13", "R7"), "refusal": "password"}),
    (_state(answers={("password", "visit-one"): lifecycle.Answer(1, nodes=frozenset({42}))}), _event(visible=True),
     {"rules": ("R14",), "open_kind": None, "refusal": None, "forget_done": None}),
    (_state(answers={("password", "visit-one"): lifecycle.Answer(1, nodes=frozenset({42}))}), _event("declare", visible=True),
     {"rules": ("R11",), "open_kind": "person", "occurrence": 1, "refusal": None}),
    (_state(answers={("password", "visit-one"): lifecycle.Answer(1, nodes=frozenset({42})),
                     ("person", "visit-one"): lifecycle.Answer(1, True)}), _event("declare", visible=True),
     {"rules": ("R10",), "open_kind": None, "refusal": "person_declined"}),
    (_state(answers={("password", "visit-one"): lifecycle.Answer(1, nodes=frozenset({42, 43}))}),
     lifecycle.Event("probe", None, session="session-one"),
     {"rules": (), "forget_done": None}),
    (_state(_password(), row_state="accepted"), _event(),
     {"rules": ("R3",), "end": "done", "forget_done": "visit-one", "answer": lifecycle.Answer(1, finished=True)}),
    # However a password step ends, the visit it was on stays restricted.
    (_state(_password(), row_state="closed"), _event(),
     {"rules": ("R4",), "end": "declined", "answer": lifecycle.Answer(1, True, finished=True)}),
    (_state(_password()), lifecycle.Event("probe", _probe("visit-two"), session="session-one"),
     {"rules": ("R5",), "end": "settle", "answer": lifecycle.Answer(1, finished=True)}),
    (_state(), _event("list_tabs", visible=True),
     {"rules": ("R9",), "open_kind": None, "refusal": "password_no_step", "forget_done": None}),
    (_state(_password()), _event("list_tabs", visible=True), {"rules": ("R7",), "refusal": "password"}),
    # After a decline, only the agent's own open of a different address leaves; it opens and ends nothing.
    (_state(answers={("password", "visit-one"): lifecycle.Answer(1, True, finished=True)}), _event("navigate", visible=True),
     {"rules": ("R8",), "refusal": None, "end": None, "open_kind": None, "answer": None}),
    (_state(answers={("password", "visit-one"): lifecycle.Answer(1, True, finished=True)}), _event("list_tabs", visible=True),
     {"rules": ("R8",), "refusal": "password_declined"}),
    # An approved saved login the agent may fill here: a tab list names the fill, and still opens nothing.
    (_state(), _event("list_tabs", visible=True, ready_login=("https://accounts.example.test", "alex")),
     {"rules": ("R9",), "open_kind": None, "refusal": "password_saved_login",
      "ready_login": ("https://accounts.example.test", "alex")}),
    (_state(_password()), _event("list_tabs", visible=True, ready_login=("https://accounts.example.test", "alex")),
     {"rules": ("R7",), "refusal": "password", "ready_login": None}),
], ids=[f"R{i}" for i in range(1, 15)] + ["R14-declare-opens-person", "R14-declare-declined", "no-result-keeps-done",
                                          "forget-on-done-path", "R4-password-finishes-visit", "R5-password-finishes-visit",
                                          "R9-tab-list-opens-nothing", "R7-tab-list-keeps-open-step",
                                          "R8-own-open-leaves", "R8-tab-list-refused",
                                          "R9-tab-list-names-the-fill", "R7-tab-list-keeps-open-step-with-login"])
def test_decide_rule_table_is_pure(state, event, expected):
    before = repr(state)
    decision = lifecycle.decide(state, event)
    for name, value in expected.items():
        assert getattr(decision, name) == value
    assert repr(state) == before
    assert lifecycle.decide(state, event) == decision


@pytest.mark.parametrize("kind", ["person", "password"])
@pytest.mark.parametrize("ending", ["terminate_lease", "shutdown", "session_change", "pane_session_change", "pane_session_gone"])
@pytest.mark.asyncio
async def test_session_end_never_settles_and_agent_close_is_refused(plan, monkeypatch, kind, ending):
    page, db = Page(), plan["db"]
    if kind == "person":
        await browser_control.declare_person_step(THREAD, page.agent_probe, "Choose your account", session="session-one")
    else:
        page.show("visit-one", frozenset({42}))
        with pytest.raises(BrowserSessionError, match="asks for a password"):
            await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",), session="session-one")
    [original] = _steps(db)
    owner = BrowserSessionOwner(namespace="corsia-step-test")
    runtime = BrowserRuntime(BrowserSessionRecord(THREAD, "session-one", lease_id="lease-one"))
    owner._sessions[THREAD] = runtime

    async def endpoint(_command):
        return PAGE

    async def probe(_endpoint, known):
        return await page.agent_probe(known)

    async def observe(_runtime):
        return SimpleNamespace(alive=False, artifacts_absent=True)

    monkeypatch.setattr(browser_cdp, "page_endpoint", endpoint)
    monkeypatch.setattr(browser_cdp, "page_password_probe", probe)
    monkeypatch.setattr(owner, "_observe", observe)
    with pytest.raises(BrowserSessionError, match="person's to complete"):
        await owner.close_thread(THREAD)
    assert owner._sessions[THREAD] is runtime
    assert row(db, original["id"])["state"] == "pending"
    if ending.startswith("pane_session"):
        browser_control.pane_connected(THREAD, "pane", None, page.pane_probe,
                                       session=lambda: owner.session_identity(THREAD))
        step = lifecycle._steps[THREAD]
        if ending == "pane_session_change":
            owner._sessions[THREAD] = BrowserRuntime(replace(runtime.record, session="session-two"))
        else:
            owner._sessions.pop(THREAD)
        page.show("visit-two")
        assert not await lifecycle._reprobe(THREAD, step)
    elif ending == "session_change":
        page.show("visit-two")
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",), session="session-two")
    else:
        if ending == "terminate_lease":
            await owner.terminate_lease("lease-one")
        else:
            await owner.shutdown()
        assert THREAD not in owner._sessions
        page.show("visit-two")
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",), session="session-two")
    # The person still has the step, and the agent hears that its browser restarted.
    assert row(db, original["id"])["state"] == "pending"
    wake = db.execute(
        "SELECT content FROM messages WHERE thread_id=? AND content LIKE ?",
        (THREAD, "%browser.person_step_interrupted%"),
    ).fetchone()
    assert "The shared browser closed or restarted, without you closing it" in wake["content"]
    assert THREAD not in lifecycle._steps
    assert not any(event.endswith("_settled") for event in plan["events"])
    assert not browser_control.password_page(THREAD)


@pytest.mark.parametrize("kind", ["person", "password"])
@pytest.mark.parametrize("operation", ["mark_done", "close_node"])
@pytest.mark.parametrize("hide_then_show", [False, True], ids=["field-stays", "field-reappears"])
@pytest.mark.asyncio
async def test_answers_end_live_steps_and_only_done_allows_a_new_occurrence(plan, kind, operation, hide_then_show):
    """Defects 2/3: both kinds honor a decline; a done row never remains the agent's wait target."""
    page, db = Page(), plan["db"]

    async def ask():
        if kind == "person":
            await browser_control.declare_person_step(THREAD, page.agent_probe, "Approve the sign-in")
        else:
            await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",))

    if kind == "password":
        page.show("visit-one", frozenset({42}))
        with pytest.raises(BrowserSessionError, match="asks for a password"):
            await ask()
    else:
        await ask()
    [original] = _steps(db)
    params = close_params(db, operation, original["id"])
    if operation == "close_node":
        params["reason"] = "Not now"
    plan_update(db, plan["plan"].id, operation, params, actor=HUMAN)
    if hide_then_show:
        page.show("visit-one")
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",))
    if kind == "password":
        page.show("visit-one", frozenset({42}))
    if operation == "close_node":
        for _ in range(2):
            with pytest.raises(BrowserSessionError, match="The person declined") as refused:
                await ask()
            assert "attention list" not in str(refused.value)
        assert len(_steps(db)) == 1
        assert THREAD not in lifecycle._steps
        assert plan["events"].count(f"{kind}_step_declined") == 1
    elif kind == "password" and not hide_then_show:
        # R14: the person marked the field they were asked about done, so it no longer holds the agent.
        await ask()
        assert len(_steps(db)) == 1
        assert THREAD not in lifecycle._steps
        assert not browser_control.password_page(THREAD)
    else:
        if kind == "password":
            with pytest.raises(BrowserSessionError, match="asks for a password"):
                await ask()
        else:
            await ask()
        first, second = _steps(db)
        assert first["id"] != second["id"] and second["state"] == "pending"
        assert lifecycle._steps[THREAD].node_id == second["id"]
        assert lifecycle._steps[THREAD].occurrence == 2
        assert not any(event.endswith("_declined") for event in plan["events"])


async def _done_with_field_showing(plan, page, nodes=frozenset({42})):
    """Open a sign-in step on a visible field, then have the person mark it done with the field still showing."""
    page.show("visit-one", nodes)
    with pytest.raises(BrowserSessionError, match="asks for a password"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",))
    [original] = _steps(plan["db"])
    plan_update(plan["db"], plan["plan"].id, "mark_done", close_params(plan["db"], "mark_done", original["id"]),
                actor=HUMAN)


@pytest.mark.asyncio
async def test_a_done_answer_releases_snapshot_and_click_while_the_field_still_shows(plan):
    page = Page()
    await _done_with_field_showing(plan, page)
    for command in (("snapshot",), ("tab", "list"), ("click", "@e3")):
        assert await browser_control.require_page_access(THREAD, page.agent_probe, command) is None
    assert len(_steps(plan["db"])) == 1 and THREAD not in lifecycle._steps


@pytest.mark.asyncio
async def test_while_a_done_field_still_shows_only_commands_that_cannot_show_it_run(plan):
    """A field may display what the person typed (text type, show-password toggle), so reads that render it or run
    a page script stay refused and a snapshot hides field values, for the rest of the visit."""
    page = Page()
    await _done_with_field_showing(plan, page)
    allowed = (("snapshot",), ("snapshot", "-i"), ("click", "@e3"), ("get", "text", "@e3"), ("get", "attr", "@e3", "href"),
               ("wait", "2000"), ("wait", "@e3", "--state", "hidden"), ("wait", "--load", "networkidle"),
               ("wait", "--url", "**/home"), ("wait", "--text", "Welcome"), ("get", "title"), ("is", "visible", "@e3"),
               ("fill", "@e3", "x"), ("scroll", "down", "300"))
    # A CSS selector could test a value attribute that holds what was typed, by matching or failing to.
    probe = "input[value^=a]"
    by_selector = (("click", probe), ("dblclick", probe), ("hover", probe), ("focus", probe), ("fill", probe, "x"),
                   ("type", probe, "x"), ("select", probe, "x"), ("check", probe), ("uncheck", probe),
                   ("scrollintoview", probe), ("get", "count", probe), ("get", "text", probe), ("get", "box", probe),
                   ("get", "styles", probe), ("get", "attr", probe, "href"), ("is", "visible", probe), ("wait", probe),
                   ("wait", "#next", "--state", "hidden"), ("wait", "--load", "load", probe))
    refused = (("screenshot", "shot.png"), ("pdf", "page.pdf"), ("get", "html", "body"), ("read",),
               ("snapshot", "--json"), ("keyboard", "type", "x"), ("diff", "snapshot"), ("find", "role", "textbox"),
               ("eval", "1"), ("get", "value", "@e7"), ("get", "attr", "@e7", "value"), ("get", "attr", "@e7", " Value"),
               ("get", "attr", "@e7"), ("wait", "--fn", "window.x"), ("wait", "-f", "window.x"),
               ("wait", "--download", "f.zip"), ("wait", "--text", "--fn", "window.x"), ("wait", "--load"),
               *by_selector)

    async def other_field(_target):
        return 7

    async def check_visit():
        for command in allowed:
            access = await browser_control.check_page_access(THREAD, page.agent_probe, command, resolve=other_field)
            assert access.filled_field_visit and access.note is None, command
        for command in refused:
            with pytest.raises(BrowserSessionError) as refusal:
                await browser_control.check_page_access(THREAD, page.agent_probe, command, resolve=other_field)
            assert "attention list" not in str(refusal.value), command

    await check_visit()
    # A show-password control can swap the field for a new text input holding what was typed: the probe then sees
    # no password field, so the visit itself stays restricted, and its new input's value with it.
    page.show("visit-one")
    await check_visit()
    page.show("visit-two")
    for command in (("snapshot",), ("screenshot", "shot.png"), ("get", "value", "@e7"), ("wait", "--fn", "window.x")):
        access = await browser_control.check_page_access(THREAD, page.agent_probe, command, resolve=other_field)
        assert not access.filled_field_visit
    assert len(_steps(plan["db"])) == 1


@pytest.mark.asyncio
async def test_a_step_settled_by_its_field_hiding_leaves_the_visit_restricted(plan):
    """The person types, then presses the page's own show-password control (or the page hides the form) before
    marking done: the step settles (R6), and a text input the page swapped in may hold what they typed."""
    page = Page()
    page.show("visit-one", frozenset({42}))
    with pytest.raises(BrowserSessionError, match="asks for a password"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",))
    page.show("visit-one")

    async def swapped_input(_target):
        return 77

    access = await browser_control.check_page_access(THREAD, page.agent_probe, ("snapshot",), resolve=swapped_input)
    assert access.filled_field_visit and THREAD not in lifecycle._steps
    for command in (("get", "value", "@e9"), ("get", "attr", "@e9", "value"), ("screenshot", "shot.png"), ("eval", "1")):
        with pytest.raises(BrowserSessionError):
            await browser_control.check_page_access(THREAD, page.agent_probe, command, resolve=swapped_input)
    page.show("visit-two")
    for command in (("snapshot",), ("get", "value", "@e9"), ("screenshot", "shot.png")):
        access = await browser_control.check_page_access(THREAD, page.agent_probe, command, resolve=swapped_input)
        assert not access.filled_field_visit


@pytest.mark.asyncio
async def test_a_step_settled_by_the_page_moving_on_restricts_only_the_page_it_was_on(plan):
    """The person signs in and the page moves on (R5): the new page is the agent's as before, and the page the step
    was on stays restricted whenever it is shown again."""
    page = Page()
    page.show("visit-one", frozenset({42}))
    with pytest.raises(BrowserSessionError, match="asks for a password"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",))

    async def swapped_input(_target):
        return 77

    page.show("visit-two")
    for command in (("snapshot",), ("get", "value", "@e9"), ("screenshot", "shot.png"), ("eval", "1")):
        access = await browser_control.check_page_access(THREAD, page.agent_probe, command, resolve=swapped_input)
        assert not access.filled_field_visit and access.note is None, command
    assert THREAD not in lifecycle._steps
    page.show("visit-one")
    assert (await browser_control.check_page_access(THREAD, page.agent_probe, ("snapshot",))).filled_field_visit
    for command in (("get", "value", "@e9"), ("screenshot", "shot.png"), ("eval", "1")):
        with pytest.raises(BrowserSessionError):
            await browser_control.check_page_access(THREAD, page.agent_probe, command, resolve=swapped_input)
    assert len(_steps(plan["db"])) == 1


@pytest.mark.parametrize("snapshot, expected", [
    # Real agent-browser 0.31.2 lines: a text-type field and a toggled field show the value, a password field bullets.
    ("- textbox [ref=e1]: plain one\n- textbox [ref=e2]: Typed1", "- textbox [ref=e1]: [value hidden]\n- textbox [ref=e2]: [value hidden]"),
    ("- textbox [ref=e2]: Typed1\n  - StaticText \"Typed1\"\n- button \"Show\" [ref=e3]",
     "- textbox [ref=e2]: [value hidden]\n- button \"Show\" [ref=e3]"),
    ("- Iframe [ref=e2]\n  - textbox [ref=e3]: Typed1\n    - StaticText \"Typed1\"\n  - button \"Go\" [ref=e4]",
     "- Iframe [ref=e2]\n  - textbox [ref=e3]: [value hidden]\n  - button \"Go\" [ref=e4]"),
    ("- textbox \"Email\" [ref=e1] [required]: me]: x [ref=e9]", "- textbox \"Email\" [ref=e1] [required]: [value hidden]"),
    ("- textbox \"Email\" [ref=e1]\n- searchbox [ref=e2]", "- textbox \"Email\" [ref=e1]\n- searchbox [ref=e2]"),
    ("- combobox: Typed1", "- combobox [value hidden]"),
    ("- heading \"Sign in\" [level=1]\n- StaticText \"Welcome\"", "- heading \"Sign in\" [level=1]\n- StaticText \"Welcome\""),
])
def test_hide_field_values_hides_every_value_and_the_text_beneath_it(snapshot, expected):
    listed = re.findall(r'- (\S+)(?: "([^"]*)")? \[(?:[^\]]*, )?ref=(e\d+)\]', snapshot)
    refs = {ref: {"role": role, "name": name} for role, name, ref in listed}
    assert hide_field_values(snapshot, refs, interactive=False) == expected


_SNAPSHOT_JSON = '{"success": true, "data": {"snapshot": "- textbox [ref=e2]: Typed1\\n- button \\"Go\\" [ref=e3]", "refs": {"e2": {"role": "textbox", "name": ""}, "e3": {"role": "button", "name": "Go"}}}}'


def test_a_snapshot_with_a_filled_field_showing_keeps_only_hidden_values():
    from host_access.browser_cli import CommandResult, render_model_result
    from host_access.browser_field_values import hidden_snapshot

    hidden = hidden_snapshot(CommandResult(0, _SNAPSHOT_JSON, "warning on stderr: Typed1"), interactive=False)
    assert render_model_result(hidden, redactions={}) == "- textbox [ref=e2]: [value hidden]\n- button \"Go\" [ref=e3]"
    # Anything but one JSON object carrying data.snapshot could carry the value, so none of it is returned.
    for result in (
        CommandResult(0, f"warning: daemon restarted\n{_SNAPSHOT_JSON}", ""),
        CommandResult(0, "- textbox [ref=e2]: Typed1", ""),
        CommandResult(0, '{"success": true, "data": {"result": "Typed1"}}', ""),
        CommandResult(1, _SNAPSHOT_JSON, "Typed1"),
        CommandResult(0, _SNAPSHOT_JSON, "", timed_out=True),
        CommandResult(0, _SNAPSHOT_JSON, "", completion="interrupted"),
    ):
        assert hidden_snapshot(result, interactive=False) is None


@pytest.mark.asyncio
async def test_a_new_field_after_done_asks_the_person_again(plan):
    page = Page()
    await _done_with_field_showing(plan, page)
    page.show("visit-one", frozenset({42, 43}))
    with pytest.raises(BrowserSessionError, match="asks for a password"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",))
    first, second = _steps(plan["db"])
    assert second["state"] == "pending" and lifecycle._steps[THREAD].occurrence == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [("tab",), ("tab", "list")])
async def test_listing_tabs_on_a_password_page_is_refused_and_opens_no_step(plan, command):
    page = Page()
    page.show("visit-one", frozenset({42}))
    with pytest.raises(BrowserSessionError) as refused:
        await browser_control.require_page_access(THREAD, page.agent_probe, command)
    assert str(refused.value) == browser_control.PASSWORD_PAGE_NO_STEP
    assert _steps(plan["db"]) == [] and THREAD not in lifecycle._steps and plan["events"] == []
    # The page stays read-guarded, and any other command still hands it to the person as before.
    assert browser_control._guarded_visits[THREAD]["visit-one"].seen_nodes == frozenset({42})
    with pytest.raises(BrowserSessionError, match="in their Needs you list"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",))
    assert len(_steps(plan["db"])) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("while_open", [frozenset({42, 43}), frozenset({44})], ids=["confirm_field", "replaced_input"])
async def test_a_field_shown_while_the_step_is_open_is_finished_with_it(plan, while_open):
    page = Page()
    page.show("visit-one", frozenset({42}))
    with pytest.raises(BrowserSessionError, match="asks for a password"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",))
    # A confirm field appears, or the page swaps its input, while the person still has the step.
    page.show("visit-one", while_open)
    with pytest.raises(BrowserSessionError, match="asks for a password"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",))
    [original] = _steps(plan["db"])
    plan_update(plan["db"], plan["plan"].id, "mark_done", close_params(plan["db"], "mark_done", original["id"]),
                actor=HUMAN)
    assert await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",)) is None
    assert len(_steps(plan["db"])) == 1 and THREAD not in lifecycle._steps


@pytest.mark.asyncio
async def test_a_field_hidden_then_shown_again_after_done_asks_the_person_again(plan):
    page = Page()
    await _done_with_field_showing(plan, page)
    assert await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",)) is None
    page.show("visit-one")
    assert await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",)) is None
    page.show("visit-one", frozenset({42}))
    with pytest.raises(BrowserSessionError, match="asks for a password"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",))
    assert lifecycle._steps[THREAD].occurrence == 2


@pytest.mark.asyncio
async def test_declare_after_done_with_the_same_fields_showing_opens_a_person_step(plan):
    """The password part is finished; an e-signature or MFA step the agent declares still reaches the person."""
    page = Page()
    await _done_with_field_showing(plan, page)
    await browser_control.declare_person_step(THREAD, page.agent_probe, "Draw your signature")
    first, second = _steps(plan["db"])
    assert first["state"] != "pending" and second["state"] == "pending"
    assert isinstance(lifecycle._steps[THREAD], PersonStep)
    assert lifecycle._steps[THREAD].node_id == second["id"]
    with pytest.raises(BrowserSessionError, match="person"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",))


@pytest.mark.asyncio
async def test_declare_after_done_when_a_new_field_shows_asks_the_password_again(plan):
    page = Page()
    await _done_with_field_showing(plan, page)
    page.show("visit-one", frozenset({42, 43}))
    with pytest.raises(BrowserSessionError, match="asks for a password"):
        await browser_control.declare_person_step(THREAD, page.agent_probe, "Draw your signature")
    first, second = _steps(plan["db"])
    assert second["state"] == "pending" and isinstance(lifecycle._steps[THREAD], PasswordStep)
    assert lifecycle._steps[THREAD].occurrence == 2


@pytest.mark.asyncio
async def test_declare_after_done_and_a_declined_person_step_stays_declined(plan):
    page = Page()
    await _done_with_field_showing(plan, page)
    await browser_control.declare_person_step(THREAD, page.agent_probe, "Draw your signature")
    _, person = _steps(plan["db"])
    plan_update(plan["db"], plan["plan"].id, "close_node",
                {**close_params(plan["db"], "close_node", person["id"]), "reason": "Not now"}, actor=HUMAN)
    with pytest.raises(BrowserSessionError, match="declined"):
        await browser_control.declare_person_step(THREAD, page.agent_probe, "Draw your signature")
    assert len(_steps(plan["db"])) == 2 and THREAD not in lifecycle._steps


@pytest.mark.asyncio
async def test_a_done_field_stays_read_guarded(plan):
    """The agent runs on the page again, but scripts and value reads of the field the person filled in stay refused."""
    page = Page()
    await _done_with_field_showing(plan, page)

    async def locate(node):
        async def resolve(_target):
            return node
        return resolve

    assert await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",)) is None
    with pytest.raises(BrowserSessionError, match="stay refused"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("eval", "document.title"))
    with pytest.raises(BrowserSessionError, match="stay refused"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("get", "value", "@e1"),
                                                  resolve=await locate(42))
    with pytest.raises(BrowserSessionError, match="stay refused"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("get", "value", "@e1"),
                                                  resolve=await locate(None))
    # Another field on the visit may be one a show-password control swapped in, so it doesn't read either; on
    # the next visit it reads as before.
    with pytest.raises(BrowserSessionError, match="filled in a password field"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("get", "value", "@e2"),
                                                  resolve=await locate(7))
    page.show("visit-two")
    assert await browser_control.require_page_access(THREAD, page.agent_probe, ("get", "value", "@e2"),
                                                     resolve=await locate(7)) is None


def test_other_target_never_settles_and_declare_cannot_end_a_password_step():
    step = _password()
    state = _state(step)
    other = lifecycle.Event("probe", _probe("visit-two", target="another-target"), session="session-one")
    assert lifecycle.decide(state, other).end is None
    assert lifecycle.decide(state, _event("declare")).end is None
    assert lifecycle.decide(state, _event(visible=True)).refusal == "password"


@pytest.mark.parametrize("kind", ["person", "password"])
@pytest.mark.asyncio
async def test_row_read_failure_preserves_the_live_step_and_retry_recovers(plan, monkeypatch, kind):
    from plans.public import PlanError

    page = Page()
    if kind == "person":
        await browser_control.declare_person_step(THREAD, page.agent_probe, "Choose your account")
    else:
        page.show("visit-one", frozenset({42}))
        with pytest.raises(BrowserSessionError):
            await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",))
    step = lifecycle._steps[THREAD]
    original = lifecycle._step_row_state

    def fail(_node_id):
        raise PlanError("fixture row read failure")

    monkeypatch.setattr(lifecycle, "_step_row_state", fail)
    # A held step means its task exists, so its normal refusal holds even though the row can't be read.
    with pytest.raises(BrowserSessionError, match="asks for a password" if kind == "password" else "person's to complete"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",))
    assert lifecycle._steps[THREAD] is step
    assert row(plan["db"], step.node_id)["state"] == "pending"
    assert plan["events"] == [f"{kind}_step_opened"]
    monkeypatch.setattr(lifecycle, "_step_row_state", original)
    with pytest.raises(BrowserSessionError, match="person's to complete"):
        await browser_control.require_page_access(THREAD, page.agent_probe, ("snapshot",))
    assert lifecycle._steps[THREAD] is step


@pytest.mark.asyncio
async def test_input_in_the_same_pass_as_a_stop_still_stops_the_reprobe_loop():
    """_stop_reprobe cancels the loop; input landing in that same loop pass must not keep it probing (#3364)."""
    import asyncio
    step = SimpleNamespace(input_seen=asyncio.Event(), last_input=None)
    task = asyncio.create_task(lifecycle._reprobe_loop(THREAD, step))
    await asyncio.sleep(0.01)  # Inside the wait for input.
    step.input_seen.set()
    task.cancel()
    try:
        async with asyncio.timeout(1):
            await asyncio.gather(task, return_exceptions=True)
    finally:
        stopped = task.done()
        task.cancel()
    assert stopped and task.cancelled()
