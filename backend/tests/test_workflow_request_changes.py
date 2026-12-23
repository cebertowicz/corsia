"""The Workflows section's "Your corrections per run" counts each Request changes the person gave, once.

A Request changes that a rejection then recorded, or whose own comment already counts as a correction, adds nothing more.
"""
from __future__ import annotations

import pytest

from tests.test_measurement_workflows import (  # noqa: F401  (fixtures)
    V4, db, end_run, gate_answer, measured_owners, phase, read, rows_by_id, seed, send_back, step, table,
)

PERSON, AGENT, SYSTEM = "user:steve", "root", None
CHANGES, APPROVED = "changes_requested", "approved"


def answered_run(db, *answers: str, rejected: str | None = None, actor: str | None = AGENT,
                 comments: tuple[str, ...] = ()) -> None:
    """One finished run: the person's ``answers`` on its gate, then ``actor``'s rejection of the step ``rejected``."""
    phase(db, "run", "plan-root", version=V4, created="2026-10-12T09:00:00Z")
    for order, name in enumerate(("gather", "draft")):
        step(db, name, "plan-root", "run", name, title=name.title(), order=order,
             gate="acceptance" if name == "draft" else None, state="closed" if name == rejected else "accepted",
             created="2026-10-12T09:10:00Z", ended="2026-10-12T10:00:00Z")
    for minute, verdict in enumerate(answers):
        gate_answer(db, "draft", verdict=verdict, at=f"2026-10-12T09:4{minute}:00Z", comments=comments)
    last = "draft"
    if rejected:
        send_back(db, rejected, actor=actor, at="2026-10-12T09:50:00Z")
        last = f"{rejected}-2"
        step(db, last, "plan-root", "run", rejected, title=rejected.title(), order=2, follows=rejected,
             gate="acceptance" if rejected == "draft" else None,
             created="2026-10-12T10:00:00Z", ended="2026-10-12T11:00:00Z")
    end_run(db, last, "accepted")
    db.commit()


def comment_correction(db, comment_id: str, node_id: str) -> None:
    """A document comment classified as a correction, answered after a turn working ``node_id``."""
    from core.corrections_recording import (
        ACTIVE_VERSION_SETTING, ClassifierVersion, CorrectionCandidate, SOURCE_KIND_DOC_COMMENT, version_key,
    )
    from doc_feedback_helpers import seed_document
    from infra.settings import set_setting
    from jobs.corrections_recording import _record_fact

    db.commit()
    artifact = seed_document(db, "root", name="report.md")
    db.execute("INSERT INTO doc_comments (id,artifact_id,author,body,created_at,updated_at) "
               "VALUES (?,?,'steve','Two accounts are missing.',?,?)",
               (comment_id, artifact, "2026-10-12T09:39:00Z", "2026-10-12T09:39:00Z"))
    db.execute("INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,boot_epoch,plan_id,"
               "plan_node_id,plan_attempt_id,plan_commitment_id,plan_usage_role) "
               "VALUES (?,'root',0,'m','completed','2026-10-12T09:30:00Z','boot','plan-root',?,'attempt',?,'execution')",
               (f"turn-{comment_id}", node_id, node_id))
    db.commit()
    version = ClassifierVersion("asset", "c1", "head", 0.5, "policy")
    set_setting(ACTIVE_VERSION_SETTING, {"key": version_key(version)}, db=db)
    candidate = CorrectionCandidate(SOURCE_KIND_DOC_COMMENT, comment_id, "root", None, "x", "2026-10-12T09:39:00Z")
    assert _record_fact(candidate, {"label": "correction", "truncated": False, "original_tokens": 1,
                                    "failure_reason": "none"}, version) is True


@pytest.mark.parametrize(("answers", "rejected", "actor", "count"), [
    pytest.param((APPROVED,), None, None, 0, id="approved at once"),
    pytest.param((CHANGES, APPROVED), None, None, 1, id="asked for changes, then approved the revision"),
    pytest.param((APPROVED, CHANGES), None, None, 1, id="approved, then asked for changes"),
    pytest.param((CHANGES, CHANGES, APPROVED), None, None, 2, id="asked for changes twice"),
    pytest.param((CHANGES,), "draft", AGENT, 1, id="an agent's rejection of the step records the answer"),
    pytest.param((CHANGES,), "draft", PERSON, 1, id="the person's own rejection of the step records the answer"),
    pytest.param((CHANGES, CHANGES), "draft", AGENT, 2, id="a rejection records the latest answer only"),
    pytest.param((CHANGES,), "draft", SYSTEM, 1, id="a review the platform settled records no answer"),
    pytest.param((CHANGES,), "gather", AGENT, 1, id="an agent rejects another step"),
    pytest.param((APPROVED,), "gather", AGENT, 0, id="approved, and an agent rejects another step"),
])
def test_each_request_changes_counts_once(db, answers, rejected, actor, count) -> None:
    seed()
    answered_run(db, *answers, rejected=rejected, actor=actor)
    row = rows_by_id(read())["run"]
    assert (row["corrections"], row["caught"]) == (count, "sent_back" if count else None)


@pytest.mark.parametrize(("left_with_it", "count"), [(("comment-1",), 1), ((), 2)])
def test_a_comment_left_with_the_answer_is_not_counted_again(db, left_with_it, count) -> None:
    seed()
    answered_run(db, CHANGES, APPROVED, comments=left_with_it)
    comment_correction(db, "comment-1", "draft")
    assert rows_by_id(read())["run"]["corrections"] == count


def test_an_answer_on_a_task_under_a_step_counts_for_the_run(db) -> None:
    seed()
    phase(db, "run", "plan-root", version=V4, created="2026-10-12T09:00:00Z")
    step(db, "draft", "plan-root", "run", "draft", title="Draft", created="2026-10-12T09:10:00Z",
         ended="2026-10-12T10:00:00Z")
    step(db, "table", "plan-root", "draft", "draft", title="Table", created="2026-10-12T09:15:00Z",
         ended="2026-10-12T09:55:00Z")
    gate_answer(db, "table", verdict=CHANGES, at="2026-10-12T09:40:00Z")
    end_run(db, "draft", "accepted")
    assert rows_by_id(read())["run"]["corrections"] == 1


def test_the_table_counts_what_the_opened_workflow_counts(db) -> None:
    seed()
    before = {row["ref"]: row["measures"]["corrections"] for row in table()["workflows"]}
    answered_run(db, CHANGES, APPROVED)
    after = {row["ref"]: row["measures"]["corrections"] for row in table()["workflows"]}
    assert after == {entry["ref"]: entry["measures"]["corrections"] for entry in read()["workflows"]}
    (changed,) = [ref for ref in after if after[ref] != before.get(ref)]
    assert after[changed]["n"] == before[changed]["n"] + 1


def test_the_engines_correction_measure_does_not_count_the_answer(db) -> None:
    """The keep-or-revert measure reads correction facts, and an answer writes none."""
    from core.workflow_verdict_read import read_snapshot

    seed()
    answered_run(db, CHANGES, APPROVED)
    runs = {run.run_id: run for history in read_snapshot(db).workflows for run in history.runs}
    assert runs["run"].corrections == ()
