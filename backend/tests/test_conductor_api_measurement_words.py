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
from tests.test_agent_kpi_api import definition, stored
from tests.test_conductor_api_words import (
    _agent, _cloud_off, _person, _shape, scene, workspace,  # noqa: F401 - fixtures
)
from tests.test_measurement_agents import _seed_agent, _seed_period
from tests.test_measurement_workflows import end_run, measure, phase, step
from tools import conductor_api_words
from tools.conductor_api_policy import registered_routes, route_class
from tools.conductor_api_words import READS
from tools.corsia_api import CorsiaApiTool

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
WORDLESS = {f"/api/measurement/{name}" for name in (
    "series", "series/index", "models", "cost", "limits", "key-figures", "corrected-mistakes")}
#: Measurement reads only the signed-in person gets.
PERSON_ONLY = {
    "/api/measurement/corrected-mistakes/list": {**ALL, "list": "sorted"},
    "/api/measurement/corrected-mistakes/overview": {**ALL, "grain": "weeks"},
    "/api/measurement/corrected-mistakes/trend": {**ALL, "grain": "weeks"},
}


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
    """A new Measurement read agents can call must be added to ``READS``, or ruled out in one of the two sets above."""
    from main import app

    found = {route.path for route in registered_routes(app)
             if getattr(route, "path", "").startswith("/api/measurement")
             and "GET" in (getattr(route, "methods", None) or ()) and route_class(route) == "open"}
    guarded = {path for path in READS if path.startswith("/api/measurement")}
    assert found == guarded | WORDLESS | PERSON_ONLY.keys()
    assert guarded == {path for path, _query in CALLS.values()}


@pytest.mark.parametrize("path", PERSON_ONLY)
@pytest.mark.asyncio
async def test_a_read_for_the_person_only_refuses_an_agent(measured, path):
    query = PERSON_ONLY[path]
    _person(path, query)
    answer = json.loads(await CorsiaApiTool().execute("GET", path, query=query, _thread_id="agent"))
    assert answer["status"] == 403 and "items" not in json.dumps(answer)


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


def test_a_workflow_no_chat_is_found_for_is_withheld(measured, monkeypatch):
    """The answer lists only workflows that existing chats ran, so this takes a change between answer and look-up."""
    from infra import local_only

    path, query = CALLS["workflows (shared)"]
    answer = _person(path, query)
    measured["db"].execute("UPDATE plan_nodes SET workflow_ref='other-flow' WHERE workflow_ref='shared-flow'")
    measured["db"].commit()
    steps = answer["workflows"][0]["steps"]

    def read():
        [row] = READS[path](conductor_api_words._Reader("agent", {}, measured["db"]), answer)["workflows"]
        return row["ref"], row["steps"]

    assert len(steps) == 3 and read() == (WITHHELD_LOCAL_ONLY_CHAT, [WITHHELD_LOCAL_ONLY_CHAT] * 3)
    with monkeypatch.context() as local_reader:
        local_reader.setattr(local_only, "_is_cloud", lambda selector, *, db: False)
        assert read() == ("shared-flow", steps)
    _cloud_off(measured["db"])
    assert read() == (WITHHELD_LOCAL_ONLY, [WITHHELD_LOCAL_ONLY] * 3)


def test_a_kpis_event_values_versions_and_formula_are_withheld(measured):
    """An agent's words reach its KPIs' figures too: a conflicted key, a version's name, a value and a reason."""
    db, now = measured["db"], datetime.now(timezone.utc)
    kpis = {
        "SEALED level": {"formula": "level", "min_n": 1, "num": {
            "event": "sealed.done", "sum": "amount", "per": ["matter"], "where": {"SEALED_id": "SEALED case"}}},
        "SEALED middle": {"formula": "percentile", "min_n": 1, "num": {"event": "sealed.done", "attr": "matter", "p": 50}},
        "SEALED unfit": {"formula": "SEALED formula", "min_n": 1, "num": {"event": "sealed.done"}},
    }
    definition(db, measured["root"], "event", "sealed.done", {"attributes": {}}, owner="sealed")
    db.execute("UPDATE measure_definitions SET version_attr='edition' WHERE name='sealed.done'")
    for name, spec in kpis.items():
        definition(db, measured["root"], "kpi", name, spec, owner="sealed")
    for index, (days, matter, amount, edition) in enumerate((
            (3, "SEALED matter", 1, "SEALED first"), (3, "SEALED matter", 2, "SEALED first"),
            (2, "SEALED other", 5, "SEALED second"))):
        stored(db, "sealed.done", f"sealed.done:{index}", (now - timedelta(days=days)).isoformat(),
               {"SEALED_id": "SEALED case", "matter": matter, "amount": amount, "edition": edition},
               agent="sealed", project="beta")
    db.commit()

    def read(answer):
        rows = dict(zip(names, answer["kpis"], strict=True))
        [tied] = [period for period in rows["SEALED level"]["periods"] if period["conflicted"]]
        return {"key": tied["conflicted"], "version": [item["version"] for item in rows["SEALED level"]["versions"]],
                "its figures": [item["version"] for item in tied["versions"]],
                "hash": {item["short_hash"] for item in rows["SEALED level"]["versions"]},
                "value": {period["value"] for period in rows["SEALED middle"]["periods"]} - {None},
                "reason": {period["reason"] for period in rows["SEALED unfit"]["periods"]},
                "formula": rows["SEALED level"]["spec"]}

    path, query = CALLS["agent-kpis"]
    answer = _person(path, query)
    names = [row["name"] for row in answer["kpis"]]
    before = read(answer)
    assert all(_sealed(sorted(value) if isinstance(value, set) else value) for value in before.values())
    assert before["key"] == [["SEALED matter"]] and before["version"] == ["SEALED first", "SEALED second"]

    _cloud_off(db)
    out = READS[path](conductor_api_words._Reader("agent", {}, db), answer)
    words = WITHHELD_LOCAL_ONLY
    assert not _sealed(out)
    assert read(out) == {"key": [[words]], "version": ["v1", "v2"], "its figures": ["v1", "v2"], "hash": {words},
                         "value": {words}, "reason": {words}, "formula": {"formula": words, "min_n": 1, "num": words}}
    figures = [_shape([{**row, "spec": None} for row in kept["kpis"]]) for kept in (answer, out)]
    assert figures[0] == figures[1]


def test_the_short_form_of_a_kpi_keeps_only_figures_and_the_reports_own_words(measured):
    db, now = measured["db"], datetime.now(timezone.utc)
    definition(db, measured["root"], "event", "sealed.done", {"attributes": {}}, owner="sealed")
    for name, spec in {
        "SEALED middle": {"formula": "percentile", "min_n": 1,
                          "num": {"event": "sealed.done", "attr": "matter", "p": 50}},
        "SEALED unfit": {"formula": "SEALED formula", "min_n": 1, "num": {"event": "sealed.done"}},
    }.items():
        definition(db, measured["root"], "kpi", name, spec, owner="sealed")
    stored(db, "sealed.done", "sealed.done:0", now.isoformat(), {"matter": "SEALED matter"},
           agent="sealed", project="beta")
    db.commit()
    path, query = CALLS["agent-kpis"]
    answer = _person(path, {**query, "summary": True})
    rows = {row["name"]: row for row in answer["kpis"]}
    assert rows["SEALED middle"]["current"]["value"] == "SEALED matter"
    assert "SEALED" in rows["SEALED unfit"]["current"]["reason"]
    # Fields nobody has added yet, holding the agent's words, at the top of a row and inside a period.
    added = answer["kpis"][0]
    added.update(workflow="SEALED-flow", label="SEALED label", extra="SEALED extra",
                 more={"SEALED key": "SEALED value"}, listed=["SEALED item"])
    added["current"].update(extra="SEALED nested", more={"SEALED key": 1})

    _cloud_off(db)
    out = READS[path](conductor_api_words._Reader("agent", {}, db), answer)

    words = WITHHELD_LOCAL_ONLY
    assert not _sealed(out)
    changed = out["kpis"][0]
    assert [changed[key] for key in ("name", "workflow", "label", "extra", "more", "listed")] == [words] * 6
    assert (changed["current"]["extra"], changed["current"]["more"]) == (words, words)
    for before, after in zip(answer["kpis"], out["kpis"], strict=True):
        assert after["definition_version"] == before["definition_version"]
        for period in ("current", "last_complete"):
            for key in ("period", "status", "n", "unknown", "partial"):
                assert after[period][key] == before[period][key]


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


def _installed(db, thread, version, path, *, owner=None):
    """One chat's installed copy of the lesson at an earlier version, from this file."""
    from core.installed_context import INSTALLED_SOURCES, RESPONSIBILITY_MAP_SNAPSHOT

    lesson = {"id": LESSON, "behavioral_sha256": version, "name": "sealed-lesson", "path": str(path), "raw_sha256": "b" * 64,
              "index_line": f"- sealed-lesson: SEALED line ({path})", **({"scope": "thread", "scope_id": owner} if owner else {})}
    db.execute("INSERT INTO messages(id, thread_id, seq, role, content, created_at, metadata)"
               " VALUES (?,?,9000,'system','','2026-10-01T00:00:00Z',?)", (
        f"installed-{thread}", thread, json.dumps({
            RESPONSIBILITY_MAP_SNAPSHOT: {}, INSTALLED_SOURCES: [
                {"source_id": "dynamic:skills-index", "inclusion": "included", "metadata": {"lessons": [lesson]}}]})))
    db.commit()


async def _versions(version):
    """The earlier version's row in the list, and the same version opened, as the plain agent reads them."""
    path, query = CALLS["lessons (opened)"]
    person = _person(*CALLS["lessons"])["rows"]
    rows = (await _agent("agent", *CALLS["lessons"]))["rows"]
    [row] = [row for row, whole in zip(rows, person, strict=True) if whole["version"] == version]
    return row, (await _agent("agent", path, {**query, "version": version}))["detail"]


@pytest.mark.parametrize("file", ["changed", "deleted"])
@pytest.mark.parametrize("reviewed_by", [None, "plain"])
async def test_an_earlier_version_is_withheld_with_the_file_it_came_from(measured, file, reviewed_by):
    """No current file matches it, and its only owner, if it has one, is a chat the reader may read."""
    db, path = measured["db"], measured["root"] / "projects" / "beta" / "skills" / "sealed-lesson" / "SKILL.md"
    _installed(db, "plain", "a" * 64, path)
    if reviewed_by:
        path.write_text(path.read_text().replace("owner: sealed", f"owner: {reviewed_by}"))
    if file == "deleted":
        path.unlink()
    row, detail = await _versions("a" * 64)
    assert row["id"] == LESSON and "SEALED line" in json.dumps(detail)  # nothing is Local only yet
    _cloud_off(db)
    row, detail = await _versions("a" * 64)
    assert row["id"] == detail["id"] == WITHHELD_LOCAL_ONLY
    assert not _sealed([row, detail])
    assert row["source_status"] == {"changed": "changed", "deleted": "unavailable"}[file] and detail["reference_count"] == 1


async def test_an_earlier_version_from_a_marked_chats_own_folder_is_withheld(measured):
    db = measured["db"]
    _mark(db)
    _installed(db, "plain", "a" * 64, measured["root"] / ".threads" / "sealed" / "skills" / "sealed-lesson" / "SKILL.md", owner="sealed")
    (measured["root"] / "projects" / "beta" / "skills" / "sealed-lesson" / "SKILL.md").unlink()
    row, detail = await _versions("a" * 64)
    assert row["id"] == detail["id"] == WITHHELD_LOCAL_ONLY_CHAT and not _sealed([row, detail])


async def test_an_earlier_version_of_a_readable_file_stays(measured):
    db = measured["db"]
    _cloud_off(db)
    folder = measured["root"] / "projects"
    (folder / "beta" / "skills" / "sealed-lesson" / "SKILL.md").unlink()
    _installed(db, "plain", "a" * 64, folder / "alpha" / "skills" / "moved" / "SKILL.md")
    row, detail = await _versions("a" * 64)
    assert row["id"] == detail["id"] == LESSON and "SEALED line" in json.dumps(detail)


async def test_an_earlier_version_from_several_files_is_withheld_with_any_of_them(measured):
    """Installed from a readable project's file and from a Local only project's: either one's words are the version's."""
    db = measured["db"]
    folder = measured["root"] / "projects"
    path = folder / "beta" / "skills" / "sealed-lesson" / "SKILL.md"
    _installed(db, "agent", "a" * 64, folder / "alpha" / "skills" / "moved" / "SKILL.md")
    _installed(db, "plain", "a" * 64, path)
    path.unlink()
    row, detail = await _versions("a" * 64)
    assert {file["path"] for file in row["known_files"]} == {
        str(folder / "alpha" / "skills" / "moved" / "SKILL.md"), str(path)}
    _cloud_off(db)
    row, detail = await _versions("a" * 64)
    assert row["id"] == detail["id"] == WITHHELD_LOCAL_ONLY and not _sealed([row, detail])
    assert "moved" not in json.dumps([row, detail])


def _report_row(**facts):
    return {"id": LESSON, "name": LESSON, "version": "a" * 64, "owner_ids": [], "source_scope": None, **facts}


async def test_a_version_with_no_known_file_or_owner_carries_no_words(measured):
    """Its installed copies are gone, so a call's offer is all there is: an id and figures, for any reader."""
    db = measured["db"]
    db.execute("INSERT INTO context_manifests(id,harness,entries_json,entry_count,created_at) VALUES('old','native',?,1,'t')", (
        json.dumps([{"source_id": "dynamic:skills-index", "lessons": [{"id": LESSON, "behavioral_sha256": "a" * 64}]}]),))
    db.execute("INSERT INTO llm_usage(id,thread_id,turn_id,model,context_manifest_id,created_at) VALUES('call','plain','t','m','old',?)",
               ((datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),))
    (measured["root"] / "projects" / "beta" / "skills" / "sealed-lesson" / "SKILL.md").unlink()
    _cloud_off(db)
    row, detail = await _versions("a" * 64)
    assert row["id"] == row["name"] == LESSON and not _sealed([row, detail])
    assert (row["owner_ids"], row["source_scope"], row["known_files"], row["review_after"]) == ([], None, [], None)


def test_a_readable_lessons_reference_to_a_local_only_file_is_withheld(measured):
    """The same words may have been installed from, or read in, a Local only project before the lesson moved."""
    _cloud_off(measured["db"])
    folder = measured["root"] / "projects"
    paths = [str(folder / "beta" / "skills" / "SEALED" / "SKILL.md"), str(folder / "alpha" / "skills" / "a" / "SKILL.md")]
    answer = {"detail": _report_row(owner_ids=["plain"], references=[
        {"kind": "installed_boundary", "value": {"path": path, "name": "a", "index_line": f"- a ({path})", "message_id": "m"}}
        for path in paths] + [{"kind": "indexed", "value": {"id": LESSON, "usage_id": "u"}}])}
    out = READS["/api/measurement/lessons"](conductor_api_words._Reader("agent", {}, measured["db"]), answer)["detail"]
    assert out["id"] == LESSON and not _sealed(out) and _shape(out) == _shape(answer["detail"])
    assert out["references"][0]["value"]["message_id"] == "m"
    assert out["references"][1:] == answer["detail"]["references"][1:]


def _read_once(measured, monkeypatch, path, *, owner="plain"):
    """The plain chat's read of a file that is gone since, whose text named ``owner``; the version it held."""
    from core import lesson_report_access
    from core.lesson_files import raw_sha256, read_trial, render_trial
    from core.lesson_trials import Trial
    from tests.test_lesson_report_reads import read_call

    text = render_trial(
        lesson_id=LESSON, owner=owner, name="sealed-lesson", description="A lesson.", text="SEALED earlier statement",
        trial=Trial("hypothesis", "2030-10-01"), source_refs=[{"kind": "test", "reference": "SEALED"}])
    db, digest = measured["db"], raw_sha256(text.encode())
    read_call(db, path=str(path), thread="plain")
    db.execute("INSERT INTO guidance_loads(id,thread_id,turn_id,path,raw_sha256,git_blob_oid,delivered_sha256,byte_count,"
               "partial,created_at) VALUES('load','plain','turn',?,?,?,?,100,0,'2026-12-01')", (str(path), digest, "a" * 40, "b" * 64))
    db.commit()

    class History:
        def __call__(self, oid, sha):
            return (text.encode(), None) if sha == digest else (None, "unavailable")

        def close(self):
            pass

    monkeypatch.setattr(lesson_report_access, "recorded_blob_reader", lambda workspace: (History(), None))
    (measured["root"] / "projects" / "beta" / "skills" / "sealed-lesson" / "SKILL.md").unlink()
    return read_trial(text).behavioral_sha256


@pytest.mark.parametrize("folder, owner", [
    (".threads/sealed", "plain"),
    ("projects/alpha/.threads/sealed", "plain"),
    (".threads/sealed/box/.threads/plain", "plain"),
    (".threads/plain/box/.threads/sealed", "plain"),
    ("projects/alpha", "sealed"),
])
async def test_a_version_known_from_a_read_goes_by_its_files_chats(measured, monkeypatch, folder, owner):
    """The one record of it is a readable chat's read: the file was in a marked chat's folder, or named it as owner."""
    from infra import local_only

    version = _read_once(measured, monkeypatch, measured["root"] / folder / "skills" / "sealed-lesson" / "SKILL.md", owner=owner)
    row, detail = await _versions(version)
    assert row["id"] == detail["id"] == LESSON and row["owner_ids"] == [] and _sealed([row, detail])  # nothing is marked yet
    _mark(measured["db"])
    row, detail = await _versions(version)
    assert row["id"] == detail["id"] == WITHHELD_LOCAL_ONLY_CHAT and not _sealed([row, detail])
    with monkeypatch.context() as local_reader:
        local_reader.setattr(local_only, "_is_cloud", lambda selector, *, db: False)
        row, detail = await _versions(version)
        assert row["id"] == detail["id"] == LESSON and _sealed([row, detail])


async def test_a_version_known_from_a_read_in_a_readable_chats_folder_stays(measured, monkeypatch):
    version = _read_once(measured, monkeypatch, measured["root"] / ".threads" / "plain" / "skills" / "moved" / "SKILL.md")
    _mark(measured["db"])
    row, detail = await _versions(version)
    assert row["id"] == detail["id"] == LESSON


async def test_an_earlier_version_goes_by_who_owns_its_file_now(measured):
    """The file is in a readable project and only its text now names the marked chat; the earlier copy names nobody."""
    db, folder = measured["db"], measured["root"] / "projects"
    path = folder / "alpha" / "skills" / "moved" / "SKILL.md"
    path.parent.mkdir()
    (folder / "beta" / "skills" / "sealed-lesson" / "SKILL.md").rename(path)
    _installed(db, "plain", "a" * 64, path)
    row, detail = await _versions("a" * 64)
    assert row["owner_ids"] == [] and row["id"] == LESSON
    _mark(db)
    row, detail = await _versions("a" * 64)
    assert row["id"] == detail["id"] == WITHHELD_LOCAL_ONLY_CHAT and not _sealed([row, detail])


@pytest.mark.parametrize("reader", ["agent", "sealed"])
def test_every_file_the_lesson_report_names_goes_by_its_chats(measured, reader):
    """A readable lesson's records, a read matched to no lesson, and a file that could not be read."""
    _mark(measured["db"])
    paths = [str(measured["root"] / ".threads" / chat / "skills" / word / "SKILL.md")
             for chat, word in (("sealed", "SEALED"), ("plain", "a"))]
    read = {"thread_id": "plain", "id": None, "version": None, "kind": "guidance"}
    records = [{"path": path, "name": path} for path in paths] + [
        {"path": "/moved/SKILL.md", "name": "SEALED", "owner_id": "sealed"},
        {"path": "/moved/SKILL.md", "name": "SEALED", "recorded_source": {"owner_id": "sealed", "statement": "SEALED"}}]
    answer = {"unidentified_reads": [{**read, "path": path} for path in paths],
              "coverage": {"unavailable_sources": [{"path": path, "reason": "OSError"} for path in paths]},
              "detail": _report_row(owner_ids=["plain"], references=[{"kind": "body_read", "value": value} for value in records])}
    out = READS["/api/measurement/lessons"](conductor_api_words._Reader(reader, {}, measured["db"]), answer)
    if reader == "sealed":  # its own words
        assert out == answer
        return
    assert not _sealed(out) and _shape(out) == _shape(answer) and out["detail"]["id"] == LESSON
    for part in (out["unidentified_reads"], out["coverage"]["unavailable_sources"]):
        assert [item["path"] for item in part] == [WITHHELD_LOCAL_ONLY_CHAT, paths[1]]
    assert out["detail"]["references"][1] == answer["detail"]["references"][1]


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
