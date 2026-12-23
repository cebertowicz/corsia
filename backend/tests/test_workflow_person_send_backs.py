"""The Workflows section's "Your corrections per run" and "you sent it back" cover only what the person sent back.

A rejection is the person's when they recorded it, or when their latest answer on that step before it was
Request changes and an agent then recorded it. An agent's own review, and a review the platform settled, are not.
"""
from __future__ import annotations

import uuid

import pytest

from core.correction_attribution import attributed_facts
from doc_feedback_helpers import seed_document
from plans import service
from plans.boundary import PlanActor, mutate
from tests.test_measurement_workflows import (  # noqa: F401  (fixtures)
    V4, db, end_run, gate_answer, measured_owners, phase, read, rows_by_id, seed, send_back, step, table,
)
from tests.test_workflow_verdict_read import correction

PERSON, AGENT, SYSTEM = "user:steve", "root", None
CHANGES, APPROVED = "changes_requested", "approved"


def sent_back_run(db, *, actor: str | None, answers: tuple[str, ...] = ()) -> None:
    """One finished run whose first step was sent back after ``answers`` from the person, then revised."""
    phase(db, "run", "plan-root", version=V4, created="2026-10-12T09:00:00Z")
    step(db, "draft", "plan-root", "run", "draft", title="Draft report", state="closed",
         created="2026-10-12T09:10:00Z", ended="2026-10-12T10:00:00Z")
    step(db, "draft-2", "plan-root", "run", "draft", title="Draft report", order=1, follows="draft",
         created="2026-10-12T10:00:00Z", ended="2026-10-12T11:00:00Z")
    for minute, verdict in enumerate(answers):
        gate_answer(db, "draft", verdict=verdict, at=f"2026-10-12T09:4{minute}:00Z")
    send_back(db, "draft", actor=actor, at="2026-10-12T09:50:00Z")
    end_run(db, "draft-2", "accepted")
    db.commit()


@pytest.mark.parametrize(("actor", "answers", "count"), [
    pytest.param(AGENT, (), 0, id="an agent rejects alone"),
    pytest.param(PERSON, (), 1, id="the person rejects"),
    pytest.param(AGENT, (CHANGES,), 1, id="the person asks for changes and an agent records it"),
    pytest.param(PERSON, (CHANGES,), 1, id="the person asks for changes and rejects: one send-back"),
    pytest.param(AGENT, (APPROVED,), 0, id="an agent rejects what the person approved"),
    pytest.param(AGENT, (CHANGES, APPROVED), 0, id="the person's later approval settled their request"),
    pytest.param(SYSTEM, (), 0, id="the platform settles a failed review"),
])
def test_only_the_persons_send_back_counts_as_theirs(db, actor, answers, count) -> None:
    seed()
    sent_back_run(db, actor=actor, answers=answers)
    row = rows_by_id(read())["run"]
    assert row["corrections"] == count
    if count:
        assert row["caught"] == "sent_back"
    elif CHANGES not in answers:  # an earlier Request changes is still the person's, and the run's record says so
        assert row["caught"] is None


def test_an_agents_send_back_hides_no_later_correction_by_the_person(db) -> None:
    seed()
    before = rows_by_id(read())["close-v3-d"]
    assert (before["corrections"], before["caught"]) == (1, "corrected_later")
    send_back(db, "d-report", actor=AGENT, at="2026-10-16T09:20:00Z")
    db.commit()
    after = rows_by_id(read())["close-v3-d"]
    assert (after["corrections"], after["caught"]) == (1, "corrected_later")


def test_the_table_counts_what_the_opened_workflow_counts(db) -> None:
    seed()
    before = {row["ref"]: row["measures"]["corrections"] for row in table()["workflows"]}
    sent_back_run(db, actor=AGENT)
    after = {row["ref"]: row["measures"]["corrections"] for row in table()["workflows"]}
    assert after == {entry["ref"]: entry["measures"]["corrections"] for entry in read()["workflows"]}
    (changed,) = [ref for ref in after if after[ref] != before.get(ref)]
    assert after[changed]["n"] == before[changed]["n"] + 1


def test_the_engines_correction_measure_still_counts_every_send_back(db) -> None:
    """The keep-or-revert measure judges the work, so a send-back counts there whoever made it."""
    from core.workflow_verdict_read import read_snapshot

    seed()
    sent_back_run(db, actor=AGENT)
    runs = {run.run_id: run for history in read_snapshot(db).workflows for run in history.runs}
    (fact,) = runs["run"].corrections
    assert (fact.source_kind, fact.is_correction, fact.sent_back_by_person) == ("sent_back", True, False)


@pytest.mark.parametrize(("verdict", "theirs"), [(CHANGES, True), (APPROVED, False)])
def test_a_review_bar_answer_then_an_agents_reject_through_the_plan_boundary(db, verdict, theirs) -> None:
    """The product's own writers, so the rule reads what they record rather than this file's seed."""
    from registry import attention

    db.commit()
    artifact = seed_document(db, "root", name="report.md")
    node = service.add_node("plan-root", kind="task", title="Draft report", acceptance_criteria="Read", db=db)
    db.commit()

    def act(operation: str, **params) -> None:
        mutate("plan-root", operation,
               {"node_id": node.id, "expected_revision": service._node_row(db, node.id)["revision"], **params},
               actor=PlanActor("root", "steve", "alpha"), provenance="test.person_send_back",
               mutation_id=uuid.uuid4().hex, db=db)
        db.commit()

    act("start")
    act("block_node", reason_key="review", reason="Please read the report", owner_kind="user", owner_id=None,
        ask_artifact_id=artifact)
    attention.clear_attention(artifact, outcome="answer", verdict=verdict, note="See the last page", db=db)
    db.commit()
    act("request_review", evidence="The report as answered")
    act("reject", feedback="Two accounts are missing.")
    (fact,) = attributed_facts(db, node_ids=[node.id])
    assert (fact.source_kind, fact.sent_back_by_person) == ("sent_back", theirs)
