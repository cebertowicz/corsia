"""Own step decisions, plan effects and monitoring; browser_control alone owns read guards."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field, replace
from typing import Literal, Mapping

from host_access import browser_login_capture, browser_pane_state
from host_access.browser_cdp import PasswordProbe
from host_access.browser_steps import DONE_STATES, BrowserStep, PasswordStep, PersonStep, open_steps
from host_access.browser_step_plan import plan_write as _plan_write, step_row_state as _step_row_state
from host_access.browser_step_plan import write_interruption_wake as _write_interruption_wake
from infra.product_events import emit_product_event

log = logging.getLogger(__name__)
REPROBE_AFTER_INPUT = 0.5
REPROBE_EVERY = 2.0
# Why a step's row closes when the agent closes its browser first; the agent's wake carries it.
SESSION_ENDED_REASON = "The shared browser closed before this task was finished."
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
    if (result := event.result) is not None and not result.shown_nodes:
        decision = replace(decision, forget_done=result.visit)
    return decision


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


_steps = open_steps
_answers: dict[str, dict[tuple[Kind, str], Answer]] = {}
_sessions: dict[str, str | None] = {}
_probe_locks: dict[str, asyncio.Lock] = {}


async def step_event(thread_id: str, event: Event, *,
                     observer: browser_pane_state.Observer | None = None,
                     page: browser_pane_state.PageProbe | None = None) -> Decision:
    """Decide under the transition lock; notify the caller once before applying lifecycle effects.

    ``page`` is the agent's own probe of the page this event observed; a step it opens keeps it to
    re-probe its page while no pane can (AR6).
    """
    async with _probe_locks.setdefault(thread_id, asyncio.Lock()):
        step = _steps.get(thread_id)
        current_state = StepState(step, _answers.get(thread_id, {}), session=_sessions.get(thread_id))
        # R1/R2 never use a row answer; teardown and replacement must not depend on plans.
        if (step is not None and event.name not in {"session_ended", "pane_probe_available", "pane_probe_gone"}
                and not _session_changed(current_state, event)):
            current_state = replace(current_state, row_state=await asyncio.to_thread(_step_row_state, step.node_id))
        decision = decide(current_state, event)
        result = event.result
        if observer is not None:
            observer(result, decision.clear_answers, decision.guard_present)
        if decision.clear_answers:
            _answers.pop(thread_id, None)
        if event.session is not None:
            _sessions[thread_id] = event.session
        if decision.end is not None and step is not None:
            if decision.end == "settle":
                await _settle_step(thread_id, step)
            _stop_reprobe(step)
            _steps.pop(thread_id, None)
            step.ended(thread_id)
            if decision.end == "unsettled":
                await _close_unfinished(step)
            elif decision.end == "interrupted":
                await _wake_interrupted(thread_id, step, shutdown=event.shutdown)
            if decision.answer is not None:
                _answers.setdefault(thread_id, {})[(_kind(step), step.visit)] = decision.answer
            if decision.end == "declined":
                await _emit(f"{step.event_prefix}_declined", thread_id)
        browser_login_capture.step_decided(thread_id, result, decision.end, decision.open_kind)
        if decision.forget_done is not None:
            answers = _answers.get(thread_id, {})
            if (done := answers.get(("password", decision.forget_done))) is not None and done.nodes:
                answers[("password", decision.forget_done)] = replace(done, nodes=frozenset())
        if decision.open_kind is not None:
            assert result is not None
            if decision.open_kind == "password":
                opened: BrowserStep = PasswordStep(result.visit, result.host, result.target,
                                                  session=event.session, occurrence=decision.occurrence,
                                                  nodes=result.shown_nodes, page=page)
            else:
                opened = PersonStep(result.visit, result.host, result.target, instruction=event.instruction,
                                    session=event.session, occurrence=decision.occurrence, page=page)
            await _open_step(thread_id, opened)
        if (current := _steps.get(thread_id)) is not None:
            if decision.step_nodes is not None and isinstance(current, PasswordStep):
                current.nodes = decision.step_nodes
            if decision.monitor is False and current.page is None:
                _stop_reprobe(current)
            elif decision.monitor is True and (current.reprobe is None or current.reprobe.done()):
                _start_reprobe(thread_id, current)
            if isinstance(current, PasswordStep) and decision.refusal == "password" and result is not None and result.shown_nodes:
                current.shown(thread_id)
        if event.name == "session_ended":
            _sessions.pop(thread_id, None)
        return decision


def discard_session(thread_id: str) -> None:
    """Forget in-memory ownership after a failed end hook, without any plan access."""
    if (step := _steps.pop(thread_id, None)) is not None:
        _stop_reprobe(step)
    _answers.pop(thread_id, None)
    _sessions.pop(thread_id, None)


def pane_event(thread_id: str, name: str) -> None:
    """Bridge synchronous pane-presence callbacks to the serialized transition executor."""
    task = asyncio.create_task(step_event(thread_id, Event(name)))
    task.add_done_callback(_pane_event_done)


def _pane_event_done(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception() is not None:
        log.error("browser pane lifecycle event failed", exc_info=task.exception())


def person_input(thread_id: str) -> None:
    """Re-probe scheduling input, with no page or plan transition."""
    if (step := _steps.get(thread_id)) is not None and step.reprobe is not None:
        step.last_input = asyncio.get_running_loop().time()
        step.input_seen.set()


def _page_sources(thread_id: str, step: BrowserStep) -> list[browser_pane_state.PageProbe]:
    """Every connected pane's probe; with none, the agent's own probe of the step's page, so a sign-in the
    person finishes with no pane open still ends its step."""
    return browser_pane_state.pane_probes(thread_id) or ([step.page] if step.page is not None else [])


def _start_reprobe(thread_id: str, step: BrowserStep) -> None:
    if _page_sources(thread_id, step) and (step.reprobe is None or step.reprobe.done()):
        step.reprobe = asyncio.create_task(_reprobe_loop(thread_id, step))


def _stop_reprobe(step: BrowserStep) -> None:
    task, step.reprobe = step.reprobe, None
    if task is not None and task is not asyncio.current_task():
        task.cancel()


async def _reprobe_loop(thread_id: str, step: BrowserStep) -> None:
    """Re-probe after input pauses and at least every REPROBE_EVERY seconds (AR6)."""
    clock = asyncio.get_running_loop().time
    while True:
        next_probe = clock() + REPROBE_EVERY
        while True:
            step.input_seen.clear()
            due = next_probe if step.last_input is None else min(next_probe, step.last_input + REPROBE_AFTER_INPUT)
            try:  # Not wait_for: on Python 3.11 it swallows a stop that lands with input (#3364).
                async with asyncio.timeout(max(0.0, due - clock())):
                    await step.input_seen.wait()
            except TimeoutError:
                break
        step.last_input = None
        try:
            if not await _reprobe(thread_id, step):
                return
        except Exception:
            log.warning("browser-step transition for %s failed; retrying on the next re-probe", thread_id, exc_info=True)


async def _reprobe(thread_id: str, step: BrowserStep) -> bool:
    """Deliver only this step's own target observations through the same transition."""
    probes = _page_sources(thread_id, step)
    current = _steps.get(thread_id)
    if current is None or current is not step or not probes:
        return False
    source = probes[0]
    try:
        result = await source.probe({})
    except Exception as exc:
        log.info("browser-step re-probe for %s failed: %s", thread_id, exc)
        result = None
    session = source.session() if source.session is not None else step.session
    if source.session is not None and session is None:
        await step_event(thread_id, Event("session_ended", session=step.session), observer=source.observer)
        return False
    if result is None or result.target != step.target:
        # Only this step's own page can supply an observation, including its end-time read guard.
        # A changed session still ends the old step unsettled even without a usable page result.
        if session == step.session:
            return True
        result = None
    # A step this probe opens (a new visit's password field) keeps the agent's own probe of the same page.
    await step_event(thread_id, Event("probe", result, session=session), observer=source.observer, page=step.page)
    return _steps.get(thread_id) is step and current.reprobe is not None


async def _open_step(thread_id: str, step: BrowserStep) -> None:
    """One receipt per kind, visit and occurrence; publish state only after the write succeeds."""
    base = f"{step.event_prefix}:{step.visit}"
    node_id = await asyncio.to_thread(_plan_write, "reuse_open_user_step", thread_id,
                                      provenance=step.provenance, title=step.title(),
                                      description=step.description())
    if node_id is None:
        node_id = await asyncio.to_thread(
            _plan_write, "open_user_step", thread_id,
            key=base if step.occurrence == 1 else f"{base}:{step.occurrence}",
            title=step.title(), description=step.description(), provenance=step.provenance,
        )
    if not isinstance(node_id, str) or not node_id:
        raise RuntimeError("browser step row creation returned no node")
    step.node_id = node_id
    _steps[thread_id] = step
    _start_reprobe(thread_id, step)
    await _emit(f"{step.event_prefix}_opened", thread_id)


async def _settle_step(thread_id: str, step: BrowserStep) -> None:
    if step.node_id is None:
        return
    await asyncio.to_thread(_plan_write, "settle_user_step", step.node_id,
                            evidence=step.settlement_evidence, provenance=step.provenance)
    await _emit(f"{step.event_prefix}_settled", thread_id)


async def _close_unfinished(step: BrowserStep) -> None:
    """Close the row of a step its session outlived, so the agent that hit it hears it didn't finish.

    Teardown and session replacement never depend on plans (R1/R2): a failed write is logged, not raised.
    """
    if step.node_id is None:
        return
    try:
        await asyncio.to_thread(_plan_write, "close_user_step", step.node_id,
                                reason=SESSION_ENDED_REASON, provenance=step.provenance)
    except Exception:
        log.warning("browser step %s stays open after its session ended", step.node_id, exc_info=True)


async def _wake_interrupted(thread_id: str, step: BrowserStep, *, shutdown: bool) -> None:
    if step.node_id is None:
        return
    try:
        await asyncio.to_thread(_write_interruption_wake, thread_id, step.node_id, step.session, shutdown=shutdown)
    except Exception:
        log.warning("browser step %s interruption wake failed", step.node_id, exc_info=True)


async def _emit(action: str, thread_id: str) -> None:
    await asyncio.to_thread(emit_product_event, "browser_pane", action, thread_id=thread_id)


def has_step(thread_id: str) -> bool:
    return thread_id in _steps


def password_page(thread_id: str) -> bool:
    return isinstance(_steps.get(thread_id), PasswordStep)


def held_pages(thread_id: str) -> bool:
    """Whether this session has given the person a page (a step is open, or one was settled or declined)."""
    return thread_id in _steps or bool(_answers.get(thread_id))


def finished_visit(thread_id: str, visit: str) -> bool:
    """Whether a password step ended on this visit, so what the person typed may still be there (Answer.finished)."""
    return _answers.get(thread_id, {}).get(("password", visit), Answer(0)).finished
