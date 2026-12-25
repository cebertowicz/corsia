"""What ``corsia_api``'s Measurement reads return for Local only projects and chats.

Real routes and the real tool over the scene of ``test_conductor_api_words``, with figures for its sealed
chat: every text that chat wrote, or that names it or its project, contains SEALED or ``sealed-lesson``.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json

import pytest

from infra.database import get_db
from infra.project_fence import WITHHELD_LOCAL_ONLY, WITHHELD_LOCAL_ONLY_CHAT
from tests.auth_fixtures import OWNER_USER
from tests.test_conductor_api_words import (
    _agent, _cloud_off, _person, _shape, scene, workspace,  # noqa: F401 - fixtures
)
from tests.test_measurement_agents import _seed_agent, _seed_period
from tests.test_measurement_workflows import end_run, measure, phase, step
from tools import conductor_api_words
from tools.conductor_api_policy import registered_routes, route_class
from tools.conductor_api_words import READS

pytestmark = pytest.mark.usefixtures("signed_in_defaults")

LESSON = "55555555-5555-4555-8555-555555555555"
ALL = {"project": "all", "agent": "none", "timezone": "UTC"}
CALLS = {
    "agents": ("/api/measurement/agents", ALL),
    "no-task-calls": ("/api/measurement/no-task-calls", ALL),
    "where-to-look": ("/api/measurement/where-to-look", ALL),
    "where-to-look (project)": ("/api/measurement/where-to-look", {**ALL, "project": "beta"}),
    "where-to-look (agent)": ("/api/measurement/where-to-look", {**ALL, "project": "beta", "agent": "mover"}),
    "agent-kpis": ("/api/measurement/agent-kpis", {**ALL, "project": "beta", "agent": "sealed"}),
    "workflows": ("/api/measurement/workflows", ALL),
    "workflows (opened)": ("/api/measurement/workflows", {**ALL, "workflow": "SEALED-flow"}),
    "workflows (shared)": ("/api/measurement/workflows", {**ALL, "workflow": "shared-flow"}),
    "lessons": ("/api/measurement/lessons", {"project": "all", "agent": "none"}),
    "lessons (opened)": ("/api/measurement/lessons", {"project": "all", "agent": "none", "lesson_id": LESSON}),
}
#: Measurement reads that name no chat, project or anything one wrote: figures, model names and fixed text.
WORDLESS = {f"/api/measurement/{name}" for name in ("series", "series/index", "models", "cost", "limits", "key-figures")}


def _sealed(answer) -> bool:
    text = json.dumps(answer)
    return "SEALED" in text or "sealed-lesson" in text


def _run(db, run, plan_id, workflow, titles, *, state="failed"):
    """One finished run whose first step has the run's state."""
    now = datetime.now(timezone.utc)
    start, end = ((now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ") for days in (3, 2))
    phase(db, run, plan_id, workflow=workflow, created=start, state=state, ended=end)
    for index, title in enumerate(titles):
        step(db, f"{run}-{index}", plan_id, run, f"step-{index}", title=title, workflow=workflow, created=start,
             ended=end, order=index, state=state if index == 0 else "accepted")
    end_run(db, f"{run}-0", state)


def _lesson(root, slug, name, owner, statement):
    from core.lesson_files import render_trial
    from core.lesson_trials import Trial

    path = root / "projects" / slug / "skills" / name / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(render_trial(
        lesson_id=LESSON if slug == "beta" else LESSON.replace("5", "6"), owner=owner, name=name,
        description="A lesson.", text=statement, trial=Trial("hypothesis", "2030-10-01"),
        source_refs=[{"kind": "test", "reference": statement}]))


@pytest.fixture
def measured(scene, monkeypatch):  # noqa: F811
    """The scene with a figure of every kind for its sealed chat, and the same kinds for the plain one."""
    from api import measurement

    monkeypatch.setattr(measurement, "WORKSPACE", scene["root"])  # bound at import, before the scene's workspace
    db = scene["db"]
    _seed_agent(db, "mover", project_id="beta")
    db.execute("UPDATE threads SET user_id=?, title='SEALED mover' WHERE id='mover'", (OWNER_USER,))
    db.execute("UPDATE threads SET agent_enabled=1, agent_status='active' WHERE id IN ('sealed','agent','plain')")
    db.commit()
    now = datetime.now(timezone.utc)
    for days, late in ((10, 3), (3, 20)):
        _seed_period(db, "mover", (now - timedelta(days=days)).date().isoformat(), 30, not_first_try=late)
    _run(db, "run-s", scene["sealed"], "SEALED-flow", ["SEALED step"])
    _run(db, "both-s", scene["sealed"], "shared-flow", ["SEALED own step", "Shared step"])
    _run(db, "both-p", scene["plain"], "shared-flow", ["PLAIN own step", "Shared step"])
    measure(db, "sealed", "SEALED-flow", name="SEALED kpi")
    for thread, calls in (("sealed", 7), ("plain", 3)):
        db.execute("INSERT INTO plan_unattributed_dispatches VALUES (?,?,?,'none',?)",
                   (f"turn-{thread}", thread, calls, (now - timedelta(days=2)).isoformat()))
    _lesson(scene["root"], "beta", "sealed-lesson", "sealed", "SEALED statement")
    _lesson(scene["root"], "alpha", "plain-lesson", "plain", "PLAIN statement")
    db.commit()
    return scene


def _mark(db):
    """The chats marked by themselves, in a project with no rule, whose own name may then be read."""
    db.execute("UPDATE projects SET name='PLAIN project' WHERE id='beta'")
    db.execute("UPDATE threads SET title='PLAIN lead' WHERE id='beta-lead'")
    db.execute("UPDATE threads SET local_only=1 WHERE id IN ('sealed','worker','mover')")
    db.commit()


def test_every_open_measurement_read_is_guarded_or_wordless():
    """A new Measurement read agents can call must be added to ``READS``, or ruled out in ``WORDLESS``."""
    from main import app

    found = {route.path for route in registered_routes(app)
             if getattr(route, "path", "").startswith("/api/measurement")
             and "GET" in (getattr(route, "methods", None) or ()) and route_class(route) == "open"}
    guarded = {path for path in READS if path.startswith("/api/measurement")}
    assert found == guarded | WORDLESS
    assert guarded == {path for path, _query in CALLS.values()}


@pytest.mark.parametrize("name", CALLS)
@pytest.mark.parametrize("reader", ["agent", "alpha-lead"])
@pytest.mark.asyncio
async def test_a_local_only_projects_words_are_withheld_and_its_figures_stay(measured, name, reader):
    before = _person(*CALLS[name])
    assert _sealed(before)
    _cloud_off(measured["db"])
    after = await _agent(reader, *CALLS[name])
    assert not _sealed(after) and WITHHELD_LOCAL_ONLY in json.dumps(after)
    assert _shape(after) == _shape(before)
    assert _person(*CALLS[name]) == before


@pytest.mark.parametrize("name", [name for name in CALLS if name != "where-to-look (project)"])  # names no chat
@pytest.mark.parametrize("reader", ["agent", "beta-lead"])  # its own project's lead is a cloud reader too
@pytest.mark.asyncio
async def test_a_marked_chats_words_are_withheld_where_its_project_is_not(measured, name, reader, monkeypatch):
    from infra import local_only

    _mark(measured["db"])
    before = _person(*CALLS[name])
    assert _sealed(before)
    after = await _agent(reader, *CALLS[name])
    text = json.dumps(after)
    assert not _sealed(after) and WITHHELD_LOCAL_ONLY_CHAT in text and WITHHELD_LOCAL_ONLY not in text
    assert _shape(after) == _shape(before)
    monkeypatch.setattr(local_only, "_is_cloud", lambda selector, *, db: False)
    assert await _agent(reader, *CALLS[name]) == before


@pytest.mark.parametrize("name", CALLS)
@pytest.mark.asyncio
async def test_an_agent_that_is_itself_local_only_reads_every_word(measured, name):
    _cloud_off(measured["db"])
    measured["db"].execute("UPDATE threads SET local_only=1 WHERE id='agent'")
    measured["db"].commit()
    assert await _agent("agent", *CALLS[name]) == _person(*CALLS[name])


@pytest.mark.asyncio
async def test_words_a_readable_chat_wrote_too_stay(measured):
    """The plain chat's rows are untouched, and what both chats used is not the sealed one's alone."""
    _cloud_off(measured["db"])
    table = (await _agent("agent", *CALLS["workflows"]))["workflows"]
    assert sorted(row["ref"] for row in table) == sorted([WITHHELD_LOCAL_ONLY, "shared-flow"])
    [opened] = (await _agent("agent", *CALLS["workflows (shared)"]))["workflows"]
    assert opened["steps"] == ["PLAIN own step", WITHHELD_LOCAL_ONLY, "Shared step"]
    runs = {run["run_id"]: (run["agent"]["label"], run["failed_step"]) for run in opened["history"]}
    assert runs == {"both-s": (WITHHELD_LOCAL_ONLY, WITHHELD_LOCAL_ONLY), "both-p": ("PLAIN chat", "PLAIN own step")}
    calls = (await _agent("agent", *CALLS["no-task-calls"]))["agents"]
    assert [(row["label"], row["calls_without_task"]) for row in calls] == [(WITHHELD_LOCAL_ONLY, 7), ("PLAIN chat", 3)]
    lessons = (await _agent("agent", *CALLS["lessons"]))["rows"]
    assert {(row["id"], row["name"]) for row in lessons} == {
        (WITHHELD_LOCAL_ONLY, WITHHELD_LOCAL_ONLY), (LESSON.replace("5", "6"), "plain-lesson")}


def test_a_step_renamed_after_the_answer_is_still_withheld(measured):
    path, query = CALLS["workflows (opened)"]
    answer = _person(path, query)
    _cloud_off(measured["db"])
    measured["db"].execute("UPDATE plan_nodes SET title='Another title' WHERE id='run-s-0'")
    measured["db"].commit()
    [row] = READS[path](conductor_api_words._Reader("agent", {}, measured["db"]), answer)["workflows"]
    assert row["steps"] == [WITHHELD_LOCAL_ONLY]


@pytest.mark.asyncio
async def test_a_deleted_chats_run_does_not_make_shared_words_readable(measured):
    """A deleted chat's plan stays, but no reader can read the chat: only chats that exist count as writers."""
    db = measured["db"]
    _cloud_off(db)
    db.execute("INSERT INTO plans (id,owner_kind,owner_id,state,revision,created_at,updated_at) "
               "VALUES ('plan-gone','thread','gone','active',1,'t','t')")
    _run(db, "gone-run", "plan-gone", "SEALED-flow", ["SEALED step"])
    db.commit()
    assert not _sealed(await _agent("agent", *CALLS["workflows"]))
    [opened] = (await _agent("agent", *CALLS["workflows (opened)"]))["workflows"]
    assert opened["ref"] == WITHHELD_LOCAL_ONLY and opened["steps"] == [WITHHELD_LOCAL_ONLY]


def test_a_workflow_no_chat_is_found_for_keeps_its_name(measured):
    """The answer lists only workflows that existing chats ran, so this takes a change between answer and look-up."""
    path, query = CALLS["workflows (shared)"]
    answer = _person(path, query)
    _cloud_off(measured["db"])
    measured["db"].execute("UPDATE plan_nodes SET workflow_ref='other-flow' WHERE workflow_ref='shared-flow'")
    measured["db"].commit()
    [row] = READS[path](conductor_api_words._Reader("agent", {}, measured["db"]), answer)["workflows"]
    assert row["ref"] == "shared-flow" and row["steps"] == answer["workflows"][0]["steps"]


def test_a_withheld_owners_kpi_is_not_named_by_the_verdict(measured):
    """The one free text a verdict carries: the KPI it waits on, in its inputs and in the summary line."""
    _cloud_off(measured["db"])
    line = "2 values for SEALED kpi aren't confirmed yet."
    answer = {"workflows": [{"ref": "shared-flow", "owner": {"id": "sealed", "label": "SEALED chat"},
                             "verdict": {"word": "not_enough_data", "inputs": {"kpi": "SEALED kpi", "k": 2}},
                             "summary": [line, "Fixed text."]}]}
    [row] = READS["/api/measurement/workflows"](
        conductor_api_words._Reader("agent", {}, measured["db"]), answer)["workflows"]
    assert row["verdict"]["inputs"] == {"kpi": WITHHELD_LOCAL_ONLY, "k": 2}
    assert row["summary"] == [WITHHELD_LOCAL_ONLY, "Fixed text."] and row["owner"]["label"] == WITHHELD_LOCAL_ONLY


def test_a_read_or_unreadable_file_of_a_local_only_project_is_not_named(measured):
    _cloud_off(measured["db"])
    folder = measured["root"] / "projects"
    read = {"thread_id": "plain", "id": None, "version": None, "kind": "guidance"}
    paths = [str(folder / "beta" / "skills" / "SEALED" / "SKILL.md"), str(folder / "alpha" / "skills" / "a" / "SKILL.md")]
    answer = {"unidentified_reads": [{**read, "path": path} for path in paths] + [
                  {**read, "thread_id": "sealed", "path": "SEALED/SKILL.md"}],
              "coverage": {"unavailable_sources": [{"path": path, "reason": "OSError"} for path in paths]}}
    out = READS["/api/measurement/lessons"](conductor_api_words._Reader("agent", {}, measured["db"]), answer)
    assert not _sealed(out) and _shape(out) == _shape(answer)
    assert out["unidentified_reads"][1] == answer["unidentified_reads"][1]
    assert out["coverage"]["unavailable_sources"][1] == answer["coverage"]["unavailable_sources"][1]


def test_withholding_reads_no_more_for_more_rows(measured):
    db = measured["db"]

    def added(name):
        path, query = CALLS[name]
        answer, statements, connection = _person(path, query), [], get_db()
        connection.set_trace_callback(statements.append)
        try:
            READS[path](conductor_api_words._Reader("agent", {}, connection), answer)
        finally:
            connection.close()
        reads = [text for text in statements if text != "ROLLBACK"]  # the pool's, as the connection goes back
        return len(reads), len(json.dumps(answer))

    names = ("agents", "no-task-calls", "workflows", "workflows (shared)")
    _cloud_off(db)
    before = {name: added(name) for name in names}
    for index in range(3):
        _seed_agent(db, f"more-{index}", project_id="beta" if index % 2 else "alpha")
        db.execute("UPDATE threads SET user_id=? WHERE id=?", (OWNER_USER, f"more-{index}"))
        db.execute("INSERT INTO plan_unattributed_dispatches VALUES (?,?,1,'none',?)",
                   (f"turn-{index}", f"more-{index}", (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()))
        db.commit()
        for workflow in (f"flow-{index}", "shared-flow"):
            _run(db, f"{workflow}-{index}", f"plan-more-{index}", workflow, [f"Step {index}", "Shared step"])
    after = {name: added(name) for name in names}
    assert {name: count for name, (count, _) in after.items()} == {name: count for name, (count, _) in before.items()}
    assert all(after[name][1] > before[name][1] for name in names)
