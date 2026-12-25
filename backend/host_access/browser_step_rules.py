"""The pure step decisions R1-R14; browser_step_lifecycle owns the lifecycle effects around them."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Literal, Mapping

from host_access.browser_cdp import PasswordProbe
from host_access.browser_steps import DONE_STATES, BrowserStep, PasswordStep, PersonStep


Kind = Literal["password", "person"]


@dataclass(frozen=True)
class Answer:
    count: int
    declined: bool = False
    # The password fields the person finished (a done answer only); they stay theirs until seen hidden (R14).
    nodes: frozenset[int] = frozenset()
    # A password step ended on this visit (done, declined, or its field hidden: R3, R4, R6), so what the person
    # typed may still be on the page. Kept for the visit even once the field is gone: a show-password control can
    # swap it for a text input holding what they typed (browser_control).
    finished: bool = False


@dataclass(frozen=True)
class Event:
    name: str
    result: PasswordProbe | None = None
    session: str | None = None
    instruction: str = ""
    agent_close: bool = False
    shutdown: bool = False
    # The one saved login the guard's lookup found ready for this page (its site and username), or None.
    ready_login: tuple[str, str] | None = None


@dataclass(frozen=True)
class StepState:
    open: BrowserStep | None = None
    answers: Mapping[tuple[Kind, str], Answer] = field(default_factory=dict)
    row_state: str | None = None
    session: str | None = None


@dataclass(frozen=True)
class Decision:
    rules: tuple[str, ...] = ()
    end: str | None = None
    clear_answers: bool = False
    answer: Answer | None = None
    open_kind: Kind | None = None
    occurrence: int = 0
    refusal: str | None = None
    guard_present: bool = False
    monitor: bool | None = None
    # The visit whose done fields clear: this event saw no visible password field there. Count and decline stay.
    forget_done: str | None = None
    # The open password step's fields after this event: a field shown while the step is open (a confirm
    # field, a page replacing its input) is one the person finishes with it, so a done answer holds it.
    step_nodes: frozenset[int] | None = None
    # The saved login behind a "password_saved_login" refusal (its site and username), for the caller's text.
    ready_login: tuple[str, str] | None = None


def _kind(step: BrowserStep) -> Kind:
    return "password" if isinstance(step, PasswordStep) else "person"


def _session_changed(state: StepState, event: Event) -> bool:
    return event.session is not None and (
        state.session is not None and event.session != state.session
        or state.open is not None and event.session != state.open.session
    )


def decide(state: StepState, event: Event) -> Decision:
    """R1-R14 in precedence order, plus one rule on every path: an event whose result shows no password field
    names that visit in `forget_done`, so a field that shows again is asked about again. Every rule here reads the
    probe's shown fields (browser_shown), never its box-visible ones: a field the person can't see opens no step
    and ends one. No writes, clock, task scheduling or plan reads."""
    decision = _decide_rules(state, event)
    if event.ready_login is not None and asks_for_sign_in(decision):
        # An approved saved login the agent may fill: the page stays the agent's, and the refusal names the fill.
        decision = replace(decision, open_kind=None, refusal="password_saved_login", ready_login=event.ready_login)
    if (result := event.result) is not None and not result.shown_nodes:
        decision = replace(decision, forget_done=result.visit)
    return decision


def asks_for_sign_in(decision: Decision) -> bool:
    """Whether the refusal sends the agent to the person for a password: by the step it opens, or a tab list's own words."""
    return decision.open_kind == "password" or decision.refusal == "password_no_step"


def _decide_rules(state: StepState, event: Event) -> Decision:
    step, result = state.open, event.result
    if event.name == "session_ended":  # R1: no page observation can prove completion across sessions.
        return Decision(("R1",), end=("unsettled" if event.agent_close else "interrupted") if step else None,
                        clear_answers=True)
    if event.name in {"pane_probe_available", "pane_probe_gone"}:
        return Decision(monitor=event.name == "pane_probe_available")
    if _session_changed(state, event):  # R2 also clears answers when the prior session had no open step.
        following = _decide_rules(StepState(session=event.session), event)
        return replace(following, rules=("R2",) + following.rules,
                       end="interrupted" if step else None, clear_answers=True)
    end, rule = None, None
    if step is not None:
        if state.row_state is not None:
            end, rule = ("done", "R3") if state.row_state in DONE_STATES else ("declined", "R4")
        elif result is not None and result.target == step.target:
            if result.visit != step.visit:
                end, rule = "settle", "R5"
            elif isinstance(step, PasswordStep) and not result.shown_nodes and event.name != "declare":
                end, rule = "settle", "R6"
        if end is not None:
            assert rule is not None
            done_nodes = step.nodes if end == "done" and isinstance(step, PasswordStep) else frozenset()
            # A password step that ends on its own visit (done, declined, or its field hidden) leaves what the
            # person typed on that page; R5 means the visit changed, so it is gone with it.
            finished = (isinstance(step, PasswordStep) and rule != "R5"
                        or state.answers.get((_kind(step), step.visit), Answer(0)).finished)
            answer = Answer(step.occurrence, end == "declined", done_nodes, finished)
            answers = dict(state.answers)
            answers[(_kind(step), step.visit)] = answer
            following = _decide_rules(StepState(answers=answers, session=state.session), event)
            same_person_visit = isinstance(step, PersonStep) and result is not None and result.visit == step.visit
            return replace(following, rules=(rule,) + following.rules, end=end, answer=answer,
                           guard_present=same_person_visit)
        if event.name == "declare" and isinstance(step, PersonStep) and result is not None and result.visit == step.visit:
            return Decision(("R12",))
        grown = None
        if (isinstance(step, PasswordStep) and result is not None and result.target == step.target
                and not result.shown_nodes <= step.nodes):
            grown = step.nodes | result.shown_nodes
        return Decision(("R13", "R7") if event.name == "declare" else ("R7",),
                        refusal="password" if isinstance(step, PasswordStep) else "person", step_nodes=grown)
    if result is None:
        return Decision()
    if result.shown_nodes:
        answer = state.answers.get(("password", result.visit), Answer(0))
        if answer.declined:
            # The agent's own browser_open to a different address leaves the declined page, as under R9; the
            # decline is keyed to this visit, so every other command while still on it stays refused. Opening
            # the page again later is a new visit, and R9 then opens a new task for it.
            return Decision(("R8",)) if event.name == "navigate" else Decision(("R8",), refusal="password_declined")
        if not result.shown_nodes <= answer.nodes:
            # The agent's own browser_open to a different address leaves the page; leaving shows nothing the
            # person typed, so it is neither refused nor turned into a task named after a page nobody asked for.
            if event.name == "navigate":
                return Decision(("R9",))
            # Listing tabs reads only each tab's title and address, so it is refused like any command here
            # but asks the person for nothing: an agent leaving a page it shouldn't be on gets no task for it.
            if event.name == "list_tabs":
                return Decision(("R9",), refusal="password_no_step")
            return Decision(("R9",), open_kind="password", occurrence=answer.count + 1, refusal="password")
        # R14: the person finished these fields, so the page is the agent's again. A declare asks for
        # a different step (e-signature, MFA), so it goes on to R10/R11.
        if event.name != "declare":
            return Decision(("R14",))
    if event.name == "declare":
        answer = state.answers.get(("person", result.visit), Answer(0))
        if answer.declined:
            return Decision(("R10",), refusal="person_declined")
        return Decision(("R11",), open_kind="person", occurrence=answer.count + 1)
    return Decision()
