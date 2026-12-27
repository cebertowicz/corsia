"""Who pauses and resumes a plan (pause contract rule 1, #1969).

The person pauses or resumes a plan, and so may the coordinator of another
agent's plan (its project's conductor or the CORSIA agent); a pause the person
set is lifted on their word. An agent that wants to come back to a task later
schedules it instead (``plans.scheduled_wait``), and a pause call tells
it so in one line.

What may start a paused agent's Turn (rules 2 and 3, #1971) lives here too:
people reach it, and anything automatic lands in its digest instead.
"""

from __future__ import annotations

import json

from plans.errors import PlanRefusal
from plans.scheduled_wait import pause_refusal

RESUME_REFUSAL = (
    "Only the person or their conductor resumes a paused plan. Tell them if it is needed now."
)
NODE_RESUME_REFUSAL = (
    "The user paused this task; only they resume it. Pick up your next task."
)


def thread_paused_since(db, thread_id: str) -> str | None:
    """Return when this thread's plan was paused, or ``None`` if it runs.

    Rule 5 (#1973): a Turn claiming inputs stamps this on each of them, so the
    line opening a paused agent's input is stored with the input and replays
    byte for byte on every harness (``core.message_history``).
    """
    return _paused_plan(db, thread_id)[1]


def _paused_plan(db, thread_id: str) -> tuple[str | None, str | None]:
    """Return this thread's plan and when it was paused, if it is."""
    from plans.wait_causes import paused_since

    plan = db.execute(
        "SELECT id, state FROM plans WHERE owner_kind='thread' AND owner_id=?",
        (thread_id,),
    ).fetchone()
    if plan is None:
        return None, None
    plan_id = str(plan["id"])
    return plan_id, paused_since([(None, plan)], db=db).get(plan_id)


#: Inputs that are not a person's message yet still reach a paused agent: the
#: user's decision answer. A scheduled wake is not one: only the agent's own
#: tool creates schedules and nothing records whether the user asked, so while
#: paused it lands in the digest (#2286 records that provenance).
_REACH_PAUSED_EVENTS = frozenset({"plan.decision_answered"})


def reaches_paused_agent(row) -> bool:
    """Whether this queued input may start a paused agent's Turn.

    The user's message or decision answer, another agent's message, and the
    continuation of a Turn a restart interrupted do. A worker's completion, a
    connected system's event, a scheduled wake and plan news do not.
    """
    metadata = json.loads(row["metadata"] or "{}")
    if not isinstance(metadata, dict):
        return False
    if row["role"] == "user":
        return not metadata.get("completion")
    return (
        metadata.get("event_type") in _REACH_PAUSED_EVENTS
        or "restart_registration_id" in metadata
    )


def waits_on_resume(db, plan, projected) -> bool:
    """Whether a paused worker's stop is not news for its parent; ``projected`` holds its open steps.

    Paused together, a worker left with only work it set aside has stopped, and
    its parent reads that in its next digest (#5025). One that still has work it
    can do has not stopped: the resume restarts it. Nor has one whose step waits
    on a helper this pause stopped too, as it would with nothing paused. A pause
    on the worker alone is not lifted by its parent, and the news would start a
    Turn of a parent still running, so that parent is not told, then or at the
    resume (#5105).
    """
    from plans import projections

    if plan["state"] != "paused":
        return False
    parent = db.execute(
        "SELECT 1 FROM plans WHERE id=? AND state='paused'", (plan["parent_plan_id"],),
    ).fetchone()
    if parent is None:
        return True
    actionable, _projected = projections.actionable_leaves(db, {**dict(plan), "state": "active"})
    return bool(actionable) or _with_a_helper(db, plan, projected)


def _with_a_helper(db, plan, projected) -> bool:
    """Whether a step is with a helper that a pause above it stopped, not one of its own.

    That helper counts when the step would wait on it with nothing paused, or
    when it has a return the harvest will take after the resume, which wakes the
    worker. One left with only the user's work has neither, nor has one that
    finished only work from before this hand-over or its latest requirements
    (#5323), so the worker has stopped.
    """
    from plans import delegation_harvest, projections, service, wait_causes
    from plans.lifecycle import carried_pauses

    steps = [
        ({"id": node_id}, plan) for node_id, projection in projected.items()
        if any(cause["reason_key"] == wait_causes.DELEGATED_CHILD_PAUSED for cause in projection["causes"])
    ]
    helpers = {str(fact["child_plan_id"]): fact for fact in wait_causes.delegation_facts(steps, db=db).values()}

    def returned(plan_id: str) -> bool:
        step = service._node_row(db, helpers[plan_id]["node_id"])
        return (projections.delegated_work_returned(db, plan_id)
                and delegation_harvest._returned_since(db, step, plan_id))

    return any(
        wait_causes.waits_unpaused(helpers[plan_id], plan=plan, db=db) or returned(plan_id)
        for plan_id in carried_pauses(db, sorted(helpers))
    )


def set_aside_while_paused(db, thread_id: str, rows) -> bool:
    """Move a paused agent's automatic inputs into its digest; True if no Turn starts.

    Rule 2 (#1971): each event or worker completion ends here as a cancelled row
    that says why, plus one digest line the agent reads with its next Turn.
    Nothing is queued for later delivery, so a long pause never becomes a
    flood. Inputs that start no Turn (an already-built digest) stay queued.
    """
    from infra.passive_changes import append_change
    from infra.queued_input_settlement import cancel_queued
    from infra.thread_input_rows import starts_turn

    plan_id, since = _paused_plan(db, thread_id)
    if since is None or any(reaches_paused_agent(row) for row in rows):
        return False
    for row in rows:
        if not starts_turn(row):
            continue
        cancel_queued(db, thread_id, str(row["id"]), int(row["delivery_revision"]),
                      error="held_while_paused")
        append_change(
            db, object_kind="plan", object_id=str(plan_id), change_kind="held",
            summary=f"Arrived while paused: {_one_line(db, row)}",
            details={"message_id": str(row["id"]), "chip": None},
        )
    return True


def held_since(db, paused_at: dict[str, str]) -> set[str]:
    """The plans among ``paused_at`` that ``set_aside_while_paused`` held an input for
    since their pause, in one read.

    The journal stores naive UTC and plans store offset-aware UTC, so the two
    are compared to the second.
    """
    if not paused_at:
        return set()
    marks = ",".join("?" for _ in paused_at)
    return {
        str(row["object_id"])
        for row in db.execute(
            f"""SELECT object_id, MAX(substr(created_at,1,19)) AS last
                FROM context_change_journal
                WHERE object_kind='plan' AND change_kind='held'
                  AND object_id IN ({marks})
                GROUP BY object_id""",
            list(paused_at),
        ).fetchall()
        if str(row["last"]) >= paused_at[str(row["object_id"])][:19]
    }


def turned_since(db, paused_at: dict[str, str]) -> set[str]:
    """The plans among ``paused_at``, each idle when paused, whose agent has had a Turn since.

    A message that starts a paused agent's Turn is never held, so ``held_since``
    does not see it (#5104). An agent idle at the pause had no Turn to end, so
    one still running or ended later began after it. The Turn's start does not
    tell: it is the time its message was sent, which a pause can overtake. A
    Turn the person stopped does not count: Stop leaves an agent quiet. Both
    times are UTC in one ISO form, so they compare as text whether or not they
    carry the offset.
    """
    if not paused_at:
        return set()
    marks = ",".join("?" for _ in paused_at)
    return {
        str(row["id"])
        for row in db.execute(
            f"""SELECT p.id, t.ended_at FROM plans p
                JOIN active_turns t ON t.turn_order=(
                  SELECT MAX(turn_order) FROM active_turns WHERE thread_id=p.owner_id
                )
                WHERE p.id IN ({marks}) AND t.status!='cancelled'""",
            list(paused_at),
        ).fetchall()
        if row["ended_at"] is None or str(row["ended_at"]) > paused_at[str(row["id"])]
    }


def _one_line(db, row) -> str:
    """The held input's own summary, else the first line of what it said.

    A worker's completion names the worker, the first line of its result and
    where the whole result is: its row is cancelled, so this line is all the
    agent gets of it (#1971 review). Plan news is kept whole for the same reason.
    """
    metadata = json.loads(row["metadata"] or "{}")
    metadata = metadata if isinstance(metadata, dict) else {}
    news = _plan_news(metadata, str(row["content"] or ""))
    if news is not None:
        return news
    lines = [line.strip() for line in str(row["content"] or "").splitlines() if line.strip()]
    if metadata.get("completion") and metadata.get("from_thread"):
        from infra.thread_driver import PARENT_COMPLETION_HEADING

        # A Turn-end completion carries a heading line; an explicit
        # `delegate_send(intent="completion")` is the worker's text alone.
        if lines and lines[0] == PARENT_COMPLETION_HEADING:
            lines = lines[1:]
        worker = str(metadata["from_thread"])
        titled = db.execute("SELECT title FROM threads WHERE id=?", (worker,)).fetchone()
        name = (titled["title"] if titled is not None else None) or worker
        result = lines[0] if lines else "(no text)"
        return (f"worker {name} finished: {result[:160]}"
                f" (whole result: delegate_status(thread_id='{worker}'))")
    return (str(metadata.get("summary") or "").strip() or (lines or [""])[0])[:200]


def _plan_news(metadata: dict, content: str) -> str | None:
    """What a held plan wake told the agent, uncut, or ``None`` for any other input (#4487).

    The wake is the agent's sentence, then most often one line of plan facts
    (``plan_wake.with_next``). Its next task is out of date by the time the agent
    reads this, so it goes. News of a worker or a review keeps the rest, which is
    what the worker or reviewer said; other news keeps the reason a task closed. The
    person's transcript line stands in for a sentence another plan's rule withheld.
    The task is named by id where nothing else names it.
    """
    from plans import plan_wake, wake_currency
    from prompts.plan_wakes import WAKE_ASK_RELEASED

    kind = str(metadata.get("event_type") or "").removeprefix("plan.")
    said = wake_currency.is_worker_news(kind) or kind in {
        plan_wake.REVIEW_PASSED, plan_wake.REVIEW_FAILED, plan_wake.REVIEW_MOVED_ON,
    }
    if not said and kind not in {
        plan_wake.ASK_RELEASED, plan_wake.CONDUCTOR_TASK_SETTLED, plan_wake.INTENT_REVISED,
        plan_wake.PREREQUISITE_SETTLED, plan_wake.TASK_CLOSED,
    }:
        return None
    sentence, _, tail = content.rpartition("\n")
    try:
        facts = json.loads(tail)
    except ValueError:  # a settle script's missing result is the sentence alone
        sentence, facts = content, {}
    facts.pop("next", None)
    prefix = WAKE_ASK_RELEASED.format(summary="")
    line = sentence.removeprefix(prefix) if sentence.startswith(prefix) else str(metadata["summary"])
    if said and facts:
        line += f" {json.dumps(facts, sort_keys=True)}"
    # Facts that name the step come with a subject that is the worker's Turn, not a node.
    if not (said and "node_id" in facts) and str(metadata["node_id"]) not in line:
        line += f" (node {metadata['node_id']})"
    if not said and facts.get("reason"):
        line += f" Reason: {facts['reason']}"
    return " ".join(line.split())


def require(operation: str, params, actor, *, provenance: str) -> None:
    """Refuse an agent's pause or resume unless the boundary authorized its coordinator.

    The boundary decides coordinator authority once (``thread_may_mutate``)
    and stamps ``STEER_PROVENANCE``; this reads that stamp rather than
    deciding again.
    """
    from plans.conductor_add import STEER_PROVENANCE

    if actor.kind != "thread":
        return
    if operation in {"pause", "resume"} and provenance == STEER_PROVENANCE:
        return
    if operation == "resume":
        raise PlanRefusal(RESUME_REFUSAL)
    raise PlanRefusal(pause_refusal(params.get("node_id")))
