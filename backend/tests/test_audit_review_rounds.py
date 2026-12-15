"""The ``review_rounds`` audit metric: how many attempts each gate kind's tasks took.

The reviewer and delegation cases are driven through the real plan writers -- the plan
boundary, ``review_settle.settle`` and the harvest that settles a review step -- because
that is where the records this metric reads are written. An acceptance carries its
reviewer in the transition payload (``service._transition`` folds ``verified_by`` in), a
scripted reviewer verdict leaves the actor None and names the reviewer there, and
accepting a delegated step also accepts what its worker returned. Hand-inserting those
events is how the first version of this metric came to read the wrong field.

The structural cases -- chain length, the distribution, the window, the limits and the
scale -- seed rows directly, as ``test_measurement_model_chain`` seeds them, and write
the same shapes the writers do.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from time import monotonic

import pytest

from tests.plan_writer_authorizer import raw_plan_seed

_NOW = datetime.now(timezone.utc)
#: A window that holds every write the tests below make, well inside the seven days.
START = (_NOW - timedelta(days=1)).isoformat()
END = (_NOW + timedelta(days=1)).isoformat()
#: A thread's audit id and the person's, as ``PlanActor.audit_id`` writes them: an agent
#: is a thread this record holds, so the id names one the fixture creates.
AGENT = "parent"
PERSON = "user:user-1"
#: Every seeded write sits inside the window above: the acceptance a chain ends on
#: is what the metric counts, so its timestamp has to fall between START and END.
CREATED = (_NOW - timedelta(hours=12)).isoformat()

_ids = iter(range(100_000))
GATE_PERSON = {"workflow_gate": "acceptance", "workflow_gate_mode": "person"}


@pytest.fixture
def rounds_audit(isolated_db, monkeypatch):
    """The caller's own database, the metric read through the real dispatch, and the db."""
    from infra import audit_reads
    from tests.review_settle_helpers import thread

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    connection = sqlite3.connect(isolated_db)
    connection.row_factory = sqlite3.Row  # the plan writers read rows by name
    with connection:
        connection.execute("INSERT INTO projects(id,name,created_at,updated_at) "
                           "VALUES ('project-1','ProjectOne','t','t')")
        connection.commit()
        for name in ("parent", "caller"):
            thread(connection, name)
        connection.execute("INSERT INTO threads(id,user_id,project_id,title,created_at,updated_at) "
                           "VALUES ('foreign-thread','foreign-user','project-1','Foreign','t','t')")
        for plan, owner in (("plan", "caller"), ("foreign-plan", "foreign-thread")):
            connection.execute(
                "INSERT INTO plans (id,owner_kind,owner_id,state,revision,created_at,updated_at) "
                "VALUES (?, 'thread', ?, 'active', 1, 't', 't')", (plan, owner))

    def read(since=START, until=END):
        from api.audit_review_rounds import read_review_rounds
        return audit_reads.read_audit_metric(
            "caller", "user-1", "review_rounds", since=since, until=until,
            review_rounds_reader=read_review_rounds)

    return connection, read


def _path(db) -> str:
    """The file behind this fixture's connection, which the sanctioned seeding block opens."""
    return str(db.execute("PRAGMA database_list").fetchone()[2])


def _run_review(db, *, verdict=None, steps=None):
    """A workflow run whose build step is accepted and whose review step is handed over.

    Returns the plan, the steps and the reviewer's own task, with the review step waiting
    on its verdict.
    """
    from tests.review_settle_helpers import build_done, hand, harvest, run, submit

    plan, _phase, listed = run(db) if steps is None else run(db, steps)
    build_done(db, plan.id, listed["build"])
    hand(db, listed["review"], "reviewer")
    _result, leaf = submit(db, "reviewer", verdict=verdict, evidence="Checked totals and heading.")
    # The harvest is what settles the review step from the reviewer's verdict.
    assert listed["review"] in harvest(db)
    return plan, listed, leaf


def _rows(read):
    # ``verifier`` is read tolerantly so that a head without it fails on the kind it
    # returned, which is the defect under test, not on a missing key.
    return {(row["kind"], row["workflow_step"], row.get("verifier")): row for row in read()["rows"]}


def _accepted(read):
    return sum(row["accepted"] for row in read()["rows"])


# --- who gave the verdict ----------------------------------------------------------------


def test_a_scripted_reviewer_pass_is_one_agent_review(rounds_audit):
    """The scripted verdict names its reviewer in the payload and leaves the actor empty."""
    db, read = rounds_audit
    _run_review(db, verdict="pass")
    rows = _rows(read)
    assert ("agent_review", None, None) in rows
    # The build step and the review step, both reviewed by an agent: one row.
    assert rows[("agent_review", None, None)]["accepted"] == 2
    assert rows[("agent_review", None, None)]["first_round"] == 2
    assert not [key for key in rows if key[0] == "other"]


def test_a_scripted_send_back_is_a_review_and_stays_open(rounds_audit):
    """A failed review closes the step with no actor recorded; the revision is still open."""
    db, read = rounds_audit
    _run_review(db, verdict="fail")
    from plans import service

    step = db.execute("SELECT id FROM plan_nodes WHERE workflow_step='review'").fetchone()["id"]
    assert service._node_row(db, str(step))["state"] == "closed"
    row = _rows(read)[("agent_review", None, None)]
    assert row["still_open_after_send_back"] == 1
    assert row["accepted"] == 1  # the build step; the review step is closed, not accepted


def _own_task(db, verifier: str | None) -> str:
    """A task of the caller's own, put up for review by an agent and accepted by ``verifier``.

    Both records are the plan code's own: ``submit_review_evidence`` is the writer that
    moves the node into ``review_requested`` naming its actor, and the acceptance that
    carries its verifier.
    """
    from plans import service
    from tests.plan_review_helpers import submit_review_evidence

    plan = service.ensure_plan("thread", "parent", db=db)
    node = service.add_node(plan.id, kind="task", title="Own task", acceptance_criteria="Done", db=db)
    node_id = str(node.id)
    service.transition_node(node_id, "active", actor_id="parent", db=db)
    submit_review_evidence(node_id, db=db, actor_id="parent")
    service.transition_node(node_id, "accepted", verification_result="passed",
                            verified_by=verifier, actor_id=None, db=db)
    return node_id


def test_a_persons_acceptance_is_a_person_review(rounds_audit):
    """A person's verdict carries ``user:<id>`` as its verifier, the plans owner's rule."""
    db, read = rounds_audit
    _own_task(db, PERSON)
    assert ("person_review", None, None) in _rows(read)


def test_a_code_named_verifier_lands_in_other_naming_it(rounds_audit):
    """A system verifier is nobody's review, so it is listed by the id that gave it.

    The id is the one ``plans/review_requests.py`` writes when the system closes a
    document review: no person and no agent thread gave it.
    """
    db, read = rounds_audit
    _own_task(db, "system:document.review_request")
    row = _rows(read)[("other", None, "system:document.review_request")]
    assert row["accepted"] == 1


def test_an_agents_own_mark_done_is_no_review(rounds_audit):
    """Marking one's own work done is no review: the same identity did both halves.

    ``mark_done`` puts the work up for review and accepts it as one actor
    (``boundary_dispatch._submit_finished_work``), so the reviewer matches the actor on
    that task's newest transition into ``review_requested``. Counting it as this agent's
    review would count work nobody reviewed as reviewed.
    """
    db, read = rounds_audit
    from plans import service
    from tests.review_settle_helpers import act, run

    plan, _phase, _steps = run(db)
    task = str(service.add_node(plan.id, kind="task", title="Own work",
                                acceptance_criteria="Mapped", db=db).id)
    service.transition_node(task, "active", db=db)
    result = act(db, plan.id, "mark_done", task, verification_result="passed",
                 evidence="Mapped and checked it against the ask.")
    assert isinstance(result, dict), f"the boundary refused: {result}"
    assert result["node"]["state"] == "accepted", result
    # The audit read opens its own connection, so the write has to be committed to be seen.
    db.commit()
    rows = _rows(read)
    assert ("no_review", None, None) in rows
    assert rows[("no_review", None, None)]["accepted"] == 1
    assert not [key for key in rows if key[0] == "agent_review"]


def test_a_persons_mark_done_on_a_user_step_is_no_review(rounds_audit):
    """The person's own Mark done is no review too: their audit id is on both halves."""
    db, read = rounds_audit
    from plans import service
    from tests.review_settle_helpers import ACCEPT, act, run

    plan, _phase, steps = run(db)
    service.transition_node(steps["review"], "active", db=db)
    result = act(db, plan.id, "mark_done", steps["review"], user=True, **ACCEPT)
    assert isinstance(result, dict), f"the boundary refused: {result}"
    assert result["node"]["state"] == "accepted", result
    db.commit()
    rows = _rows(read)
    assert ("no_review", None, None) in rows, rows
    assert rows[("no_review", None, None)]["accepted"] == 1
    assert not [key for key in rows if key[0] in {"person_review", "agent_review"}]


def test_an_agents_request_review_then_own_accept_is_no_review(rounds_audit):
    """Requesting review and then accepting it yourself is still no review.

    The two calls are separate here, so this is the shape that covers a request made and
    then answered by the one who made it, rather than the one write ``mark_done`` makes.
    """
    db, read = rounds_audit
    from plans import service
    from tests.review_settle_helpers import act, run

    plan, _phase, _steps = run(db)
    task = str(service.add_node(plan.id, kind="task", title="Own work",
                                acceptance_criteria="Mapped", db=db).id)
    service.transition_node(task, "active", db=db)
    asked = act(db, plan.id, "request_review", task, evidence="Mapped and checked.")
    assert isinstance(asked, dict), f"the boundary refused the request: {asked}"
    accepted = act(db, plan.id, "accept", task, verification_result="passed",
                   evidence="Reviewed it myself.")
    assert isinstance(accepted, dict), f"the boundary refused the accept: {accepted}"
    db.commit()
    rows = _rows(read)
    assert ("no_review", None, None) in rows, rows
    assert not [key for key in rows if key[0] in {"person_review", "agent_review"}]


# --- one verdict, one task ----------------------------------------------------------------


def test_a_delegated_acceptance_counts_the_reviewed_step_once(rounds_audit):
    """Accepting a delegated step also accepts what its worker returned: one verdict."""
    db, read = rounds_audit
    _run_review(db, verdict="pass")
    # build and review are the two reviewed steps; the builder's and the reviewer's own
    # tasks were settled by those same verdicts and are not tasks of their own here.
    assert _accepted(read) == 2


def test_a_delegated_send_back_counts_once(rounds_audit):
    """A failed review accepts what the reviewer returned in the same write as the
    send-back; that is the reviewer's verdict, not a task of its own."""
    db, read = rounds_audit
    _run_review(db, verdict="fail")
    row = _rows(read)[("agent_review", None, None)]
    assert row["still_open_after_send_back"] == 1
    # The build step is the one accepted task; the reviewer's returned step was settled
    # by the review step's send-back and is not counted beside it.
    assert _accepted(read) == 1


def test_a_review_restarted_on_its_revision_counts_each_round_once(rounds_audit):
    """A failed review's author restarts it on the revision with the same reviewer
    (``WAKE_REVIEW_FAILED``), which attaches the reviewer's plan to the revision. Each
    earlier round's returned step was settled by that round's own send-back, so it stays
    out of the count while the re-review waits and after it fails again."""
    from tests.review_settle_helpers import harvest, revision_of, submit

    db, read = rounds_audit
    _plan, listed, _leaf = _run_review(db, verdict="fail")
    (revision,) = revision_of(db, listed["review"])
    from tests.review_settle_helpers import hand
    hand(db, str(revision["id"]), "reviewer", version="v2")
    attached = db.execute(
        "SELECT count(*) FROM plan_node_events WHERE node_id=? AND event='spawned_thread_attached'",
        (str(revision["id"]),)).fetchone()[0]
    assert attached == 1  # the restart is what moves the reviewer's plan to the revision
    assert _accepted(read) == 1  # the build step; round one's returned step is round one's

    submitted, _node = submit(db, "reviewer", verdict="fail")
    assert isinstance(submitted, dict), submitted
    assert str(revision["id"]) in harvest(db)
    assert _accepted(read) == 1  # still only the build step: two send-backs, no acceptance


def test_a_worker_handed_another_step_keeps_each_acceptance_with_its_own_step(rounds_audit):
    """An accepted step's worker can be handed another step, which attaches its plan
    there (``hierarchy.attaching_nodes``). The steps the first acceptance settled stay
    that acceptance's, before the second step has a verdict and after another reviewer
    gives one."""
    from plans import service
    from tests.review_settle_helpers import ACCEPT, act, build_done, hand, harvest, run, submit

    db, read = rounds_audit
    plan, _phase, listed = run(db)
    build_done(db, plan.id, listed["build"])  # A: handed to the builder, accepted by the author
    second = str(service.add_node(plan.id, kind="task", title="Second build",
                                  acceptance_criteria="Built", db=db).id)
    hand(db, second, "builder")  # B: the same worker, so its plan is attached to B now
    db.commit()
    assert _accepted(read) == 1  # A; its returned step is A's verdict, not a task of its own

    submit(db, "builder")
    assert second in harvest(db)
    accepted = act(db, plan.id, "accept", second, user=True, **ACCEPT)  # another reviewer
    assert isinstance(accepted, dict), f"the boundary refused the accept: {accepted}"
    db.commit()
    assert _accepted(read) == 2  # A and B, each once
    rows = _rows(read)
    assert rows[("person_review", None, None)]["accepted"] == 1, rows


# --- structure ----------------------------------------------------------------------------


def _node(db, node, *, plan="plan", state="accepted", follow_up_of=None, sent_back=0,
          workflow_ref=None, workflow_step=None):
    """One task node, as the plan code writes it. Inside ``seeded``."""
    db.execute(
        "INSERT INTO plan_nodes (id,plan_id,parent_id,order_key,kind,title,acceptance_criteria,"
        "state,sent_back,follow_up_of,commitment_id,requirements_revision,revision,workflow_ref,"
        "workflow_step,created_at,updated_at) VALUES (?,?,NULL,1,'task','task','done',?,?,?,?,"
        "1,1,?,?,?,?)",
        (node, plan, state, sent_back, follow_up_of, node, workflow_ref, workflow_step,
         CREATED, CREATED))


def _event(db, node, event, *, prior=None, new=None, actor=None, at=CREATED, payload=None):
    db.execute(
        "INSERT INTO plan_node_events (id,node_id,actor_id,provenance,event,prior_state,new_state,"
        "payload_json,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (f"e{next(_ids)}", node, actor, "test", event, prior, new,
         json.dumps(payload) if payload else None, at))


def _chain(db, name, *, rounds, at, actor=AGENT, reviewer=AGENT, plan="plan", gate=None,
           workflow_ref=None, workflow_step=None):
    """One task and the attempts before it: ``rounds`` attempts, the last one accepted.

    Every attempt but the last is a submission sent back, and the attempt after it is a
    revision linked by ``revision_created`` alone -- the only link the metric follows. The
    acceptance records its verifier the way ``service._transition`` does.
    """
    previous = None
    for attempt in range(rounds):
        node = f"{name}-{attempt}"
        last = attempt == rounds - 1
        _node(db, node, plan=plan, state="accepted" if last else "closed",
              follow_up_of=previous, sent_back=0 if last else 1,
              workflow_ref=workflow_ref, workflow_step=workflow_step)
        _event(db, node, "node_created", actor=reviewer, payload=gate)
        if attempt:
            _event(db, node, "revision_created", actor=reviewer, at=at,
                   payload={"source_node_id": previous})
        if last:
            _event(db, node, "state_transition", prior="review_requested", new="accepted",
                   actor=actor, at=at, payload={"verified_by": reviewer})
        else:
            _event(db, node, "review_rejected", actor=reviewer, prior="review_requested",
                   new="review_requested", at=at, payload={"feedback": "wrong"})
        previous = node
    return previous


@contextmanager
def seeded(db) -> Iterator[None]:
    """One sanctioned seeding block: the plan aggregates are rebuilt when it closes."""
    with raw_plan_seed(db):
        yield


def _hour(index: int) -> str:
    """An hour mark in the week the scale case fills, so it holds whatever day it runs."""
    began = (_NOW - timedelta(days=7)).replace(minute=0, second=0, microsecond=0)
    return (began + timedelta(hours=index)).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _by_kind(result):
    return {(row["kind"], row["workflow_ref"], row["workflow_step"]): row for row in result["rows"]}


def test_a_task_accepted_first_time_is_one_round(rounds_audit):
    """One attempt, accepted: one round, and that round is the first."""
    db, read = rounds_audit
    with sqlite3.connect(_path(db)) as raw, seeded(raw):
        _chain(raw, "first", rounds=1, at=CREATED)
    row = _by_kind(read())[("agent_review", None, None)]
    assert (row["accepted"], row["first_round"], row["rounds_total"]) == (1, 1, 1)
    assert row["rounds_1"] == 1 and row["rounds_4_plus"] == 0


def test_accept_with_follow_up_is_new_work_not_another_round(rounds_audit):
    """An accept-with-follow-up settles the task and starts new work: never another round.

    Through the real writer: the task is accepted with a follow-up, and the follow-up is
    settled on its own. Both are one round each, and neither is the other's second.
    """
    db, read = rounds_audit
    from plans import service
    from tests.review_settle_helpers import act, run

    plan, _phase, _steps = run(db)
    task = str(service.add_node(plan.id, kind="task", title="Base work",
                                acceptance_criteria="Base done", db=db).id)
    service.transition_node(task, "active", db=db)
    asked = act(db, plan.id, "request_review", task, evidence="Base built and checked.")
    assert isinstance(asked, dict), f"the boundary refused the request: {asked}"
    settled = act(db, plan.id, "accept_with_follow_up", task, verification_result="passed",
                  evidence="Base shipped.", title="Polish", acceptance_criteria="Polish done",
                  size="unknown")
    assert isinstance(settled, dict), f"the boundary refused the accept: {settled}"
    follow_up = db.execute("SELECT id FROM plan_nodes WHERE follow_up_of=?", (task,)).fetchone()
    assert follow_up is not None
    follow_id = str(follow_up["id"])
    service.transition_node(follow_id, "active", db=db)
    asked_again = act(db, plan.id, "request_review", follow_id, evidence="Polish built.")
    assert isinstance(asked_again, dict), f"the boundary refused the request: {asked_again}"
    done = act(db, plan.id, "accept", follow_id, verification_result="passed",
               evidence="Polish checked.")
    assert isinstance(done, dict), f"the boundary refused the accept: {done}"
    db.commit()
    rows = read()["rows"]
    assert sum(row["accepted"] for row in rows) == 2, rows
    assert sum(row["first_round"] for row in rows) == 2, rows
    assert all(row["rounds_2"] == 0 and row["rounds_3"] == 0 and row["rounds_4_plus"] == 0
               for row in rows), rows


def test_person_and_agent_reviews_are_separate_kinds(rounds_audit):
    """A person's verdict and an agent's are counted apart, and never guessed into each other.

    The old version of this test also seeded a verdict with no actor and no verifier, which
    the plan code cannot write; what that case is now covered by is
    ``test_a_code_named_verifier_lands_in_other_naming_it``, the id the system writes when
    it closes a review in someone's place.
    """
    db, read = rounds_audit
    with sqlite3.connect(_path(db)) as raw, seeded(raw):
        _chain(raw, "by-person", rounds=1, at=CREATED, actor=PERSON, reviewer=PERSON)
        _chain(raw, "by-agent", rounds=1, at=(_NOW - timedelta(hours=11)).isoformat())
    rows = _by_kind(read())
    assert rows[("person_review", None, None)]["accepted"] == 1
    assert rows[("agent_review", None, None)]["accepted"] == 1


def test_a_workflow_gate_step_is_a_kind_of_its_own(rounds_audit):
    """A workflow acceptance gate is its own kind, whoever answers it.

    Through the record the metric reads: the gate flags on the node's own ``node_created``
    payload, which is where ``plans.gate_handoff_record`` reads them from.
    """
    db, read = rounds_audit
    with sqlite3.connect(_path(db)) as raw, seeded(raw):
        _chain(raw, "gate", rounds=1, at=CREATED, actor=PERSON, gate=GATE_PERSON,
               workflow_ref="build-release", workflow_step="sign")
    row = _by_kind(read())[("workflow_gate", "build-release", "sign")]
    assert row["gate_mode"] == "person" and row["accepted"] == 1
    # Who answered it does not move the kind.
    assert ("person_review", "build-release", "sign") not in _by_kind(read())


def test_only_a_workflow_gate_is_split_by_step(rounds_audit):
    """Reviewed tasks in different workflow steps that are not gates are one kind's row."""
    db, read = rounds_audit
    with sqlite3.connect(_path(db)) as raw, seeded(raw):
        _chain(raw, "build", rounds=1, at=CREATED, workflow_ref="run", workflow_step="build")
        _chain(raw, "draft", rounds=2, at=CREATED, workflow_ref="run", workflow_step="draft")
    rows = [row for row in read()["rows"] if row["kind"] == "agent_review"]
    assert len(rows) == 1, rows
    assert (rows[0]["workflow_ref"], rows[0]["workflow_step"], rows[0]["accepted"]) == (None, None, 2)


def test_sent_back_and_still_open_counts_beside_accepted(rounds_audit):
    """A send-back still waiting counts beside accepted, and an accepted one counts once."""
    db, read = rounds_audit
    hour = _NOW - timedelta(hours=11)
    with sqlite3.connect(_path(db)) as raw, seeded(raw):
        # Sent back by the person; its revision is still being redone.
        _node(raw, "open-0", state="closed", sent_back=1)
        _event(raw, "open-0", "node_created", actor=PERSON)
        _event(raw, "open-0", "review_rejected", actor=PERSON, prior="review_requested",
               new="review_requested", at=CREATED, payload={"feedback": "x"})
        _node(raw, "open-revision", state="active", follow_up_of="open-0")
        _event(raw, "open-revision", "node_created", actor=PERSON)
        _event(raw, "open-revision", "revision_created", actor=PERSON, at=CREATED)
        # Sent back and since accepted: accepted, and never still open.
        _chain(raw, "done", rounds=2, at=hour.isoformat())
        # Sent back by an agent, its revision also still open.
        _node(raw, "agent-open-0", state="closed", sent_back=1)
        _event(raw, "agent-open-0", "node_created", actor=AGENT)
        _event(raw, "agent-open-0", "review_rejected", actor=AGENT, prior="review_requested",
               new="review_requested", at=hour.isoformat(), payload={"feedback": "x"})
        _node(raw, "agent-open-revision", state="review_requested", follow_up_of="agent-open-0")
        _event(raw, "agent-open-revision", "node_created", actor=AGENT)
        _event(raw, "agent-open-revision", "revision_created", actor=AGENT, at=hour.isoformat())
        # Sent back before the window and still open: not this window's send-back.
        began = (_NOW - timedelta(days=9)).replace(hour=12)
        _node(raw, "old-0", state="closed", sent_back=1)
        _event(raw, "old-0", "node_created", actor=AGENT, at=began.isoformat())
        _event(raw, "old-0", "review_rejected", actor=AGENT, prior="review_requested",
               new="review_requested", at=began.isoformat(), payload={"feedback": "x"})
        _node(raw, "old-revision", state="active", follow_up_of="old-0")
        _event(raw, "old-revision", "node_created", actor=AGENT, at=began.isoformat())
        _event(raw, "old-revision", "revision_created", actor=AGENT, at=began.isoformat())
    rows = read()["rows"]
    assert sum(row["still_open_after_send_back"] for row in rows) == 2, rows
    kinds = _by_kind(read())
    assert kinds[("person_review", None, None)]["still_open_after_send_back"] == 1
    assert kinds[("agent_review", None, None)]["still_open_after_send_back"] == 1
    # The chain that was sent back and then accepted is not counted twice.
    assert kinds[("agent_review", None, None)]["accepted"] == 1


def test_two_and_four_round_chains_land_in_their_buckets(rounds_audit):
    db, read = rounds_audit
    with sqlite3.connect(_path(db)) as raw, seeded(raw):
        _chain(raw, "two", rounds=2, at=CREATED)
        _chain(raw, "four", rounds=4, at=(_NOW - timedelta(hours=11)).isoformat())
    rows = _by_kind(read())
    assert rows[("agent_review", None, None)]["rounds_2"] == 1
    assert rows[("agent_review", None, None)]["rounds_4_plus"] == 1
    assert rows[("agent_review", None, None)]["accepted"] == 2


def test_another_users_plan_never_appears(rounds_audit):
    db, read = rounds_audit
    with sqlite3.connect(_path(db)) as raw, seeded(raw):
        _chain(raw, "theirs", rounds=1, at=CREATED, plan="foreign-plan")
    assert _accepted(read) == 0


def test_an_acceptance_outside_the_window_is_not_counted(rounds_audit):
    db, read = rounds_audit
    with sqlite3.connect(_path(db)) as raw, seeded(raw):
        _chain(raw, "old", rounds=1, at=(_NOW - timedelta(days=9)).isoformat())
    assert _accepted(read) == 0


def test_distribution_sums_to_accepted_for_every_kind(rounds_audit):
    db, read = rounds_audit
    with sqlite3.connect(_path(db)) as raw, seeded(raw):
        for rounds in (1, 2, 3, 5):
            _chain(raw, f"d{rounds}", rounds=rounds, at=CREATED)
        _chain(raw, "gate", rounds=2, at=(_NOW - timedelta(hours=10)).isoformat(), gate=GATE_PERSON,
               workflow_ref="run", workflow_step="ship")
    result = read()
    assert sum(row["accepted"] for row in result["rows"]) == 5
    for row in result["rows"]:
        assert row["accepted"] == sum(row[f"rounds_{bucket}"]
                                      for bucket in ("1", "2", "3", "4_plus"))
        assert row["first_round"] == row["rounds_1"]
        assert row["rounds_total"] >= row["accepted"]


def test_over_seven_days_is_refused(rounds_audit):
    _, read = rounds_audit
    from infra.audit_reads import AuditReadError

    with pytest.raises(AuditReadError) as error:
        read(since=(_NOW - timedelta(days=8)).isoformat(), until=END)
    assert error.value.category == "invalid_window"


def test_missing_reader_refuses(rounds_audit):
    from infra import audit_reads
    from infra.audit_reads import AuditReadError

    with pytest.raises(AuditReadError) as error:
        audit_reads.read_audit_metric("caller", "user-1", "review_rounds", since=START, until=END)
    assert error.value.category == "unavailable"


@pytest.mark.asyncio
async def test_tool_registry_serves_the_metric(rounds_audit):
    from infra import state
    from tools.audit_reads import AuditReadTool
    from tools.registry import ToolRegistry

    tool = AuditReadTool()
    assert "review_rounds" in tool.parameters["properties"]["metric"]["enum"]
    assert "review_rounds" in tool.description
    assert "Minutes are not available" in tool.description
    registry = ToolRegistry()
    registry.register(tool)
    token = state._current_thread_id.set("caller")
    try:
        result = json.loads(await registry.execute(
            "audit_read", {"metric": "review_rounds", "since": START, "until": END}))
    finally:
        state._current_thread_id.reset(token)
    assert result["scope"] == "caller_user"


@pytest.mark.asyncio
async def test_http_route_serves_the_metric(rounds_audit):
    from auth_fixtures import OWNER_TOKEN, OWNER_USER
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api.audit_reads import router

    db, _read = rounds_audit
    with db:
        db.execute("UPDATE threads SET user_id=? WHERE id='caller'", (OWNER_USER,))
    with sqlite3.connect(_path(db)) as raw, seeded(raw):
        _chain(raw, "route", rounds=2, at=CREATED)
    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).get(
        "/api/audit/threads/caller/metrics/review_rounds",
        params={"since": START, "until": END},
        headers={"Authorization": f"Bearer {OWNER_TOKEN}"})
    assert response.status_code == 200, response.text
    assert response.json()["rows"][0]["kind"] in (
        "person_review", "agent_review", "no_review", "workflow_gate", "other")


def test_scale_through_real_reader(rounds_audit):
    """A week of plan history reads inside the deadline, beside ``agent_hours`` on the same DB."""
    db, read = rounds_audit
    path = _path(db)
    nodes = events = 0
    with sqlite3.connect(path) as connection, seeded(connection):
        connection.execute("INSERT INTO threads(id,user_id,project_id,title,created_at,updated_at) "
                           "VALUES ('scale-0','user-1','project-1','Scale','t','t')")
        connection.execute("INSERT INTO plans (id,owner_kind,owner_id,state,revision,created_at,updated_at) "
                           "VALUES ('scale-plan','thread','scale-0','active',1,'t','t')")
        for index in range(1200):
            rounds = index % 4 + 1
            _chain(connection, f"s{index}", rounds=rounds, at=CREATED,
                   actor=AGENT if index % 2 else PERSON, plan="scale-plan")
            nodes += rounds
            events += 2 * rounds + (rounds - 1)
    usage = 50_000
    with sqlite3.connect(path) as connection:
        from api.usage_rollup import definition

        connection.execute("INSERT OR REPLACE INTO llm_usage_hourly_state(id,definition,built_through) "
                           #: ``built_through`` is exclusive, so the last hour seeded is the mark after it.
                           "VALUES (1,?,?)", (definition(), _hour(168)))
        connection.executemany(
            "INSERT INTO threads(id,user_id,project_id,title,created_at,updated_at) "
            "VALUES (?,'user-1','project-1','Scale','t','t')", [(f"scale-{i}",) for i in range(1, 100)])
        connection.executemany(
            "INSERT INTO llm_usage_hourly(hour,thread_id,model,source,vendor_account_id,admission,input_tier,"
            "idle_hours,records,prompt_tokens,completion_tokens,cache_creation_tokens,cache_read_tokens,"
            "total_tokens,fresh_tokens,fresh_unknown_records,cost_records,first_at) "
            "VALUES (?,?,?,'test','a','x','x',0,1,10,2,3,4,19,15,0,0,'t')",
            ((_hour(hour), f"scale-{index % 100}", f"codex/model-{index // 4200}")
             for hour in range(168) for index in range(hour, usage, 168)))

    def read_hours() -> dict:
        from api.audit_agent_hours import read_agent_hours
        from infra import audit_reads
        return audit_reads.read_audit_metric(
            "caller", "user-1", "agent_hours", since=_hour(0),
            until=_hour(168), agent_hours_reader=read_agent_hours)

    began = monotonic()
    result = read(since=_hour(0), until=_hour(168))
    cold = monotonic() - began
    began = monotonic()
    result = read(since=_hour(0), until=_hour(168))
    warm = monotonic() - began
    began = monotonic()
    hours = read_hours()
    hours_cold = monotonic() - began
    began = monotonic()
    hours = read_hours()
    hours_warm = monotonic() - began
    print(f"SCALE {nodes} nodes {events} events {usage} rollup rows | "
          f"review_rounds cold={cold:.4f}s warm={warm:.4f}s | "
          f"agent_hours cold={hours_cold:.4f}s warm={hours_warm:.4f}s")
    assert sum(row["accepted"] for row in result["rows"]) == 1200
    assert all(row["accepted"] == sum(row[f"rounds_{bucket}"]
                                      for bucket in ("1", "2", "3", "4_plus"))
               for row in result["rows"])
    assert sum(row["calls"] for row in hours["rows"] if row.get("row_type") != "all") == usage
    assert cold < 1.5 and warm < 1.5