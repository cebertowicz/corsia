"""The plan_activity events statements read the window first, and read the same rows (#3319).

``audit_read`` gives up on ``plan_activity`` after a second and a half
(``infra.audit_reads.TIMEOUT_SECONDS``). Every events statement used to start
from the user's threads and walk down to that user's events, so the read touched
every event of every node the user owns and threw each one away unless it fell
in the window. Reading the window first bounds that read by the window instead;
the user filter then applies per event.

Two claims, and they are different. The shape holds because the order is the
whole change: the events read is bounded before anything is joined to it. The
rows hold because a join order is supposed to be free and moving a join
condition into another table's ``CROSS JOIN`` is not always. Both are checked on
a fixture built around the window's edges, on two users, and on archived
threads.

The fixture also sits on the one place the statements' two bounds disagree.
Each timestamp is tested twice: as text, against the whole days, and by
``julianday``, against the two dates. A timestamp inside the text bound and at
or after the ``julianday`` bound's end is out on both readings but for reasons
that differ by under a millisecond of rounding; a join order must not change
which of those rows each statement drops.

No timing is asserted here. A duration in a suite is noise, and the saving only
shows on a fixture of gigabytes. What shows on any fixture is the shape and the
rows.
"""
from __future__ import annotations

from infra import audit_plan_activity
import plans.service as service
from tests.test_plan_activity_index import db  # noqa: F401  (the fixture)
from tests.plan_writer_authorizer import raw_plan_seed

SINCE = "2026-12-12"
UNTIL = "2026-12-20"
#: ``plan_activity`` turns those two dates into these: the whole days at both
#: ends, then the same two dates as the ``julianday`` pair's bounds.
BOUNDS = ("2026-12-12", "2026-12-21", SINCE, UNTIL)

#: Events the statements must count, and the edges each side sits on. The text
#: bounds are whole days and a timestamp compares as text, so the two bare dates
#: below are the only values that land exactly on a bound: '2026-12-12' is the
#: first instant the lower bound admits, and '2026-12-21' the first it refuses.
#: Anything with a time is already past the bare day it is compared with.
#:
#: '2026-12-20T00:00:00' is the case the two bounds disagree on: below the text
#: bound's end (the day after UNTIL) and at the ``julianday`` bound's end, so it
#: is out. Either join order has to drop it.
INSIDE = ("2026-12-12", "2026-12-12T00:00:00", "2026-12-16T12:00:00", "2026-12-19T23:59:59")
OUTSIDE = ("2026-12-11T23:59:59", "2026-12-20T00:00:00", "2026-12-21", "2026-12-21T00:00:00")

#: id, user, spawned_by, archived_at. Two users, one archived thread each, and
#: one thread spawned by another so ``origin`` takes both of its values.
_THREADS = (
    ("a-root", "user-a", None, None),
    ("a-delegated", "user-a", "a-root", None),
    ("a-archived", "user-a", None, "2026-12-13T00:00:00"),
    ("b-root", "user-b", None, None),
    ("b-archived", "user-b", None, "2026-12-13T00:00:00"),
)

#: What each events statement selects, and the payload each event of that kind
#: carries. Every statement gets rows inside the window, so the equality check
#: below cannot pass by comparing two empty results.
_EVENTS_OF = {
    "node_created": None,
    "decision_raised": None,
    "hold_placed": '{"hold_id":"hold-{thread}"}',
    "watch_armed": '{"blocked":{"reason":"waiting"},"scheduled":{"reason":"set aside"}}',
    "review_rejected": '{"feedback":"more detail needed"}',
    "review_evidence_submitted": '{"evidence":"checked it"}',
}

# The join the events statements used before #3319: the user's threads, then
# their plans, their nodes, and each node's events. Pasted here rather than
# built from the module, so this test does not quietly follow the module if the
# order changes again.
_OLD_JOIN = (
    " FROM threads t INDEXED BY idx_threads_user "
    "CROSS JOIN plans p ON p.owner_kind='thread' AND p.owner_id=t.id "
    "CROSS JOIN plan_nodes n INDEXED BY idx_plan_nodes_tree ON n.plan_id=p.id "
    "CROSS JOIN plan_node_events e INDEXED BY idx_plan_node_events_node ON e.node_id=n.id "
)

# Pasted, not imported from the module: a fragment shared with it would move
# with it, and this test could not see the module change its own predicate.
_OLD_ARCHIVED = (
    "CASE WHEN t.archived_at IS NOT NULL OR t.lifecycle_state='archived' THEN 1 ELSE 0 END"
)
_OLD_EVENT_WINDOW = (
    "e.created_at>=? AND e.created_at<? "
    "AND julianday(e.created_at)>=julianday(?) AND julianday(e.created_at)<julianday(?)"
)


def _before(field: str) -> str:
    """The pre-change text of one events statement, up to its window."""
    if field == "nodes_created":
        return (
            "SELECT substr(e.created_at,1,10) AS day, " + _OLD_ARCHIVED + " AS archived, "
            "count(*) AS n " + _OLD_JOIN + "WHERE t.user_id=? AND e.event='node_created' AND "
        )
    if field == "decisions_raised":
        return (
            "SELECT CASE WHEN t.spawned_by IS NULL THEN 'root' ELSE 'delegated' END AS origin, "
            "CASE WHEN e.actor_id IS NULL THEN 'server' ELSE 'agent' END AS raised_by, "
            + _OLD_ARCHIVED + " AS archived, count(DISTINCT n.id) AS decisions, count(*) AS raises "
            + _OLD_JOIN + "WHERE t.user_id=? AND e.event='decision_raised' AND "
        )
    if field == "conductor_adds":
        return (
            "SELECT CASE WHEN json_valid(e.payload_json) AND "
            "json_extract(e.payload_json,'$.conductor_kind') IN ('project','workspace') "
            "THEN json_extract(e.payload_json,'$.conductor_kind') "
            "WHEN e.actor_id=? THEN 'workspace' "
            "WHEN e.actor_id=(SELECT conductor_thread_id FROM projects WHERE id=t.project_id) "
            "THEN 'project' ELSE 'unknown' END AS conductor_kind_as_of_read, "
            "CASE WHEN json_valid(e.payload_json) AND "
            "json_extract(e.payload_json,'$.conductor_kind') IN ('project','workspace') "
            "THEN 'recorded' ELSE 'current_designation' END AS kind_basis, "
            "CASE WHEN n.state IN ('accepted','accepted_with_followup') THEN 'done' "
            "WHEN n.state='closed' THEN 'closed' WHEN n.state='failed' THEN 'failed' "
            "WHEN n.archived_at IS NOT NULL THEN 'archived' "
            "WHEN julianday(e.created_at)<julianday(?) THEN 'open_over_7_days' "
            "ELSE 'open_7_days_or_less' END AS outcome, "
            + _OLD_ARCHIVED + " AS archived, count(*) AS n " + _OLD_JOIN
            + "WHERE t.user_id=? AND e.event='node_created' AND "
            "e.provenance='plan.conductor_add' AND "
        )
    head, after_join = {
        "hold_reason": (
            "SELECT h.reason",
            "CROSS JOIN plan_node_holds h ON h.id=json_extract(e.payload_json,'$.hold_id') "
            "WHERE t.user_id=? AND e.event='hold_placed' AND json_valid(e.payload_json) AND ",
        ),
        "wait_reason": (
            "SELECT json_extract(e.payload_json,'$.blocked.reason'), "
            "json_extract(e.payload_json,'$.scheduled.reason')",
            "WHERE t.user_id=? AND e.event='watch_armed' AND json_valid(e.payload_json) AND ",
        ),
        "review_feedback": (
            "SELECT json_extract(e.payload_json,'$.feedback')",
            "WHERE t.user_id=? AND e.event='review_rejected' AND json_valid(e.payload_json) AND ",
        ),
        "review_evidence": (
            "SELECT json_extract(e.payload_json,'$.evidence')",
            "WHERE t.user_id=? AND e.event='review_evidence_submitted' "
            "AND json_valid(e.payload_json) AND ",
        ),
    }[field]
    return head + _OLD_JOIN + after_join


def _before_statement(field: str) -> str:
    """The whole pre-change statement: its text, its join, then its window."""
    tail = {
        "nodes_created": " GROUP BY day,archived ORDER BY day,archived",
        "decisions_raised": " GROUP BY origin,raised_by,archived "
                            "ORDER BY origin,raised_by,archived",
        "conductor_adds": " GROUP BY conductor_kind_as_of_read,kind_basis,outcome,archived "
                          "ORDER BY conductor_kind_as_of_read,kind_basis,outcome,archived",
    }.get(field, "")
    return _before(field) + _OLD_EVENT_WINDOW + tail


def _seed(db) -> None:
    """Threads for two users, one archived each, and events around every edge.

    Plans and nodes go through the service, which knows what a row has to carry;
    only the events, the hold and the archived flag are written directly.
    """
    nodes: dict[str, str] = {}
    for thread_id, user_id, spawned_by, archived_at in _THREADS:
        db.execute(
            "INSERT INTO threads (id,user_id,project_id,spawned_by,title,created_at,"
            "updated_at,archived_at) VALUES (?,?,?,?,?,'2026-01-01','2026-01-01',?)",
            (thread_id, user_id, "p", spawned_by, thread_id, archived_at),
        )
        plan = service.ensure_plan("thread", thread_id, db=db)
        nodes[thread_id] = str(
            service.add_node(plan.id, kind="task", title=thread_id,
                             acceptance_criteria=f"{thread_id} done", db=db).id
        )
    # Plans and nodes for the two users, plus the two scope plans a running
    # instance also carries. Their events belong to no thread: a scope plan's
    # owner_id is a project id or a workspace id, and the join to threads is on
    # that column, so no events statement may count them whichever way the join
    # reads. The join's own ``owner_kind='thread'`` is not what excludes them
    # here, and a fixture that made it load-bearing would need an id collision
    # the instance never produces.
    project_plan = service.ensure_plan("project_scope", "p", db=db)
    nodes["project"] = str(
        service.add_node(project_plan.id, kind="task", title="Project scope",
                         acceptance_criteria="Project scope done", db=db).id
    )

    with raw_plan_seed(db):
        for thread_id, node_id in nodes.items():
            if thread_id == "project":
                continue
            db.execute(
                "INSERT INTO plan_node_holds (id,node_id,kind,reason_key,reason,owner_kind,"
                "provenance,created_at) VALUES (?,?,'blocked','user_wait',"
                "'Waiting on the person','user','test.seed','2026-01-01')",
                (f"hold-{thread_id}", node_id),
            )

    counter = 0
    with raw_plan_seed(db):
        for thread_id, _user_id, _spawned_by, _archived in _THREADS:
            for event, payload in _EVENTS_OF.items():
                for at in (*INSIDE, *OUTSIDE):
                    # An ordinary event and a conductor add, so the adds
                    # statement has rows with a recorded kind and rows without.
                    for provenance in ("test.seed", "plan.conductor_add"):
                        counter += 1
                        body = payload.replace("{thread}", thread_id) if payload else None
                        if provenance == "plan.conductor_add" and thread_id == "a-root":
                            body = '{"conductor_kind":"project"}'
                        db.execute(
                            "INSERT INTO plan_node_events (id,node_id,actor_id,provenance,"
                            "event,payload_json,created_at) VALUES (?,?,?,?,?,?,?)",
                            (f"event-{counter}", nodes[thread_id],
                             None if counter % 2 else f"actor-{thread_id}", provenance,
                             event, body, at),
                        )
        # An event on the project-scope plan: inside the window, outside scope.
        db.execute("INSERT INTO plan_node_events (id,node_id,actor_id,provenance,event,"
                   "payload_json,created_at) VALUES ('event-project',?,NULL,"
                   "'test.seed','node_created',NULL,?)", (nodes["project"], "2026-12-16T12:00:00",))
    db.commit()


#: What tells the seven apart, most specific first: the adds statement selects
#: ``node_created`` too, so it is matched before that one.
_MARKERS = (
    ("conductor_adds", "e.provenance='plan.conductor_add'"),
    ("hold_reason", "e.event='hold_placed'"),
    ("wait_reason", "e.event='watch_armed'"),
    ("review_feedback", "e.event='review_rejected'"),
    ("review_evidence", "e.event='review_evidence_submitted'"),
    ("decisions_raised", "e.event='decision_raised'"),
    ("nodes_created", "e.event='node_created'"),
)

#: The seven, in the order they are reported.
_EVENTS_FIELDS = tuple(field for field, _ in _MARKERS)


def _field_of(sql: str) -> str | None:
    """Name the events statement ``sql`` is, or None when it is not one.

    The stale-task read also touches the events table, deliberately and one node
    at a time, and names no event; it is not one of the seven.
    """
    if "e.event=" not in sql:
        return None
    return next((field for field, marker in _MARKERS if marker in sql), None)


def _issued(db, user_id: str) -> dict[str, tuple[str, tuple]]:
    """Each events statement's prepared SQL and binds, taken from the live path.

    Read from what ``plan_activity`` actually issues rather than from the
    module's constants, so a change to how one is built reaches this test. The
    binds come with it: a trace callback reports the SQL with its values already
    substituted, which cannot be planned with unbound parameters or run against
    two statements side by side.
    """
    recorded: dict[str, tuple[str, tuple]] = {}
    real_execute = db.execute

    def execute(sql, parameters=()):
        field = _field_of(sql)
        if field is not None:
            assert field not in recorded, f"two statements matched {field}"
            recorded[field] = (sql, tuple(parameters))
        return real_execute(sql, parameters)

    db.execute = execute
    try:
        audit_plan_activity.plan_activity(db, user_id, SINCE, UNTIL)
    finally:
        del db.execute
    return recorded


def test_events_statements_read_the_window_first(db):
    """Each events statement opens on plan_node_events through the created index.

    The first line of a plan is its outer loop, so this says the window bounds
    the events read before any node, plan or thread is joined to them.
    """
    _seed(db)
    issued = _issued(db, "user-a")

    assert set(issued) == set(_EVENTS_FIELDS), sorted(issued)

    for field in _EVENTS_FIELDS:
        sql, binds = issued[field]
        plan = db.execute("EXPLAIN QUERY PLAN " + sql, (None,) * sql.count("?")).fetchall()
        details = [row["detail"] for row in plan]
        events_reads = [line for line in details if "plan_node_events" in line]
        assert len(events_reads) == 1, (field, details)
        assert events_reads[0] == details[0], (field, details)
        assert "idx_plan_node_events_created" in events_reads[0], (field, details)


def test_events_statements_return_the_same_rows_after_the_join_order_change(db):
    """The new order returns what the old one returned, row for row.

    The old statements below are copies of what ran before #3319, pasted rather
    than rebuilt, so this compares the two rather than the module against
    itself. Each is checked non-empty first: an equality that holds because both
    sides are empty proves nothing about a join.

    The three that group compare in order, because they say ``ORDER BY`` and a
    caller can rely on it. The four text-size statements carry no ``ORDER BY``
    and never promised an order; SQLite gives none without one, and the join
    order decides it. They compare as collections, which is what their caller
    reads: ``text_sizes`` measures each text's length and drops the text, so no
    position reaches it.
    """
    _seed(db)
    issued = _issued(db, "user-a")
    assert set(issued) == set(_EVENTS_FIELDS), sorted(issued)

    for field in _EVENTS_FIELDS:
        before, (after, binds) = _before_statement(field), issued[field]
        assert before.count("?") == len(binds), (field, before.count("?"), binds)

        old_rows = [tuple(row) for row in db.execute(before, binds).fetchall()]
        new_rows = [tuple(row) for row in db.execute(after, binds).fetchall()]

        assert old_rows, f"{field}: the old statement returned nothing, so the comparison is empty"
        if "ORDER BY" in after.upper():
            assert old_rows == new_rows, (field, old_rows, new_rows)
        else:
            assert sorted(old_rows, key=repr) == sorted(new_rows, key=repr), (
                field, sorted(old_rows, key=repr), sorted(new_rows, key=repr))