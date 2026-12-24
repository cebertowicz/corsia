"""The Structured Plans public interface (#2217).

The only ``plans`` names code outside ``backend/plans`` may import, enforced
by ``tests/test_plans_public_boundary.py``. Every other ``plans`` module is
internal and may change shape without notice. A name is here because an
outside module needs it today; add one only with its first outside caller.

Import this module the way the caller needs: at the top of a module, or
inside a function where ``plans`` would otherwise form an import cycle. To
replace a function in a test for an outside caller, patch it here, since that
is where the caller looks it up.
"""

from __future__ import annotations

from datetime import datetime

# Errors and node vocabulary.
from plans.decision_fields import DecisionInputError
from plans.operator_projection import OperatorNotFound
from plans.pane_views import PaneViewInputError
from plans.errors import PlanError, PlanInputError, PlanRefusal, RevisionConflict
from plans.service import (
    ASSIGNEES, MAX_NODE_TITLE, NODE_KINDS, _ACCEPTED_STATES as ACCEPTED_STATES,
    _TERMINAL_STATES as TERMINAL_STATES,
)

# Plan tool and decision schemas (tools/plan_schemas, tools/plan_field_schemas).
from plans.boundary_fields import (
    HUMAN_OPERATIONS, OPERATION_FIELDS, OPERATION_REQUIRED_FIELDS,
)
from plans.bulk_fields import MAX_BULK_NODES
from plans.scheduled_wait import PAUSE_OPERATIONS, pause_refusal

# Continuation sources (automation/continuation/sources/*).
from plans.scheduled_wait import wake_summary as scheduled_wake
from plans.event_wait import wake_summary as event_wake
from plans.not_moving import late_wake
from plans.decision_fields import (
    PICK_ANY, PICK_ONE, answer_note, chosen_ids, pick_of, recommended_ids,
    MAX_CONTEXT as DECISION_MAX_CONTEXT,
    MAX_OPTION_DETAIL as DECISION_MAX_OPTION_DETAIL,
    MAX_OPTION_LABEL as DECISION_MAX_OPTION_LABEL,
    MAX_OPTIONS as DECISION_MAX_OPTIONS,
    MAX_RATIONALE as DECISION_MAX_RATIONALE,
    MAX_TITLE as DECISION_MAX_TITLE,
    MAX_TRADEOFF as DECISION_MAX_TRADEOFF,
    MIN_OPTIONS as DECISION_MIN_OPTIONS,
    OPERATION_FIELDS as DECISION_OPERATION_FIELDS,
    OPERATION_REQUIRED_FIELDS as DECISION_OPERATION_REQUIRED_FIELDS,
    OPTION_IDS as DECISION_OPTION_IDS,
)

# Plan and node mutation and reads (tools/plans, api/plans).
from plans.boundary import (
    PlanActor, authorize_thread_owner, ensure_current_plan, is_user_audit_id, mutate,
    read_current_plan,
)
from plans.current import addressed_to, read_checkpoint_status, read_current_status
from plans.withheld_projection import (
    admission_result as withhold_admission, for_plan as withhold_for_plan,
    for_thread as withhold_for_thread, wake_next as withhold_next,
)
from plans.decision_authz import resolve as resolve_decision
from plans.decisions import (
    answer as answer_decision,
    draft as draft_decision,
    invalidate as invalidate_decision,
    parent_review as parent_review_decision,
    raise_to_user as raise_decision,
    reorder as reorder_decision,
    update as update_decision,
)
from plans.user_settle import prepare as prepare_user_settlement
from plans.service import (
    _event as record_node_event,
    _node_row as node_row,
    ensure_plan, get_node, record_runner_event,
)
from plans.ask_endings import detail as ask_ending_detail
from plans.holds import clear_write as clear_hold_write
from plans.receipts import (
    load as load_mutation_receipt,
    record as record_mutation_receipt,
    request_fingerprint,
)
from plans.onboarding_reads import (
    decision_answer_actor,
    decision_owner_id,
    has_genuine_decision_raised_at_or_after,
    has_open_titled_node,
)

# Operator projections: the pane, chat list and attention (api/).
from plans.attention_detail import (
    annotate as annotate_attention,
    generic as generic_attention,
    queue as attention_queue,
)
from plans.activity_projection import (
    counted_plan_ids as activity_counted_plan_ids,
    read_project as read_activity_project,
    read_workspace as read_activity_workspace,
)
from plans.held_attention import queue_rows as held_reply_queue_rows
# Activity's ranked list: review and task rows, and the agent a reply came from
# (api/attention, doceditor/activity_reply_rows).
from plans.activity_rows import dedupe_comment_tasks as dedupe_activity_comment_tasks
from plans.activity_rows import rows as activity_plan_rows
from plans.attention_detail import _UNKNOWN_SOURCE as UNKNOWN_THREAD_SOURCE
from plans.attention_detail import _sources as thread_sources
from plans.user_ask import (
    ASKABLE_TYPES,
    ASK_ENDINGS,
    AskRelease,
    ask_attention_state,
    ask_linked_sql,
    cleared as ask_cleared,
    comment_tasks_changed,
    defer_asks,
    open_ask_artifacts,
    open_asks_sql,
    placed_ask_hold_sql,
    raised_asks,
    user_ask_hold_sql,
)
from plans.user_ask_cards import ask_holds
from plans import ask_due, ask_place, ask_place_settle
from plans.ask_place_read import annotate as annotate_places
from plans.ask_place_read import lead_line as lead_place_line
from plans.ask_place_retention import remove_orphans as remove_orphan_ask_places
from plans.ask_place_sources import read_asks
from plans.decision_projection import DECISION_TYPE, identity_row as decision_identity_row
from plans.node_states import blocked_on_user_sql, failure_asks_user_sql
from plans.folded_reads import read_folded, read_path as read_folded_path
from plans.operator_node_read import read_node as read_operator_node
from plans.operator_chat_state import THREAD_STATE_LIMIT, read_thread_states
from plans.operator_projection import (
    _project as check_operator_project,
    read_child as read_operator_child,
    read_project as read_operator_project,
    read_thread as read_operator_thread,
    read_workspace as read_operator_workspace,
    record_thread_view,
)
from plans.pane_views import delete_thread as delete_pane_view
from plans.review_evidence import latest as latest_review_evidence

# The ``selected.how`` values meaning a plan operation started the task (core/lesson_delivery).
from plans.close_next import _CRITERIA_HOWS as TASK_STARTED_HOWS
# The thin status a checkpoint freezes (infra/checkpoint_snapshots).
from plans.close_next_bounds import bounded as bounded_label
from plans.close_next_bounds import REVISION_BRIEF_MAX_BYTES
from plans.status import cut_rows
from plans.status_context import CHANGE_KIND as STATUS_CHANGE_KIND
from plans.status_context import render as render_status
# The status a plan write left owed: drained before a digest (infra/passive_changes)
# and swept at startup (app_lifecycle).
from plans.status_drain import drain_for_digest as drain_status_for_digest, sweep as sweep_owed_status
# Once, on the first start of a build with the cap: spill each plan past it to Later (app_startup_workspace).
from plans.plan_cap import run_startup_spill as run_plan_cap_startup_spill
# The byte limit used for delivered document reply context.
from plans.person_input import WORDS_MAX_BYTES
# The node holding a task's intent, itself unless inherited.
from plans.intent_creation import canonical as canonical_intent_node
from plans.intent_creation import MAX_INTENT_BYTES


def intent_of(node_id: str, *, db) -> dict:
    """Read a node's canonical intent for an authorized Agent Substrate fork."""
    from plans import intent_creation, service

    with service._connection(db) as connection:
        source = intent_creation.canonical(connection, node_id)
        return {
            "node_id": source["id"], "title": source["title"],
            "requirements_revision": source["requirements_revision"],
            "intent": source["intent"], "acceptance_criteria": source["acceptance_criteria"],
        }


def node_owner_thread(node_id: str, *, db) -> str | None:
    """The thread whose plan holds this node, or None for an unknown node or a non-thread plan."""
    from plans import service

    with service._connection(db) as connection:
        row = connection.execute(
            "SELECT p.owner_kind, p.owner_id FROM plan_nodes n JOIN plans p ON p.id = n.plan_id WHERE n.id = ?",
            (node_id,),
        ).fetchone()
    return row["owner_id"] if row is not None and row["owner_kind"] == "thread" else None


def nodes_created_with(node_ids: list[str], provenances: tuple[str, ...], *, db) -> set[str]:
    """Those of ``node_ids`` whose ``node_created`` event carries one of ``provenances`` (never rewritten).

    One query; per node it walks ``idx_plan_node_events_node`` in time order and stops at the
    ``node_created`` row, a node's first event, so it reads about one row per node, not its history.
    """
    import json

    from plans import service

    if not node_ids or not provenances:
        return set()
    with service._connection(db) as connection:
        rows = connection.execute(
            NODES_CREATED_WITH_SQL, (json.dumps(list(node_ids)), json.dumps(list(provenances))),
        ).fetchall()
    return {str(row["node_id"]) for row in rows}


NODES_CREATED_WITH_SQL = (
    "SELECT ids.value AS node_id FROM json_each(?) AS ids"
    " WHERE (SELECT e.provenance FROM plan_node_events e"
    " WHERE e.node_id = ids.value AND e.event = 'node_created' ORDER BY e.created_at LIMIT 1)"
    " IN (SELECT value FROM json_each(?))"
)


def open_wait_intervals(
    thread_ids: list[str], *, since: datetime, until: datetime, db,
) -> dict[str, list[tuple[float, float]]]:
    """Each thread's waiting on something outside, as epoch-second intervals in ``[since, until]``.

    The union over the thread's own plan nodes of armed watches (a task set
    aside excluded), unmet dependencies and review on a linked pull request,
    with the user's holds and plan pauses cut out (``plans.node_waiting``).
    Open intervals end at ``until``; a thread with none maps to ``[]``. No
    delegation walk: pass descendant threads to include them.
    """
    from plans import node_cost, node_waiting, service

    with service._connection(db) as connection:
        return node_waiting.thread_intervals(connection, thread_ids, since, until, node_cost._rows_in)


# Notifications raised by a plan write, driven after its commit.
from plans.notifications import (
    collect_touched, collect_wake_recipients, deliver as deliver_notifications, deliver_deferred, drive_after,
    drive_after_response, drive_deferred, drive_threads, notify_after_commit, prepare_after_commit,
)
from plans.nudge_scheduling import (
    schedule_after_commit, schedule_thread_after_commit, schedule_for_accepted_input, thread_plan_ids,
)

# Admission, selection, liveness and wakes (automation/, infra/).
from plans.admission_projection import executor_of
from plans.wait_causes import stalled_why
from plans.admission import (
    project as project_admission,
    project_many as project_admission_many,
    reconcile_plan,
)
from plans.admission_attempts import latest_accepted_starts
from plans.admission_origin import registration_origin
from plans.models import PlanLivenessSignal
from plans.pause_authority import set_aside_while_paused, thread_paused_since
from plans.projections import later_leaves, liveness_signal, open_delegated_node_ids
from plans.plan_write import transaction as plan_transaction
from plans.selection_validity import attributed_selection, selection_valid
from plans.turn_admission import snapshot_after_admission
from plans.wake_currency import KINDS as WAKE_KINDS, is_current as wake_is_current
from plans.watch_resolution import resolve_delivered_event

# Document feedback and shared-document ownership tasks (doceditor/, registry/).
from plans.person_comment_recovery import run as recover_person_comments
from plans.artifact_links import link as link_node_artifact
# The task a PR's review starts from (Agent Substrate's review start, with intent_of).
from plans.artifact_links import linked_node_for_artifact
from plans.user_step_instructions import read_for_artifact as person_step_instructions
from plans.feedback_items import (
    artifact_name, feedback_display, feedback_item_counts, load_feedback_items, with_delivered_edit,
)
from plans.feedback_join import excerpt, owed_lines, page_task
from plans.review_requests import append_note_once as append_task_note
from plans.feedback_nodes import create_feedback_node, create_review_node, settle_feedback_node
from plans.feedback_wake import review_wake_id, wake_page_holder, wake_page_review
# The break note and a side run's progress note for the agent's main run (doceditor's page breaks).
from plans.plan_wake_runs import append_page_news, append_side_run_progress
# Whether the agent's current task is related to a page's task (doceditor's page claim).
from plans.related_work import to_page_task as related_to_page_task
from plans.person_comment_task import (
    PROVENANCE as PERSON_COMMENT_TASK, comment_tasks, covering_asks, document_retired as close_retired_comment_task,
    documents_with_open_task as documents_with_open_comment_task, reconcile as reconcile_person_comment_task,
)
from plans.review_requests import (
    append_review_note, close_review_node, note_review_withdrawn, review_is_open, settle_review_node,
    settle_side_run_node,
)
# Whether a step with this creation payload is settled by its reviewer's own verdict.
# Its author (plans/review_settle) keeps the rule beside ``review_step``; a reader that
# places a verdict this code writes takes it from here rather than matching provenance.
from plans.review_settle import settled_by_review
from plans.service import add_node, transition_node

# A step the system opens for the person, settles when it sees it done, and closes
# when it can no longer finish (host_access/browser).
from plans.system_user_steps import close_user_step, open_user_step, reuse_open_user_step, settle_user_step

# Lesson trial and captured-hypothesis reviews (core/lesson_*).
from plans.lesson_review_history import read_batch as lesson_review_history
from plans.lesson_reviews import (
    LessonOwnerError, ensure_capture_review, ensure_lesson_review,
    lesson_review_opened_at, lesson_review_refusal, open_capture_review_counts,
)

# Delegation and thread lifecycle (core/, tools/delegation, infra/thread_driver).
from plans.decision_lifecycle import withdraw_for_owner_thread_in_transaction
from plans.delegate_attach import (
    choose as choose_delegated_step,
    choose_for_send as choose_reused_worker_step,
    is_doing_open_step,
    send_note as reused_worker_note,
    hand_over as hand_over_delegated_step,
    plan_task as delegated_plan_task,
)
from plans.delegation import harvest_ready_children, has_open_structured_attachment
from plans.delegation_child_lifecycle import (
    notify_silent_children, notify_stopped_open, notify_turn_error,
    on_child_thread_archived, on_child_thread_ended, silent_children,
)
from plans.delegation_turn_end import on_worker_turn_end
from plans.delegation_reply import plan_is_empty as plan_is_empty
from plans.delegation_needs import answer as answer_worker_needs
from plans.hierarchy import _set_parent as set_parent_plan, derive_parent_plan_id, rehome
from plans.upkeep_notice import is_plans_tool as is_plans_tool, notice_for as upkeep_notice_for

# Tool calls and model usage attributed to plan work (tools/, core/, subagents/, api/measurement_chain).
from plans.commitment_cost import project_many as project_commitment_costs
from plans.hierarchy import delegation_edge_sql, newest_attachment_sql
from plans.tool_dispatches import (
    record as record_tool_dispatch,
    settle as settle_tool_dispatch,
    settle_turn as settle_turn_dispatches,
)
from plans.usage_calls import (
    UNATTRIBUTED, binding_at_call_start, record_call_usage, record_observed_call_usage,
    record_turn_fallback, report_unrecordable_call,
    _measured as usage_is_measured,
    _report_defect as report_usage_defect,
)

# Frozen schema migrations (infra/migration_*).
from plans.archival import release_held, _require_no_open_children as require_no_open_children
from plans.blocked_wait import convert_hold as convert_blocked_hold
from plans.event_wait import give_deadline as give_event_wait_deadline
from plans.scheduled_wait import (
    MOVED_REASON as MOVED_PAUSE_REASON, is_agent_pause, lift_agent_plan_pause,
    schedule_pause as schedule_agent_pause, schedule_task as schedule_moved_task,
)
from plans.commitments import attached_parent_node
from plans.dependencies import move_dependents
from plans.lifecycle import archive_ended_owner
from plans.service import touch_node
from plans.admission import release as release_attempt
from plans.delegation_harvest import returned_steps as returned_worker_steps
from plans.delegation_owed_verdict import notify_owed_verdicts, owed_verdict_ages, owed_verdicts
from plans.later_review import due as later_reviews_due, reviews as review_later_piles
# A plan call that takes a task out of Later says to read the priorities first.
from plans.later_pull import tell_left_later, titles_in_later
from plans import automated_mutation_keys
from plans.hierarchy import shown_worker_plan
from plans.service import _transition as transition_node_in
from plans.worker_retirement import (
    CLOSED_WITH_DELEGATION, STOOD_DOWN,
    _suppress_open_steps as fail_open_worker_steps,
    close_open_steps as close_open_worker_steps,
)
from plans.aggregates_rebuild import rebuild as rebuild_plan_aggregates
from plans.aggregates_recount import stored_mismatches as plan_aggregate_mismatches
from plans.node_states import is_container_sql as container_sql
from plans.writer_context import sanctioned_write as sanctioned_plan_write
# What one or more nodes, commitments or plans cost in dollars, priced from their usage rows.
from plans.usage_cost import usage_dollars
# The title a person reads for a node: a workflow step names its run.
from plans.workflow_fields import reader_titles
# Measurement's Workflows section: each ended run's record, and the plan-node cost rollup it reads.
from plans.run_end import records as run_end_records
from plans.node_cost_scoped import working_seconds as node_working_seconds
# Whose a send-back was (the person's, or an agent's own review), and each Request changes the person gave.
from plans.gate_handoff_record import ChangesRequested, changes_requested, person_sent_back_sql
# A review step's settle script reports its verdict (Agent Substrate's step-script runner).
from plans.review_settle_script import (
    bind_settle_run, record_pending_settle, review_version_refusal,
    settle_step_from_script, step_settle_script,
)
