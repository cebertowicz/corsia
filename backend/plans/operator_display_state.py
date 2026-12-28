"""Canonical four-state display vocabulary and pure node reducers."""

from __future__ import annotations


_HUMAN_REVIEWS = frozenset({"human_decision", "human_review"})

#: The exact display vocabulary the backend can emit. The client mirrors these
#: in ``plansTypes.ts`` and parity tests keep both sides synchronized.
NODE_LABEL_KEYS = frozenset({"working", "needs_you", "needs_agent_input", "waiting", "finished"})
#: A worker's input need is a step's wait; a plan never reads it.
PLAN_LABEL_KEYS = NODE_LABEL_KEYS - {"needs_agent_input"}
TONE_KEYS = frozenset({
    "active", "human-review", "waiting", "complete", "failed", "closed",
})

#: What each terminal state reads as. One table keeps live and retired reads
#: from disagreeing about an outcome.
TERMINAL_DISPLAY = {
    "accepted": {"label_key": "finished", "tone_key": "complete"},
    "accepted_with_followup": {"label_key": "finished", "tone_key": "complete"},
    "failed": {"label_key": "finished", "tone_key": "failed"},
    "closed": {"label_key": "finished", "tone_key": "closed"},
}

_ARCHIVED_UNSETTLED = {"label_key": "finished", "tone_key": "closed"}


def retired_display(state: str) -> dict[str, str]:
    """Return the display for an archived node from its durable state alone."""
    return dict(TERMINAL_DISPLAY.get(state, _ARCHIVED_UNSETTLED))


def review_kind_from_facts(
    state: str, assignee: str | None, owner_kind: str, *, human_decision: bool,
) -> str | None:
    """Canonical reviewer kind before presentation/actor resolution."""
    if state != "review_requested":
        return None
    if human_decision:
        return "human_decision"
    return "human_review" if assignee == "user" or owner_kind != "thread" else "parent_agent"


def plan_defers_asks(plan_state: str) -> bool:
    """A paused plan defers every ask it owns on the person until resume (``ask_deferred``).

    Admission still reads a raised review or decision as such and the person can
    still answer it; only the attention it raises (needs-you marks, counts, the
    dock) is deferred. Independent host-access requests are not plan-owned.
    """
    return plan_state == "paused"


def plan_paused(execution: dict) -> bool:
    """``plan_defers_asks`` for a node row: a paused plan puts this cause on every row."""
    return any(cause.get("reason_key") == "plan_paused" for cause in execution["causes"])


def node_paused(execution: dict) -> bool:
    """Whether this row carries the user-controlled pause from steering facts."""
    from plans import user_steering

    pause = user_steering.placed_pause(execution["causes"])
    return pause is not None and user_steering.is_user_pause(pause)


def ask_deferred(
    *, plan_paused: bool = False, node_paused: bool = False, later: bool = False, later_asks: bool = False,
) -> bool:
    """The one rule for suppressing a plan-owned ask's attention until resume.

    A task in Later asks no one (Later design PS1): look and attention. ``later_asks`` leaves
    only the pauses, as in ``ask_deferred_sql``: the ask stays open while its task is in Later.
    """
    return plan_paused or node_paused or (later and not later_asks)


def review_deferred(
    condition: str, review_kind: str | None, *, plan_paused: bool, node_paused: bool, later: bool = False,
) -> bool:
    """Display and bucket consequence of ``ask_deferred`` for a row in human review."""
    return (
        ask_deferred(plan_paused=plan_paused, node_paused=node_paused, later=later)
        and condition == "review" and review_kind in _HUMAN_REVIEWS
    )


def node_paused_sql(node_id_sql: str) -> str:
    """SQL twin of ``node_paused``: the node carries an uncleared user pause hold."""
    return f"""EXISTS (
        SELECT 1 FROM plan_node_holds pause
         WHERE pause.node_id={node_id_sql} AND pause.cleared_at IS NULL
           AND pause.kind='paused' AND pause.owner_kind='user'
    )"""


def ask_deferred_sql(node_id_sql: str, *, plan_state_sql: str, later_asks: bool = False) -> str:
    """SQL twin of ``ask_deferred`` for a linked plan node and its plan.

    ``later_asks`` leaves only the pauses: Activity's own list keeps an ask whose agent set
    its task aside and places it in the person's Later (``plans.ask_place_read``).
    """
    later = "" if later_asks else (
        f" OR EXISTS (SELECT 1 FROM plan_nodes later_node WHERE later_node.id={node_id_sql} AND later_node.later=1)")
    return f"({plan_state_sql}='paused' OR {node_paused_sql(node_id_sql)}{later})"


def asks_user_from_facts(
    state: str, condition: str, assignee: str | None, review_kind: str | None,
    *, has_attention: bool, causes: list[dict],
) -> bool:
    """Whether the row asks the person, independently of a pause ``ask_deferred`` counts.

    Later is not read here: ``display_from_facts`` (look) and ``ask_deferred``
    (attention) apply it, so a task in Later asks no one (Later design PS1).

    The person's own task still asks them while all that holds it is a pause
    (``ask_deferred`` defers its attention) or an agent's check-back watch: that
    watch is the agent's follow-up, not something the person waits on (#2631),
    the same split ``wait_causes.working_child`` makes (#2373). A blocker armed
    as a wait, a dependency or a hold still defers the ask.
    """
    from plans import node_waits, user_steering

    soft_only = bool(causes) and all(
        cause.get("reason_key") == "plan_paused"
        or (cause.get("placed") and user_steering.is_user_pause(cause))
        or node_waits.is_check_back(cause)
        for cause in causes
    )
    return state not in TERMINAL_DISPLAY and bool(
        (assignee == "user" and (condition == "ready" or (condition in {"paused", "waiting"} and soft_only)))
        or review_kind in _HUMAN_REVIEWS or has_attention
    )


def row_asks_user(node: dict, review: dict | None, execution: dict) -> bool:
    """``asks_user_from_facts`` for a full node row: its look in the plan.

    The ask is owed now (``requires_user_action``) only while ``ask_deferred`` is false.
    """
    return asks_user_from_facts(
        str(node["state"]), str(execution["condition"]),
        None if node.get("assignee") is None else str(node["assignee"]),
        None if review is None else str(review["kind"]),
        has_attention=any(link.get("asks_person") for link in node.get("artifact_links", [])),
        causes=execution["causes"],
    )


def row_ask_listed(node: dict, review: dict | None, execution: dict, *, parent: bool) -> bool:
    """Whether Activity lists this row's ask, in Today or Later (``ask_open``).

    The person's own task is listed only as a leaf (``activity_rows._due_person_tasks``); a
    question or a document asked from a ``parent`` keeps its row.
    """
    asks = row_asks_user({**node, "assignee": None} if parent else node, review, execution)
    return asks and not ask_deferred(plan_paused=plan_paused(execution), node_paused=node_paused(execution))


def display_from_facts(
    state: str,
    condition: str,
    review_kind: str | None = None,
    *,
    asks_user: bool = False,
    later: bool = False,
    child_working: bool = False,
    executor_stopped: bool = False,
    worker_needs_input: bool = False,
    page_claim_held: bool = False,
) -> dict[str, str]:
    """Reduce compact lifecycle facts into the canonical four-state display.

    ``asks_user`` is ``asks_user_from_facts``: a pause defers an ask's attention, never its look.
    ``page_claim_held``: a side run of the agent has this page task's page (``doceditor.page_claims``), so
    the row reads as working the way a working delegated child makes it.
    Display only: admission and eligibility never read it.
    A task in Later asks no one (Later design PS1): look and attention.
    """
    if state in TERMINAL_DISPLAY:
        return dict(TERMINAL_DISPLAY[state])
    if asks_user:
        if later:
            return {"label_key": "waiting", "tone_key": "waiting"}
        return {"label_key": "needs_you", "tone_key": "human-review"}
    if worker_needs_input:
        return {"label_key": "needs_agent_input", "tone_key": "waiting"}
    if condition == "review":
        kind = review_kind or "parent_agent"
        return {
            "label_key": "waiting" if kind == "external" else "working",
            "tone_key": "waiting" if kind == "external" else "active",
        }
    if executor_stopped and condition == "running":
        return {"label_key": "waiting", "tone_key": "waiting"}
    if condition == "running" or child_working or page_claim_held:
        return {"label_key": "working", "tone_key": "active"}
    if condition in {"waiting", "paused", "blocked", "ready"}:
        # Ready work nobody is moving waits its turn: an agent moves one task
        # at a time, so Working means moving (owner, 2026-09-30).
        return {"label_key": "waiting", "tone_key": "waiting"}
    return {"label_key": "working", "tone_key": "active"}


def shown_condition_from_facts(
    condition: str, *, label: str, child_working: bool, quiet_block: bool,
    unactionable_user_block: bool, page_claim_held: bool = False,
) -> str:
    """One shown-condition adapter for full nodes and narrow facts.

    ``page_claim_held``: a side run of the agent has this page task's page, so it shows as running.
    Display only: admission, eligibility and selection never read it.
    """
    if label == "working" and (condition == "running" or child_working or page_claim_held):
        return "running"
    if label == "waiting":
        if condition == "running":
            # A provider-reset deadline is displayed as a wait while the
            # selected Turn remains durable. Every roll-up follows the shown
            # condition instead of treating it as ready work.
            return "waiting"
        if condition == "blocked" and (quiet_block or unactionable_user_block):
            return "waiting"
    return condition


def queued_reason(node: dict, *, begun: bool = False) -> str | None:
    """Why a presented leaf that nothing blocks is not moving, or ``None``.

    A comment task is created ``active``, so its state can't say whether its agent has begun it: an
    attempt does, or ``begun``, a comment answered by a run that records none (``comment_task_facts``).
    """
    if node["display"]["label_key"] != "waiting" or node["execution"]["condition"] != "ready":
        return None
    if node["child"] is not None:
        return "Worker idle"
    begun = node["state"] != "pending" and (begun or node["execution"]["attempt_count"] > 0)
    return "Set aside" if begun else "Not started"
