"""Workflow-attribution values that Plans stores without resolving skills."""

from __future__ import annotations

import json
from typing import Any, Literal

import plans.service as service
from core.size_rating import UNKNOWN as UNKNOWN_SIZE

DIFFICULTIES = frozenset({"routine", "standard", "hard"})
MAX_WORKFLOW_VALUE = 200
_DIFFICULTY_RUBRIC = (
    "workflow steps require difficulty. Ask: is the wanted result clear, is "
    "there a known way to do it here, and is it one piece? Three yes is "
    "routine, one no standard, more hard. Use routine, standard, or hard."
)


def difficulty_rubric() -> str:
    """Return the agent-facing missing-difficulty refusal text."""

    return _DIFFICULTY_RUBRIC


def _optional_text(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise service.PlanInputError(f"{field} must be a non-empty string or null")
    normalized = value.strip()
    if len(normalized) > MAX_WORKFLOW_VALUE:
        raise service.PlanInputError(
            f"{field} exceeds the {MAX_WORKFLOW_VALUE}-character limit"
        )
    return normalized


def creation_values(
    *,
    workflow_ref: Any,
    workflow_version: Any,
    workflow_step: Any,
    difficulty: Any,
) -> tuple[str | None, str | None, str | None, str | None]:
    """Normalize the opaque immutable fields before a node is inserted."""

    reference = _optional_text(workflow_ref, "workflow_ref")
    commit = _optional_text(workflow_version, "workflow_version")
    step = _optional_text(workflow_step, "workflow_step")
    if difficulty is not None and difficulty not in DIFFICULTIES:
        raise service.PlanInputError(
            "difficulty must be one of: routine, standard, hard"
        )
    if step is not None and difficulty is None:
        raise service.PlanInputError(difficulty_rubric())
    return reference, commit, step, difficulty


def rerating(value: Any) -> dict[str, str]:
    """Validate one immutable re-rating event payload."""

    if not isinstance(value, dict) or set(value) != {"level", "reason"}:
        raise service.PlanInputError(
            "difficulty_rerated must be {level, reason}"
        )
    level = value["level"]
    if level not in DIFFICULTIES:
        raise service.PlanInputError(
            "difficulty_rerated.level must be one of: routine, standard, hard"
        )
    reason = _optional_text(value["reason"], "difficulty_rerated.reason")
    if reason is None:
        raise service.PlanInputError("difficulty_rerated.reason is required")
    return {"level": level, "reason": reason}


#: The add reply's line once a phase's run is built.
STEPS_CREATED = (
    "Created this run's steps. Skip an optional one with close_node and a reason."
)
#: Added to the add reply's line when a step of the run carries a hard_if question.
HARD_IF_NOTICE = (
    "A step with a hard_if question is rated as the workflow's default: if the answer "
    "is yes, re-rate that step with edit and difficulty_rerated (level hard, with a reason)."
)
#: Why a required step can't be closed or archived as not done.
REQUIRED_STEP_SKIP = (
    "required workflow step {step} can't be skipped: close it with evidence "
    "(mark_done, request_review, accept) or fail it"
)
#: The same refusal to an agent on a review step, which no agent fails: its routes instead.
REQUIRED_REVIEW_STEP_SKIP = "required workflow step {step} can't be skipped. {route}"


def build_run(db, phase, steps, *, causing_executor: str | None) -> list[dict[str, Any]]:
    """Create one child per resolved step of the run ``phase`` starts, in definition order.

    ``steps`` are the plain steps ``tools.workflow_task_fields`` resolved off the
    database. Every step carries the run's intent and records no actor (a trusted
    writer), so its instruction and check reach the agent the step is handed to.
    A step naming a workflow becomes a child phase built the same way.
    """
    from plans import closure, dependencies, gate_handoff, intent_creation, node_creation

    intent_node_id = intent_creation.canonical(db, phase.id)["id"]
    built: dict[str, Any] = {}
    listed = []
    for step in steps:
        title = step.get("title") or step["id"]
        difficulty = step.get("difficulty") or phase.difficulty
        if difficulty is None:
            raise service.PlanInputError(f"step {step['id']}: {difficulty_rubric()}")
        nested = step.get("workflow")
        by = step.get("by", "agent")
        gate = step.get("gate") if nested is None else None
        gate_mode, gate_state = gate_handoff.mode_for(db, phase, step["id"]) if gate == "acceptance" else (None, None)
        if gate_mode == "agent":
            by = "reviewer"
        check = step.get("check") or f"Done: {title}"
        description = step.get("instruction")
        if gate_mode == "agent":
            description = "\n\n".join(filter(None, (gate_handoff.HANDED_OFF_STEP, description)))
        if by == "person":
            from plans.boundary_fields import PERSON_STEP_DESCRIPTION_LIMIT
            description = description or title
            if step.get("check"):
                description += f"\n\nCheck: {check}"
            if len(description) > PERSON_STEP_DESCRIPTION_LIMIT:
                raise service.PlanInputError(
                    f"step {step['id']}: a person step's instruction must fit "
                    f"{PERSON_STEP_DESCRIPTION_LIMIT} characters; shorten its SKILL.md section"
                )
        node = node_creation.create_node(
            db, phase.plan_id, kind="task" if nested is None else "phase", title=title,
            acceptance_criteria=check, parent_id=phase.id,
            order_key=None, description=description,
            workflow_ref=nested or phase.workflow_ref,
            workflow_version=step.get("version") if nested else phase.workflow_version,
            workflow_step=step["id"], difficulty=difficulty, size=UNKNOWN_SIZE if nested is None else phase.size or UNKNOWN_SIZE,
            checkpoint_exception=False, assignee="user" if by == "person" else None, spawn_kind=None,
            watchdog_budget_seconds=None, follow_up_of=None, actor_id=None,
            provenance="plans.workflow_run", node_id=service._id(),
            intent_node_id=intent_node_id, required_step=step.get("required") is True, workflow_by=by,
            person_step=not (by == "person" and step.get("after")),
            workflow_gate=gate, workflow_gate_mode=gate_mode, workflow_settle=step.get("settle") if by == "reviewer" else None,
        )
        if gate_mode == "dropped" and gate_state is not None:
            closure.close_node(
                node.id, reason=gate_handoff.drop_reason(gate_state), actor_id=None,
                provenance=gate_handoff.PROVENANCE, db=db,
            )
        built[step["id"]] = node
        entry = {"id": node.id, "title": title, "required": step.get("required") is True}
        if by != "agent":
            entry["by"] = by
        if gate_mode in gate_handoff.GATE_HOW:
            entry["gate_mode"] = gate_mode
        if step.get("hard_if"):
            entry["hard_if"] = step["hard_if"]
        if nested:
            entry["steps"] = build_run(db, node, step.get("steps") or (), causing_executor=causing_executor)
        listed.append(entry)
    for step in steps:
        for prior in step.get("after") or ():
            dependencies.add_dependency(
                built[step["id"]].id, built[prior].id, provenance="plans.workflow_run",
                causing_executor=causing_executor, db=db,
            )
    return listed


def _has_hard_if(listed) -> bool:
    return any("hard_if" in entry or _has_hard_if(entry.get("steps", ())) for entry in listed)


def _gate_notices(listed) -> list[str]:
    """One line for each step of the run whose acceptance gate the person handed off."""
    from plans.gate_handoff import GATE_HOW, GATE_NOTICE

    lines = []
    for entry in listed:
        if "gate_mode" in entry:
            lines.append(GATE_NOTICE.format(step=entry["title"], how=GATE_HOW[entry["gate_mode"]]))
        lines.extend(_gate_notices(entry.get("steps", ())))
    return lines


def added(db, node, placing, steps, *, causing_executor: str | None):
    """The add reply: the node, the top of the plan with its landing line, and any run's steps."""
    from plans.boundary import node_projection

    listed = build_run(db, node, steps, causing_executor=causing_executor) if steps else []
    if placing is None and not listed:
        return node
    result: dict[str, Any] = {"node": node_projection(service._node_from_row(db, service._node_row(db, node.id)))}
    if placing is not None:
        result.update(placing)
    if listed:
        result["steps"] = listed
        result["notice"] = " ".join(
            [STEPS_CREATED, *([HARD_IF_NOTICE] if _has_hard_if(listed) else []), *_gate_notices(listed)],
        )
    return result


REVIEWER_ROUTE = (
    "This step is checked by someone else: hand it to a reviewer "
    "(delegate_task with plan_node_id) and accept or send back what they return. "
    "The reviewer gets the step's check and what was asked from the plan; say only where the work is."
)
PERSON_GATE_ROUTE = (
    "This step is the person's review: ask them with block_node on it (owner_kind user, "
    "ask_artifact_id: the file they review). Close it after they answer that ask, not on a chat reply."
)
PERSON_GATE_READY = (
    'Next: "{title}" ({id}) is the person\'s review. Ask them now with block_node on it (owner_kind user, '
    "ask_artifact_id: the file they review), not in chat, and close it after they answer that ask."
)


def person_gates_ready(db, closed_id: str) -> list[str]:
    """The ask line for each person's gate step that closing ``closed_id`` just made ready."""
    from plans import node_waits

    waiting = [row["node_id"] for row in db.execute(
        "SELECT node_id FROM plan_node_dependencies WHERE depends_on_node_id=?", (closed_id,),
    ) if person_gate(db, row["node_id"])]
    unmet = node_waits.unmet_prerequisites(db, waiting, compact=True)
    return [
        PERSON_GATE_READY.format(title=service._node_row(db, node_id)["title"], id=node_id)
        for node_id in waiting if not unmet.get(node_id)
    ]


def _open_step(db, node_id: str):
    """An unfinished workflow step's node row and creation payload, the one record of its flags."""
    node = service._node_row(db, node_id)
    if node["workflow_step"] is None or node["state"] in service._TERMINAL_STATES:
        return None, {}
    return node, creation_payload(db, node_id)


def reader_titles(db, node_ids) -> dict[str, str]:
    """Each node's title as the person reads it outside its plan tree.

    A workflow step keeps its workflow's stage title (Problem brief, Direction
    agreed), which names no subject once it leaves the tree, so it reads as
    ``<run> — <step>``. The run is the outermost workflow phase above the
    step ``build_run`` made: a revision or follow-up moved out from under a
    settled run is first traced back through ``follow_up_of`` to that step, and
    a nested run's steps name the outer run. Not ``commitment_id``, which is
    where cost is attributed: it is the top-level ancestor, or the parent
    plan's task for a worker's run. Every other node reads as its own title;
    an unknown id is absent.
    """
    ids = list(dict.fromkeys(str(node_id) for node_id in node_ids))
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = db.execute(
        f"""WITH RECURSIVE origin(id, at) AS (
                 SELECT id, id FROM plan_nodes WHERE id IN ({marks}) AND workflow_step IS NOT NULL
                 UNION ALL SELECT origin.id, n.follow_up_of FROM origin
                  JOIN plan_nodes n ON n.id = origin.at WHERE n.follow_up_of IS NOT NULL),
             above(id, at) AS (
                 SELECT origin.id, n.parent_id FROM origin
                  JOIN plan_nodes n ON n.id = origin.at AND n.follow_up_of IS NULL
                 UNION ALL SELECT above.id, n.parent_id FROM above
                  JOIN plan_nodes n ON n.id = above.at
                 WHERE NOT (n.kind = 'phase' AND n.workflow_ref IS NOT NULL AND n.workflow_step IS NULL)),
             runs(id, title) AS (
                 SELECT above.id, r.title FROM above JOIN plan_nodes r ON r.id = above.at
                 WHERE r.kind = 'phase' AND r.workflow_ref IS NOT NULL AND r.workflow_step IS NULL)
            SELECT n.id, n.title, runs.title AS run_title
              FROM plan_nodes n LEFT JOIN runs ON runs.id = n.id
             WHERE n.id IN ({marks})""",
        [*ids, *ids],
    ).fetchall()
    return {
        str(row["id"]): f"{row['run_title']} — {row['title']}" if row["run_title"] else row["title"]
        for row in rows
    }


def creation_payload(db, node_id: str) -> dict[str, Any]:
    """A node's creation-event payload, where a workflow step's flags are recorded."""
    row = db.execute(
        "SELECT payload_json FROM plan_node_events WHERE node_id=? AND event='node_created' "
        "ORDER BY created_at,id LIMIT 1", (node_id,),
    ).fetchone()
    return json.loads(row["payload_json"] or "{}") if row is not None else {}


def announced(db, node_id: str, created: dict | None = None) -> bool:
    """Whether a node's moves are news: False for a task created with ``announce`` False.

    The system keeps such a task in step with state outside the plan, so creating, settling
    or closing it is bookkeeping. ``created`` is the creation payload when the caller has it.
    """
    return (creation_payload(db, node_id) if created is None else created).get("announce", True) is not False


NOT_A_STEP = {"workflow_ref": None, "workflow_version": None, "workflow_step": None, "difficulty": None}


def same_step_fields(db, source) -> dict[str, Any]:
    """The creation fields of a send-back's revision: the same step, tried again, under the same rules."""
    if source["workflow_step"] is None:
        return NOT_A_STEP
    created = creation_payload(db, source["id"])
    return {
        **{field: source[field] for field in NOT_A_STEP},
        "required_step": created.get("workflow_required") is True,
        "workflow_by": created.get("workflow_by", "agent"),
        "workflow_gate": created.get("workflow_gate"),
        "workflow_gate_mode": created.get("workflow_gate_mode"),
        "workflow_settle": created.get("workflow_settle"),
    }


#: What a follow-up keeps of its source's step: nothing, the step it counts as, or that step under its rules.
FollowUpStep = Literal["none", "identity", "rules"]


def follow_up_step_fields(db, source, step: FollowUpStep) -> dict[str, Any]:
    """A follow-up's creation fields: an accepted step's follow-up counts as that step, a revision is it."""
    if step == "rules":
        return same_step_fields(db, source)
    if step == "identity":
        return {field: source[field] for field in NOT_A_STEP}
    return NOT_A_STEP


def refuse_reviewer_self_close(db, node_id: str, operation: str, *, by_agent: bool = True) -> None:
    """Refuse an agent settling a reviewer step itself: only the reviewer's verdict or ``settle:`` script does."""
    from plans import delegation_harvest, fresh_reviewer, review_settle_script

    if operation not in {"mark_done", "accept", "accept_with_follow_up", "fail"}:
        return
    node, created = _open_step(db, node_id)
    if created.get("workflow_by") != "reviewer":
        return
    if operation == "fail":
        if by_agent:
            raise service.PlanError(fresh_reviewer.AUTHOR_FAIL)
        return
    harvested = delegation_harvest.harvest_review(db, node) is not None
    scripted = by_agent and created.get("workflow_settle")  # its settle: script's report settles it
    if scripted or not harvested or operation == "mark_done":
        raise service.PlanError(review_settle_script.SCRIPT_SETTLES if scripted and harvested else REVIEWER_ROUTE)
    if by_agent:
        fresh_reviewer.refuse_unfresh(db, node)


def person_gate(db, node_id: str) -> bool:
    """Whether ``node_id`` is an unfinished workflow step the person answers as a gate."""
    _node, created = _open_step(db, node_id)
    return created.get("workflow_by") == "person" and created.get("workflow_gate") is not None


def refuse_unasked_person_gate(db, node_id: str, operation: str) -> None:
    """Refuse an agent closing a person's gate step before the person answered it.

    The gate's answer is the person's choice in its review ask, so no agent judges it; the
    count of clean answers that hands a gate off reads only that answer.
    """
    from plans import gate_handoff_record

    if operation not in {"mark_done", "accept", "accept_with_follow_up"} or not person_gate(db, node_id):
        return
    if gate_handoff_record.latest_verdict(db, service._node_row(db, node_id)) is None:
        raise service.PlanError(PERSON_GATE_ROUTE)


def refuse_unready_close(db, node_id: str, operation: str, *, by_agent: bool = True) -> None:
    """Refuse a close the step isn't ready for: a reviewer step without a return, a person's
    gate an agent closes before the person answered, or a rejected gate."""
    from plans import gate_handoff

    refuse_reviewer_self_close(db, node_id, operation, by_agent=by_agent)
    if by_agent:
        refuse_unasked_person_gate(db, node_id, operation)
    gate_handoff.refuse_rejected(db, node_id, operation)


def refuse_required_skip(db, node_id: str, *, by_agent: bool = True) -> None:
    """Refuse skipping an unfinished required run step; only an agent, who can't fail a review step, gets its routes."""
    from plans import fresh_reviewer

    node, created = _open_step(db, node_id)
    if created.get("workflow_required") is True:
        review = by_agent and created.get("workflow_by") == "reviewer"  # the person reaches this by archive
        refusal = REQUIRED_REVIEW_STEP_SKIP if review else REQUIRED_STEP_SKIP
        raise service.PlanError(refusal.format(step=node["workflow_step"], route=fresh_reviewer.AUTHOR_FAIL))


def reviewer_step(db, node_id: str) -> bool:
    """An unfinished step only its reviewer's verdict settles, so no agent is offered fail on it."""
    return _open_step(db, node_id)[1].get("workflow_by") == "reviewer"
