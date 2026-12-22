"""Operation routing for the actor-bound plan mutation boundary."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import plans.admission as admission
import plans.ask_due as ask_due
import plans.boundary_after as after
import plans.boundary_delegation as boundary_delegation
import plans.boundary_edges as boundary_edges
import plans.boundary_fields as fields
import plans.bulk_fields as bulk_fields
import plans.bulk_nodes as bulk_nodes
import plans.errors as errors
import plans.handoff_brief as handoff_brief
import plans.later_fields as later_fields
import plans.lifecycle as lifecycle
import plans.user_settle as user_settle
import plans.user_step_settle as user_step_settle
import plans.mutations as mutations
import plans.pause_authority as pause_authority
import plans.plan_cap as plan_cap
import plans.rejection as rejection
import plans.service as service
import plans.triage_lines as triage_lines
import plans.user_steering as user_steering
import plans.watch_operations as watch_operations
from prompts import plan_tools as text

#: The refusal for finishing active work with nothing to rest the verdict on.
FINISHED_WORK_NEEDS_EVIDENCE = (
    "finished active work needs evidence: use mark_done with evidence. "
    "close_node is for work you are not doing."
)
MARK_DONE_REVIEW = "mark_done is for active self-completion; use accept for work awaiting review"


def _dispatch_hold(operation: str, params: dict[str, Any], actor, common: dict):
    """Route clearing a task's pause or blocker cause through the one hold owner.

    ``actor`` is carried because clearing a cause reselects the task: an
    executor resuming its own held work must not be woken about its own write.
    """
    from plans import holds

    acting = actor.thread_id if actor.kind == "thread" else None
    kind = "paused" if operation == "resume_node" else "blocked"
    if acting is not None and kind == "paused":
        user_steering.refuse_agent_resume(
            common["db"], params["node_id"], fields.text(params, "hold_id"),
        )
    return holds.clear(
        params["node_id"], fields.text(params, "hold_id"),
        expected_kind=kind, causing_executor=acting,
        **fields.expected(params), **common,
    )


#: What an agent's activate or start answers for a task assigned to the user.
USER_ASSIGNED_CONFLICT = {"condition": "user_assigned"}


def _dispatch_admission(operation: str, params: dict[str, Any], actor, common: dict):
    """Route executor selection mutations to the canonical admission owner.

    ``activate`` and ``start`` are interchangeable here: admission picks the
    move the node's own state needs. A task assigned to the user is the user's
    to complete: an agent's activate or start leaves it untouched and reports
    ``USER_ASSIGNED_CONFLICT``. The plan owner's start that passes ready
    work ranked above it is refused (``triage_lines.out_of_order``). When
    another task holds the slot the reply carries a notice saying the task did
    not start and how to start it.
    """

    node = service._node_row(common["db"], params["node_id"])
    if actor.kind == "thread" and node["assignee"] == "user":
        conflict = dict(USER_ASSIGNED_CONFLICT)
        return admission.result(node["id"], db=common["db"], conflict=conflict)
    out_of_order = triage_lines.out_of_order(
        common["db"], node, actor_id=actor.thread_id if actor.kind == "thread" else None,
    )
    if out_of_order is not None:
        raise service.PlanError(out_of_order)
    was_selected = admission.attempts.open_attempt(common["db"], node["id"]) is not None
    reply = admission.make_current(params["node_id"], **fields.expected(params), **common)
    reply.update(handoff_brief.started_hint(common["db"], node, reply, was_selected=was_selected))
    conflict = reply["admission"].get("conflict") or {}
    holder = conflict.get("selected_node_id")
    if holder and holder != node["id"]:
        reply["notice"] = text.start_slot_held(
            conflict.get("selected_node_title") or holder, holder, node["id"],
        )
    return reply


#: Operations that change the plan's shape or a node's requirements.
_STRUCTURE_OPERATIONS = frozenset(
    {"add", "insert", "edit", "split", "reorder", "add_correction"}
)
#: Operations that move a node toward or into a settled state.
_SETTLEMENT_OPERATIONS = frozenset(
    {
        "request_review", "mark_done", "reject", "fail", "attach_spawned_thread",
        "replace_spawned_thread", "accept", "accept_with_follow_up", "close_node",
    }
)


def _reorder(params: dict[str, Any], common: dict) -> dict:
    """Move one node; its siblings keep their revisions; a foreign move tells the owner."""
    from plans import plan_top
    from plans.boundary import node_projection

    before = plan_top.last_move_id(common["db"], params["node_id"])
    moved = mutations.reorder_node(
        params["node_id"], fields.integer(params, "order_key"),
        **fields.expected(params), **common,
    )
    plan_top.tell_owner_moved(
        common["db"], params["node_id"], actor_id=common["actor_id"], before=before,
    )
    return {"node": node_projection(moved)}


def _dispatch_structure(plan_id, operation, params, common, db, workflow, actor):
    """Add, reshape, or re-specify nodes; ``workflow`` is a creation's resolved (version, steps)."""
    acting = actor.thread_id if actor.kind == "thread" else None
    if operation in {"add", "insert"}:
        from plans import intent_creation, user_step_instructions, workflow_fields
        workflow_version, workflow_steps = workflow
        created = intent_creation.prepare(
            db, plan_id, params, workflow_version=workflow_version, operation=operation, actor=actor,
            run=bool(workflow_steps),
        )
        node = service.add_node(plan_id, **created, **common) if operation == "add" else mutations.insert_node(plan_id, **created, **common)
        user_step_instructions.link_requested(node.id, params, actor, db=db)
        if "depends_on_node_id" in params:
            from plans import dependencies

            dependencies.add_dependency(
                node.id, fields.text(params, "depends_on_node_id"),
                causing_executor=acting, **common,
            )
        from plans import plan_top

        placing = plan_top.placing_reply(
            db, service._plan_row(db, plan_id), node.id, actor=actor, inserted=operation == "insert",
            moved=plan_cap.spill(db, plan_id, actor_id=common["actor_id"]),
        )
        plan_top.tell_owner_added(db, node.id, actor_id=common["actor_id"])
        return workflow_fields.added(db, node, placing, workflow_steps, causing_executor=acting)
    if operation == "edit":
        changed = fields.edit_fields(params)
        if "later" not in changed:
            mutations.edit_node(params["node_id"], **changed, **fields.expected(params), **common)
            return admission.result(params["node_id"], db=db)
        return later_fields.edit_across_cut(params, changed, common, acting)
    if operation == "split":
        return mutations.split_node(
            params["node_id"], title=fields.text(params, "title"),
            acceptance_criteria=fields.text(params, "acceptance_criteria"),
            description=params.get("description"), size=fields.require_task_size(params.get("size")),
            intent=params.get("intent"),
            **fields.expected(params), **common,
        )
    if operation == "reorder":
        return _reorder(params, common)
    from plans import corrections
    return corrections.add(
        params["node_id"], title=fields.text(params, "title"),
        acceptance_criteria=fields.text(params, "acceptance_criteria"),
        affected_nodes=params.get("affected_nodes"), intent=params.get("intent"),
        **fields.expected(params), **common,
    )


def _mark_done(params: dict[str, Any], actor, common: dict, db) -> dict:
    """Accept the agent's own active work through the existing evidence lifecycle."""
    node_id = params["node_id"]
    node = service._node_row(db, node_id)
    state = node["state"]
    if node["assignee"] == "user":
        return user_step_settle.mark_done(params, actor, common, db)
    if state == "pending":
        holder = admission.selection_conflict(db, node)
        if holder is not None:
            raise service.PlanError(text.mark_done_slot_held(
                holder["selected_node_title"], holder["selected_node_id"], node_id,
            ))
        admission.make_current(node_id, **fields.expected(params), **common)
        node = service._node_row(db, node_id)
        state = node["state"]
        params = {**params, "expected_revision": node["revision"]}
    if state == "review_requested":
        raise service.PlanError(MARK_DONE_REVIEW)
    if state != "active":
        raise service.PlanError(
            f"mark_done settles pending or active work; this task is {state}"
        )
    fields.require_passed_verification(params)
    from plans import archival

    archival.settle_watches(db, node_id)
    expected = _submit_finished_work(node_id, params, common, actor.thread_id, db)
    service.transition_node(
        node_id, "accepted", verification_result="passed",
        verified_by=actor.audit_id, **expected, **common,
    )
    return after.after_close(
        node_id, "accepted", params, common, executor=actor.thread_id,
    )


def _dispatch_settlement(operation: str, params: dict[str, Any], actor, common, db):
    """Submit for review, reject, fail, attach a worker, or accept.

    Acceptance first binds a still-unbound reviewer Turn to the accepted node's
    commitment, so verification cost lands on the work it judged; that never refuses.
    """
    node_id = params["node_id"]
    # Who is acting. A human actor executes nothing, so every executor this
    # settlement touches learns about it.
    acting = actor.thread_id if actor.kind == "thread" else None
    from plans import workflow_fields
    workflow_fields.refuse_unready_close(db, node_id, operation, by_agent=actor.kind == "thread")
    if acting:
        from plans import feedback_join
        feedback_join.refuse_unanswered_finish(db, node_id, operation)
    from plans import review_settle
    review_settle.check_verdict(db, node_id, acting, params.get("verdict"), operation=operation)
    if operation == "mark_done":
        return _mark_done(params, actor, common, db)
    if operation == "request_review":
        mutations.request_review(
            node_id, evidence=fields.text(params, "evidence"), artifact_ids=params.get("artifact_ids"),
            owner_thread_id=acting, verdict=params.get("verdict"), **fields.expected(params), **common,
        )
        return after.after_close(
            node_id, "review_requested", params, common, executor=acting,
        )
    if operation == "reject":
        return rejection.dispatch_reject(node_id, params, common, executor=acting)
    if operation == "fail":
        _record_verdict(params, "Failed", common)
        mutations.fail_node(node_id, **fields.expected(params), **common)
        return after.after_close(node_id, "failed", params, common, executor=acting)
    if operation == "close_node":
        from plans import closure, run_end
        workflow_fields.refuse_required_skip(db, node_id)
        reason = fields.text(params, "reason")
        below = run_end.close_run(node_id, reason, common, **fields.expected(params))
        # The nested closes moved the step's revision; it was checked before them.
        closure.close_node(node_id, reason=reason, **({} if below else fields.expected(params)), **common)
        return after.after_close(
            node_id, service.CLOSED, params, common, executor=acting, closed_below=below,
        )
    if operation in boundary_delegation.WORKER_OPERATIONS:
        # Attaching hands a review over and replacing stands a new reviewer in, so
        # both are where a script-settled step names the version to check.
        return boundary_delegation.dispatch(operation, node_id, params, common, db)

    fields.require_passed_verification(params)
    from plans import archival, review_usage
    archival.settle_watches(db, node_id)

    review_usage.bind(
        node_id,
        reviewer_thread_id=actor.thread_id,
        turn_id=actor.turn_id,
        db=db,
    )
    expected = _submit_finished_work(node_id, params, common, acting, db)
    if operation == "accept":
        service.transition_node(
            node_id, "accepted", verification_result="passed",
            verified_by=actor.audit_id, **expected, **common,
        )
        return after.after_close(node_id, "accepted", params, common, executor=acting)
    _node, follow_up = service.accept_with_follow_up(
        node_id, title=fields.text(params, "title"),
        acceptance_criteria=fields.text(params, "acceptance_criteria"),
        size=fields.require_task_size(params.get("size")), intent=params.get("intent"),
        verification_result="passed", verified_by=actor.audit_id,
        **expected, **common,
    )
    result = after.after_close(node_id, "accepted", params, common, executor=acting)
    result["follow_up"] = asdict(follow_up)
    return result


def _submit_finished_work(
    node_id: str, params: dict[str, Any], common: dict, acting: str | None, db,
) -> dict[str, Any]:
    """Put finished active work up for review on the settler's evidence.

    Accepting work you did yourself used to take request_review, then accept;
    close_node took one call, so finished work was closed and never counted as
    done. An accept on active work now submits its evidence first, through the
    same writer request_review uses, and returns the revision the accept then
    expects. Work already awaiting review records the evidence as the verdict.
    """
    if service._node_row(db, node_id)["state"] != "active":
        _record_verdict(params, "Accepted", common)
        return fields.expected(params)
    if "evidence" not in params:
        raise service.PlanInputError(FINISHED_WORK_NEEDS_EVIDENCE)
    mutations.request_review(
        node_id, evidence=fields.text(params, "evidence"),
        artifact_ids=params.get("artifact_ids"),
        owner_thread_id=acting, expected_revision=params["expected_revision"],
        **common,
    )
    return {"expected_revision": service._node_row(db, node_id)["revision"]}


def _record_verdict(params: dict[str, Any], verdict: str, common: dict) -> None:
    """Record the settler's evidence first, so an accept can rest on it (#1977)."""
    from plans import review_evidence

    if "evidence" not in params:
        return
    review_evidence.record_verdict(
        params["node_id"], fields.text(params, "evidence"), verdict=verdict,
        **common,
    )


def dispatch(
    plan_id, operation, params, actor, provenance, db, *, workflow_version=None, workflow_steps=(),
):
    """Route one validated mutation without creating a second plan service.

    The user's Mark done and Won't do settle through ``user_settle``. Their
    pause or resume of a task takes the same path an agent's does;
    ``user_steering`` only fills and checks it first, moves the worker's plan
    instead for a delegated task, and tells the owner after.

    A raise that puts an ask on the person also stores its asker's ``due`` and ends its
    result with where the ask now sits (``plans.ask_due``), in the same write.
    """
    asked = ask_due.take(db, operation, params, actor)
    if asked is not None and asked.only:  # a date-only edit writes no node, but a stale revision still refuses
        if params.get("expected_revision") is not None:
            node = db.execute("SELECT id, revision FROM plan_nodes WHERE id=?", (params["node_id"],)).fetchone()
            if node is not None:
                errors.require_node_revision(node, params["expected_revision"])
        result: Any = admission.result(params["node_id"], db=db)
    else:
        result = _dispatch(plan_id, operation, params, actor, provenance, db, workflow_version, workflow_steps)
    return ask_due.placed(db, plan_id, operation, params, result, asked)


def _dispatch(plan_id, operation, params, actor, provenance, db, workflow_version, workflow_steps):
    common = {"actor_id": actor.audit_id, "provenance": provenance, "db": db}
    workflow = (workflow_version, workflow_steps)
    if actor.kind != "user" or operation not in user_steering.STEERING_OPERATIONS:
        return _route(plan_id, operation, params, actor, common, db, workflow)
    if operation in user_settle.OUTCOMES:
        return user_settle.settle(operation, params, actor.audit_id, common)
    params = user_steering.prepare(operation, params, db)
    if "worker_plan_id" in params:
        return user_steering.move_worker_plan(operation, params, common)
    result = _route(plan_id, operation, params, actor, common, db, workflow)
    user_steering.tell_owner(operation, params, common)
    return result


def _route(plan_id, operation, params, actor, common, db, workflow):
    """Send one mutation to the owner of its operation."""
    if operation in boundary_edges.EDGE_OPERATIONS:
        return boundary_edges.dispatch(plan_id, operation, params, actor, common, db)
    if operation in {"pause", "resume", "pause_node"}:
        pause_authority.require(operation, params, actor, provenance=common["provenance"])
    if operation in {"pause", "resume"}:
        return lifecycle.transition(
            plan_id,
            "paused" if operation == "pause" else "active",
            expected_revision=params["expected_revision"],
            causing_executor=actor.thread_id if actor.kind == "thread" else None,
            **common,
        )
    if operation in fields.PARK_OPERATIONS:
        return after.after_park(plan_id, operation, params, actor, common)
    if operation in {"resume_node", "resolve_blocker"}:
        return _dispatch_hold(operation, params, actor, common)
    if operation in {"activate", "start"}:
        return _dispatch_admission(operation, params, actor, common)
    if operation == "resolve_watch":
        return watch_operations.resolve(plan_id, params, actor, db)
    if operation in bulk_fields.BULK_OPERATIONS and bulk_fields.is_bulk(params):
        # Routed before the verbs' own handlers, which all start by naming the one
        # node they act on: a bulk body has no single one of those.
        return bulk_nodes.dispatch(plan_id, operation, params, common, db, actor)
    if operation in _STRUCTURE_OPERATIONS:
        return _dispatch_structure(plan_id, operation, params, common, db, workflow, actor)
    if operation in _SETTLEMENT_OPERATIONS:
        return _dispatch_settlement(operation, params, actor, common, db)
    raise service.PlanInputError(f"unsupported plan operation: {operation}")
