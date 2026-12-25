"""Present one operator node and its attached artifacts."""

from __future__ import annotations

from plans import operator_node_state, operator_plan_display as plan_header, user_steering


def _artifact_fields(link: dict) -> dict:
    return {
        "id": link["artifact_id"],
        "role": link["role"],
        "integration": link["integration"],
        "type": link["type"],
        "external_id": link["external_id"],
        "title": link.get("title"),
        "path": link.get("path"),
        "state": link["state"],
        "attention_state": link.get("attention_state"),
    }


def _later_fields(node: dict, state: dict) -> dict:
    """The sheet's Later row gathers the tasks set below the cut; ``later`` is its one source.

    ``later_reason`` is why a task is in Later: the reason its latest crossing recorded
    (``later_fields.latest_reasons``).
    """
    return {"later": bool(node.get("later")), "later_reason": state.get("later_reason")}


def present_node(node: dict, review_targets: dict[str, dict], state: dict, plan_state: str) -> dict:
    """Adapt a node and its canonical state into the operator row."""
    links = node["artifact_links"]
    discussion = next(
        (link["artifact_id"] for link in links if link["role"] == "discussion"),
        None,
    )
    completion = None
    if node["completed_event_id"]:
        completion = {
            "event_id": node["completed_event_id"],
            "at": node["completed_at"],
            "witnessed": False,
        }
    execution = state["execution"]
    # Quiet waits keep their causes without opening a path. Shown blocks,
    # action owed to the person, and selected work whose executor stopped
    # (it reads waiting but is not a quiet wait) need this disclosure.
    attention_path = (
        [*node["path"], node["id"]]
        if operator_node_state.shown_condition(state) == "blocked"
        or state["requires_user_action"]
        or state["executor_stopped"]
        else []
    )
    return {
        "id": node["id"],
        "parent_id": node["parent_id"],
        "depth": node["depth"],
        "kind": node["kind"],
        "workflow_step": node["workflow_step"],  # ``node_states.parent_ids`` reads it
        # A run (``workflow_fields.build_run``, nested runs included) is a phase naming a
        # workflow; the pane shows its children, the run's steps, in the run's order.
        "workflow_run": node["kind"] == "phase" and node["workflow_ref"] is not None,
        "title": node["title"],
        "description": node["description"],
        # A person step names only this plan's open dependents; cross-plan
        # dependents remain private to their plan owner.
        "waiting_on": node["dependent_titles"] if node["assignee"] == "user" else [],
        "acceptance_criteria": node["acceptance_criteria"],
        **{key: state[key] for key in (
            "intent", "intent_is_person_comment", "intent_parent_title", "intent_owner_name", "intent_run_title",
        )},
        "state": node["state"],
        "unmet_dependencies": list(node["unmet_dependencies"]),
        "held_by": node["held_by"],
        "assignee": node["assignee"],
        "revision": node["revision"],
        "requirements_revision": node["requirements_revision"],
        "commitment_id": node["commitment_id"],
        "updated_at": node["updated_at"],
        "last_transition_at": state["last_transition_at"],
        "requires_user_action": state["requires_user_action"],
        "ask_open": state["ask_open"],  # asks the person and isn't paused, in Later or not
        "executor": state["executor"],
        "execution": execution,
        "display": state["display"],
        "status_reason": state["status_reason"],
        "evidence": state["evidence"],
        "commitment_cost": state["commitment_cost"],
        "node_cost": state["node_cost"],
        "initiative": state["initiative"],
        "branch_progress": None,
        "scheduled_until": None,
        **_later_fields(node, state),
        "attention_path": attention_path,
        "completion": completion,
        "child": plan_header.child_summary(node["child_plan"], node["spawned_thread_id"]),
        "review": review_targets.get(node["id"]),
        "user_actions": user_steering.offered(
            node, review_targets.get(node["id"]), execution["causes"],
            plan_state=plan_state,
            worker_plan_state=node["child_plan"].plan["state"] if node["child_plan"] else None,
            waits_on_person=state["ask_open"],
        ),
        "discussion_artifact_id": discussion,
        "artifacts": [
            _artifact_fields(link) for link in links if link["role"] != "discussion"
        ],
    }
