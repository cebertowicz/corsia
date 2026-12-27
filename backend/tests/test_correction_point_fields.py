"""What an agent says about one point, and each refusal as the agent reads it (``core.correction_point_fields``).

Calls go through the tool registry, the one path every harness's call takes, so a refusal here is
the text an agent receives.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest

from core.correction_learning import OUTCOME_EVENT, TRIAGE_EVENT
from doc_feedback_helpers import add_comment, seed_document, seed_thread
from infra import state
from infra.database import get_db
from plans import service

AGENT = "agent"
SUBJECT = "message:m1"
WRONG = "It took the price from the older list."
SORTED = {"operation": "triage", "subject_key": SUBJECT, "tier": "note", "new_work": "no", "went_wrong": WRONG}
CLOSED = {"operation": "outcome", "subject_key": SUBJECT, "outcome": "instruction"}


@pytest.fixture
def db(isolated_db, workspace):
    connection = get_db()
    for project in ("home", "elsewhere"):
        connection.execute(
            "INSERT INTO projects (id,name,path,created_at,updated_at) VALUES (?,?,?,'t','t')",
            (project, project, str(workspace / "projects" / project)),
        )
    for thread, project in ((AGENT, "home"), ("peer", "home"), ("outsider", "elsewhere")):
        seed_thread(connection, thread)
        connection.execute("UPDATE threads SET project_id=? WHERE id=?", (project, thread))
    _corrected(connection, SUBJECT)
    connection.commit()
    token = state._current_thread_id.set(AGENT)
    try:
        yield connection
    finally:
        state._current_thread_id.reset(token)
        connection.close()


@pytest.fixture
def workspace(tmp_path, monkeypatch) -> Path:
    root = (tmp_path / "workspace").resolve()
    (root / "projects" / "home" / "context").mkdir(parents=True)
    (root / "projects" / "elsewhere").mkdir()
    monkeypatch.setattr("infra.config.WORKSPACE", root)
    monkeypatch.setattr("tools.sandbox_config._STATIC_ALLOWED_RW", [root])
    return root


def _corrected(db, subject: str) -> None:
    from infra.outcome_events import record_outcome_event

    record_outcome_event(
        db, dedupe_key=f"correction:{subject}", event_name="measurement.correction", source="agent",
        provenance="agent_recorded", ts="2026-10-20T00:00:00+00:00", subject_key=subject, agent_thread_id=AGENT,
        attributes={"label": "correction"},
    )


def _call(call: dict, *, dispatched: bool = False) -> str:
    """The registry's answer to one call, made by its name or through the generic ``tool_call``."""
    from tools.continuity import ContinuityEditTool
    from tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(ContinuityEditTool())
    if dispatched:
        return asyncio.run(registry.execute("tool_call", {"name": "continuity_edit", "arguments": call}))
    return asyncio.run(registry.execute("continuity_edit", call))


def _refusal(call: dict, **how) -> str:
    """The refusal's own words, between the prefix and the generic line the registry closes every error with."""
    text = _call(call, **how)
    assert text.startswith("Error: ") and text.endswith("\n\n[Analyze the error above and try a different approach.]"), text
    return text.removeprefix("Error: ").partition("\n\n[")[0]


def _stored(db, event: str) -> dict:
    (row,) = db.execute("SELECT attributes FROM outcome_events WHERE event_name=?", (event,)).fetchall()
    return json.loads(row["attributes"])


def _none_stored(db) -> bool:
    return db.execute(
        "SELECT COUNT(*) FROM outcome_events WHERE event_name IN (?,?)", (TRIAGE_EVENT, OUTCOME_EVENT),
    ).fetchone()[0] == 0


def _work(db, owner: str) -> dict[str, str]:
    """A plan with a plain phase holding a task, and a run whose step holds a task of its own."""
    plan = service.ensure_plan("thread", owner, db=db)

    def add(kind: str, parent: str | None = None, **fields) -> str:
        return service.add_node(
            plan.id, kind=kind, title=f"{kind} title", acceptance_criteria="Done", parent_id=parent, db=db, **fields,
        ).id

    phase = add("phase")
    task = add("task", phase)
    run = add("phase", phase, workflow_ref="letter", workflow_version="v1")
    # A run's steps carry its workflow_ref too, as ``plans.workflow_fields.build_run`` writes them.
    step = add("task", run, workflow_ref="letter", workflow_version="v1", workflow_step="draft", difficulty="routine")
    piece = add("task", step)
    nested = add(
        "phase", run, workflow_ref="proof", workflow_version="v1", workflow_step="proof", difficulty="routine",
    )
    nested_step = add(
        "task", nested, workflow_ref="proof", workflow_version="v1", workflow_step="read", difficulty="routine",
    )
    db.commit()
    return {
        "phase": phase, "task": task, "run": run, "step": step,
        "piece": piece, "nested": nested, "nested_step": nested_step,
    }


@pytest.mark.parametrize("dispatched", [False, True], ids=["by-name", "tool_call"])
@pytest.mark.parametrize("tier", ["note", "miss", "serious"])
def test_a_call_from_an_older_tool_list_is_told_enough_to_send_it_again(db, tier, dispatched):
    older = {"operation": "triage", "subject_key": SUBJECT, "tier": tier, "cause": "process_gap", "new_work": "no"}

    assert _refusal(older, dispatched=dispatched) == (
        f"went_wrong is required for tier {tier}; nothing was recorded. Call again with the same fields plus "
        "went_wrong: the call you made that went wrong, in one sentence, naming no person or organization. "
        "If you can't tell which call, say what came out wrong and that you can't tell. "
        "Send went_wrong even if your copy of this tool doesn't list it."
    )
    assert _none_stored(db)

    assert not _call({**older, "went_wrong": WRONG}, dispatched=dispatched).startswith("Error")
    assert _stored(db, TRIAGE_EVENT)["went_wrong"] == WRONG


def test_other_saves_go_through_while_a_triage_reads_the_threads_history(db, monkeypatch):
    from core import correction_learning

    path = db.execute("PRAGMA database_list").fetchone()["file"]
    walk, others = correction_learning.serious_proposed, []

    def reading(*args) -> bool:
        other = sqlite3.connect(path, timeout=0)  # refused at once if the triage holds the write lock
        try:
            other.execute("UPDATE threads SET title='renamed meanwhile' WHERE id='peer'")
            other.commit()
        finally:
            other.close()
        others.append("saved")
        return walk(*args)

    monkeypatch.setattr(correction_learning, "serious_proposed", reading)

    assert not _call(SORTED).startswith("Error")
    assert others == ["saved"]
    assert _stored(db, TRIAGE_EVENT)["serious_proposed"] == "no"


def test_a_slow_save_is_logged_under_its_operation(db, monkeypatch):
    from tools import continuity

    scopes = []
    write = continuity.write_transaction
    monkeypatch.setattr(continuity, "write_transaction", lambda db, *, scope: scopes.append(scope) or write(db, scope=scope))

    assert not _call(SORTED).startswith("Error")
    assert not _call(CLOSED).startswith("Error")
    assert scopes == ["continuity_edit_triage", "continuity_edit_outcome"]


def test_an_instruction_may_leave_out_what_went_wrong_and_no_tasks_is_stored_as_not_known(db):
    call = {key: value for key, value in SORTED.items() if key != "went_wrong"}
    assert not _call({**call, "tier": "instruction"}).startswith("Error")
    stored = _stored(db, TRIAGE_EVENT)
    assert "went_wrong" not in stored and stored["about"] == [] and stored["point"] == 1


def test_a_point_that_is_no_correction_records_only_its_tier_and_point(db):
    aside = {"operation": "triage", "subject_key": SUBJECT, "tier": "not_correction", "point": 2}
    for extra in ({"went_wrong": WRONG}, {"about": []}):
        assert "a not_correction triage records only its tier and its point" in _call({**aside, **extra})
    assert _none_stored(db)

    assert not _call(aside).startswith("Error")
    assert _stored(db, TRIAGE_EVENT) == {"tier": "not_correction", "point": 2}


def test_a_point_names_tasks_and_runs_with_the_step_at_any_depth(db):
    mine, theirs = _work(db, AGENT), _work(db, "peer")
    about = [
        {"task_id": mine["task"]}, {"task_id": mine["run"]}, {"task_id": theirs["run"]},
        *({"task_id": mine["run"], "step_id": mine[part]} for part in ("step", "piece", "nested", "nested_step")),
    ]
    assert not _call({**SORTED, "about": about}).startswith("Error")
    assert _stored(db, TRIAGE_EVENT)["about"] == about


def test_work_an_agent_cannot_read_an_unknown_id_and_a_plain_phase_get_one_refusal(db):
    outside = _work(db, "outsider")["task"]
    phase = _work(db, AGENT)["phase"]
    for task_id in (outside, "no-such-task", phase):
        assert _refusal({**SORTED, "about": [{"task_id": task_id}]}) == (
            f"about names {task_id}, which is not a task or a workflow run in a plan you can read; nothing was "
            "recorded. Check the id and call again. If you can't tell which task, leave it out."
        )
    assert _none_stored(db)


def test_part_of_a_run_named_as_the_task_is_answered_with_the_run_to_name(db):
    mine = _work(db, AGENT)
    for part in ("step", "piece", "nested", "nested_step"):
        for named in ({"task_id": mine[part]}, {"task_id": mine[part], "step_id": "draft"}):
            assert _refusal({**SORTED, "about": [named]}) == (
                f"about names {mine[part]} as a task, but it is part of the workflow run {mine['run']}; nothing was "
                f"recorded. Give task_id {mine['run']}, add step_id {mine[part]} only if you can tell the wrong call "
                "was made there, and call again."
            )
    assert _none_stored(db)


def test_a_step_must_be_part_of_the_work_it_is_named_with_and_given_by_its_own_id(db):
    mine = _work(db, AGENT)
    for task, step in (
        (mine["task"], mine["step"]), (mine["task"], mine["task"]), (mine["run"], "draft"), (mine["run"], "no-such-step"),
    ):
        assert _refusal({**SORTED, "about": [{"task_id": task, "step_id": step}]}) == (
            f"about names step {step}, which is not part of {task}; nothing was recorded. step_id is the step's own "
            "id in the plan, not its name, and only a workflow run has steps. Check both ids, or leave step_id out "
            "if you can't tell which step, and call again."
        )
    assert _none_stored(db)


def test_an_entry_with_another_key_is_refused_by_the_schema(db):
    refusal = _call({**SORTED, "about": [{"task_id": "t", "title": "The letter"}]})
    assert "unexpected about[0].title (valid keys: step_id, task_id)" in refusal


def test_a_call_over_the_size_one_record_holds_names_what_to_shorten(db):
    task = _work(db, AGENT)["task"]
    assert _refusal({**SORTED, "about": [{"task_id": task}] * 200}) == (
        "this triage is over the 4 KB one record can hold; nothing was recorded. "
        "Name fewer tasks in about, or shorten went_wrong, and call again."
    )
    assert _none_stored(db)


def test_a_list_no_record_can_hold_is_refused_before_its_tasks_are_looked_up(db):
    # Unknown ids: looking up the first would refuse it by name instead.
    assert _refusal({**SORTED, "about": [{"task_id": f"no-such-task-{number}"} for number in range(200)]}) == (
        "this triage is over the 4 KB one record can hold; nothing was recorded. "
        "Name fewer tasks in about, or shorten went_wrong, and call again."
    )
    assert _none_stored(db)


def test_the_second_record_for_a_point_names_the_way_to_record_another(db):
    for call, kind in ((SORTED, "triage"), (CLOSED, "outcome")):
        assert not _call(call).startswith("Error")
        assert _refusal(call) == (
            f"point 1 of this correction already has its {kind}, which can't be changed. If this is about another "
            "point of the same correction, call again with that point's number in point."
        )


def test_the_instruction_file_is_read_against_the_project_then_the_workspace_and_stored_one_way(db, workspace):
    path = workspace / "projects" / "home" / "context" / "LETTERS.md"
    path.write_text("Use the current price list.\n")
    (workspace / "RULES.md").write_text("Rules.\n")

    for point, (named, stored) in enumerate((
        ("context/LETTERS.md", "projects/home/context/LETTERS.md"),
        ("projects/home/context/LETTERS.md", "projects/home/context/LETTERS.md"),
        (str(path), "projects/home/context/LETTERS.md"),
        ("RULES.md", "RULES.md"),
    ), start=1):
        assert not _call({**CLOSED, "point": point, "instruction_file": named}).startswith("Error")
        row = db.execute(
            "SELECT attributes FROM outcome_events WHERE event_name=? AND json_extract(attributes,'$.point')=?",
            (OUTCOME_EVENT, point),
        ).fetchone()
        assert json.loads(row["attributes"])["instruction_file"] == stored


def test_a_missing_file_and_one_the_agent_may_not_read_get_one_refusal(db, workspace):
    fenced = workspace / "projects" / "elsewhere" / "NOTES.md"
    fenced.write_text("Not this agent's.\n")
    for named in ("context/MISSING.md", str(fenced), str(workspace / "projects" / "home" / "context")):
        assert _refusal({**CLOSED, "instruction_file": named}) == (
            f"instruction_file {named} is not a file you can read; nothing was recorded. Write the instruction "
            "first and give that file's path, or leave instruction_file out if you wrote none, and call again."
        )
    assert _none_stored(db)


def test_a_correction_on_a_document_whose_file_is_gone_takes_no_new_record(db):
    from registry.models import retire

    artifact = seed_document(db, AGENT, name="letter.md")
    comment, _ = add_comment(db, artifact, author_kind="user", author_id=None)
    subject = f"doc-comment:{comment['id']}"
    _corrected(db, subject)
    db.commit()
    retire(artifact, tombstone=True, cause="file_gone", db=db)
    db.commit()

    for call in (SORTED, CLOSED):
        assert _refusal({**call, "subject_key": subject}) == (
            "the document this correction was made on is gone, so nothing was recorded. "
            "There is nothing more to record for it."
        )
    assert _none_stored(db)
