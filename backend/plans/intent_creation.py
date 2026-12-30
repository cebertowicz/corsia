"""Validation and inheritance of the agreed intent for plan nodes."""
from __future__ import annotations

from plans import node_states, service

#: Approved project policy. Bounded because a task's intent is sent again with every read of the task and
#: every wake that carries it; in characters, not bytes, so every language gets the same room.
MAX_INTENT_CHARS = 600

# Both creation and the operator projection use the same parent choice and chain.
def delegated_parent_sql(owner_id: str) -> str:
    """Select the most recently updated unarchived node spawning an owner."""
    return f"""SELECT parent.id FROM plan_nodes parent
        WHERE parent.spawned_thread_id = {owner_id} AND {node_states.unarchived_sql('parent')}
        ORDER BY parent.updated_at DESC LIMIT 1"""


def _chain_sql(chain: str, roots: str) -> str:
    return f"""{chain}(opened_id, source_id) AS (
    SELECT opened_id, source_id FROM {roots}
    UNION
    SELECT {chain}.opened_id, n.intent_node_id FROM {chain}
    JOIN plan_nodes n ON n.id = {chain}.source_id
    WHERE n.intent_node_id IS NOT NULL
)"""


CANONICAL_CHAIN_SQL = _chain_sql("chain", "intent_roots")

# After the chain: ``shown``, the node whose goal a reader is shown for each opened node.
# It is the canonical one, except that a workflow run holding no goal gives way to the
# nearest plain phase above it when that holds one. A step that names a settle script
# keeps the canonical one, and so does everything handed on from under such a step:
# ``above`` climbs each plan to its top, then on from the task its owner was handed.
# Every step of every walk is by id, by a node's first event or by a worker's thread.
SHOWN_SOURCE_SQL = f"""held(opened_id, source_id) AS (
    SELECT chain.opened_id, n.id FROM chain CROSS JOIN plan_nodes n ON n.id = chain.source_id
    WHERE n.intent_node_id IS NULL
),
goalless(opened_id, parent_id) AS (
    SELECT held.opened_id, run.parent_id FROM held CROSS JOIN plan_nodes run ON run.id = held.source_id
    WHERE run.kind = 'phase' AND run.workflow_ref IS NOT NULL AND run.intent IS NULL AND run.parent_id IS NOT NULL
),
above(opened_id, node_id) AS (
    SELECT opened_id, opened_id FROM goalless
    UNION
    SELECT above.opened_id, COALESCE(n.parent_id, CASE WHEN p.owner_kind = 'thread'
        THEN ({delegated_parent_sql('p.owner_id')}) END)
    FROM above CROSS JOIN plan_nodes n ON n.id = above.node_id CROSS JOIN plans p ON p.id = n.plan_id
),
settled_by_script(opened_id) AS (
    SELECT above.opened_id FROM above CROSS JOIN plan_nodes n ON n.id = above.node_id
    WHERE n.workflow_step IS NOT NULL AND COALESCE((
        SELECT json_extract(e.payload_json, '$.workflow_settle') FROM plan_node_events e
        WHERE e.node_id = n.id AND e.event = 'node_created' ORDER BY e.created_at, e.id LIMIT 1), '') <> ''
),
over_run(opened_id, node_id) AS (
    SELECT opened_id, parent_id FROM goalless WHERE opened_id NOT IN (SELECT opened_id FROM settled_by_script)
    UNION
    SELECT over_run.opened_id, n.parent_id FROM over_run CROSS JOIN plan_nodes n ON n.id = over_run.node_id
    WHERE n.parent_id IS NOT NULL AND NOT (n.kind = 'phase' AND n.workflow_ref IS NULL)
),
phase_roots(opened_id, source_id) AS (
    SELECT over_run.opened_id, n.id FROM over_run CROSS JOIN plan_nodes n ON n.id = over_run.node_id
    WHERE n.kind = 'phase' AND n.workflow_ref IS NULL
),
{_chain_sql("phase_chain", "phase_roots")},
phase_goal(opened_id, source_id) AS (
    SELECT phase_chain.opened_id, n.id FROM phase_chain CROSS JOIN plan_nodes n ON n.id = phase_chain.source_id
    WHERE n.intent_node_id IS NULL AND n.intent IS NOT NULL
),
shown(opened_id, source_id) AS (
    SELECT held.opened_id, COALESCE(phase_goal.source_id, held.source_id)
    FROM held LEFT JOIN phase_goal ON phase_goal.opened_id = held.opened_id
)"""


def validate_intent(value: object) -> str:
    if not isinstance(value, str) or not (text := value.strip()):
        raise service.PlanInputError("intent is required")
    if len(text) > MAX_INTENT_CHARS:
        raise service.PlanInputError(f"intent exceeds the {MAX_INTENT_CHARS}-character limit")
    return text


def canonical(connection, node_id: str):
    row = connection.execute(
        f"""WITH RECURSIVE intent_roots(opened_id, source_id) AS (VALUES (?, ?)),
        {CANONICAL_CHAIN_SQL}
        SELECT n.* FROM chain CROSS JOIN plan_nodes n ON n.id = chain.source_id
        WHERE n.intent_node_id IS NULL""", (node_id, node_id),  # CROSS JOIN: walk the chain, never scan plan_nodes
    ).fetchone()
    if row is not None:
        return row
    # Distinguish a dangling reference from a cycle without a second chain rule.
    missing = connection.execute(
        f"""WITH RECURSIVE intent_roots(opened_id, source_id) AS (VALUES (?, ?)),
        {CANONICAL_CHAIN_SQL}
        SELECT chain.source_id FROM chain LEFT JOIN plan_nodes n ON n.id = chain.source_id
        WHERE n.id IS NULL""", (node_id, node_id),
    ).fetchone()
    if missing is not None:
        raise service.PlanError(f"unknown plan node: {missing['source_id']}")
    raise service.PlanError("intent node reference cycle")


def inherited_node_id(connection, plan_id: str) -> str | None:
    """Return the attached parent task's canonical intent for a worker plan."""
    owner = connection.execute("SELECT owner_kind,owner_id FROM plans WHERE id=?", (plan_id,)).fetchone()
    if owner is None or owner["owner_kind"] != "thread":
        return None
    parent = connection.execute(
        delegated_parent_sql("?"), (owner["owner_id"],)
    ).fetchone()
    return None if parent is None else canonical(connection, parent["id"])["id"]


def _shown(connection, node, past_run: bool):
    """The node whose goal a reader of ``node`` is shown: the canonical one, or what ``SHOWN_SOURCE_SQL`` puts there."""
    source = node if node["intent_node_id"] is None else canonical(connection, node["id"])
    if not past_run or source["intent"] is not None or source["workflow_ref"] is None:
        return source  # only a run without a goal gives way
    return connection.execute(
        f"""WITH RECURSIVE intent_roots(opened_id, source_id) AS (VALUES (?, ?)),
        {CANONICAL_CHAIN_SQL},
        {SHOWN_SOURCE_SQL}
        SELECT n.* FROM shown CROSS JOIN plan_nodes n ON n.id = shown.source_id""", (node["id"], node["id"]),
    ).fetchone()


def shown_past_run(connection, node, *, actor) -> bool:
    """Whether ``actor``'s read of ``node`` shows the goal above a run that holds none.

    A person is shown it. ``asked.may_tell`` decides for an agent, in its own plan too; one that may not
    be told, or a lookup that fails, gets the canonical goal alone.
    """
    from plans import asked

    if actor.kind != "thread":
        return True
    return bool(asked.or_today(
        str(node["id"]), lambda: asked.may_tell(connection, str(node["id"]), holder=str(actor.thread_id))))


def detail(connection, node, *, past_run: bool, reader: str | None) -> dict:
    """``node``'s own goal, and the one it is read by; ``reader`` is the agent asking, None for a person."""
    from plans.withheld_projection import for_plan

    result = {"intent": node["intent"], "requirements_revision": node["requirements_revision"]}
    source = _shown(connection, node, past_run)
    if source["id"] != node["id"]:
        named = {"node_id": source["id"], "title": source["title"], "intent": source["intent"]}
        result["canonical_intent"] = named if reader is None else for_plan(
            named, recipient=reader, plan_id=source["plan_id"], db=connection)
    return result


def prepare(db, plan_id: str, params: dict, *, workflow_version: str | None, operation: str, actor, run: bool = False):
    """Validate one add/insert request before it can create a node."""
    from plans import boundary_fields as fields

    inherited = inherited_node_id(db, plan_id)
    parent_id = params.get("parent_id")
    if params.get("kind", "task") == "task" and isinstance(parent_id, str) and params.get("intent") is None:
        parent = db.execute(
            "SELECT id FROM plan_nodes WHERE id=? AND plan_id=? AND kind='task' AND workflow_step IS NOT NULL",
            (parent_id, plan_id),
        ).fetchone()
        if parent is not None:
            inherited = canonical(db, parent["id"])["id"]
    created = fields.node_fields(
        params, workflow_version=workflow_version, include_before=operation == "insert",
        intent_required=inherited is None, run=run,
    )
    if inherited is not None and created["intent"] is None:
        created["intent_node_id"] = inherited
    return created
