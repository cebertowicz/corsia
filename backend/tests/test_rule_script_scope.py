"""A ``run_script`` rule runs only a script registered in the rule's own scope.

The rule tool, the project move, the queue, the claim and settlement are the real ones; only
the sandboxed process is faked (``runs``). A script keeps the scope it was registered in, so a
script registered in one project and a rule written in another are a pair the rule tool refuses
and the claim skips.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import pytest
from loguru import logger

from automation import script_rule_runs, script_schedules
from automation.public import WORKSPACE_SCOPE
from events import rule_runs
from events.connectors.github_screen import install
from infra.conductor import set_project_conductor
from infra.config import WORKSPACE
from infra.database import get_db, write_transaction
from tests.event_routing_helpers import mk_thread
from tests.test_event_rules_run_script import (  # noqa: F401 - fixtures
    _START, OWNER, _emit, _explained, _outcomes, _rule, _script, _sweep, _tool, _write, runs, world,
)
from tools.automations import AutomationScheduleTool


@pytest.fixture
def projects(runs):
    _write("INSERT OR IGNORE INTO projects (id,name,path,created_at,updated_at) VALUES ('project-a','A','a','t','t')")
    _write("INSERT OR IGNORE INTO projects (id,name,path,created_at,updated_at) VALUES ('project-b','B','b','t','t')")
    return runs


def _move(to: str | None, frm: str | None = "project-a") -> None:
    """Move the owner to another project the way the chat's project setting does."""
    from api.thread_mutations import _write_project_patch

    with write_transaction(None, scope="test_move_owner") as db:
        _write_project_patch(db, OWNER, to, frm, _START.isoformat())


def _register(world, name: str, scope: str) -> str:
    """A script only rules start, registered in ``scope`` as ``automation_schedule`` stores it."""
    path = world["tmp"] / name
    path.write_text(f"# {name}\n")
    db = get_db()
    try:
        return script_schedules.create_script(
            OWNER, scope, script_path=path, script_sha256=script_schedules.file_sha256(path),
            cadence_seconds=None, series=[], timeout_seconds=30, now=_START.isoformat(), db=db).id
    finally:
        db.close()


def _create(script_id: str) -> str:
    return str(_tool(OWNER, operation="create", connector="qa", event_type="route", action="run_script",
                     script_id=script_id, match=[{"field": "code", "op": "present"}]))


def _ran(world) -> list[str]:
    return [name for name, _stdin in world["calls"]]


def _rule_scopes() -> list[str]:
    """The scope of each rule the owner has written."""
    db = get_db()
    try:
        return [row[0] for row in db.execute("SELECT scope FROM event_rules WHERE created_by=? ORDER BY id", (OWNER,))]
    finally:
        db.close()


def test_a_rule_is_refused_a_script_registered_in_another_project_and_told_the_way_on(projects):
    script = _script(projects, "moved.sh")  # registered while its owner is in project-a
    _move("project-b")
    refused = _create(script)
    assert refused == (
        f"Refused: Your script schedule {script} was registered in project:project-a, and this rule is "
        "in project:project-b; a rule runs only a script registered in its own scope. Register the "
        "script again with automation_schedule and use the new id.")
    assert _rule_scopes() == []
    _emit()
    _sweep()
    assert _ran(projects) == []


def test_the_script_registered_again_through_the_tool_runs_from_the_rule(projects):
    """The way on the refusal names: ``automation_schedule`` registers in the owner's scope now."""
    _move("project-b")
    folder = WORKSPACE / ".threads" / OWNER
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "again.sh"
    path.write_text("# again\n")
    made = json.loads(asyncio.run(AutomationScheduleTool().execute(
        _thread_id=OWNER, kind="script", script_path=str(path))))["schedule"]
    assert made["scope_id"] == "project-b"
    rule = json.loads(_create(made["id"]))
    _emit()
    _sweep()
    assert _ran(projects) == ["again.sh"] and _outcomes(rule["id"]) == [("ran", None)]


def test_a_stored_rule_whose_script_is_in_another_project_is_skipped_with_the_reason(projects):
    """A stored pair the rule tool would refuse: the rule's script is re-pointed in storage."""
    old = _script(projects, "old.sh")
    _move("project-b")
    rule = json.loads(_create(_register(projects, "new.sh", "project-b")))
    _write("UPDATE event_rules SET script_id=? WHERE id=?", old, rule["id"])
    event_id = _emit()
    _emit(code="second")
    logged: list[tuple[str, str, str]] = []
    sink = logger.add(lambda message: logged.append(
        (message.record["name"], message.record["level"].name, message.record["message"])))
    try:
        _sweep()
    finally:
        logger.remove(sink)
    assert _ran(projects) == []
    assert rule_runs.OTHER_SCOPE.startswith("its script schedule was registered in another scope; ")
    assert _outcomes(rule["id"]) == [("skipped", rule_runs.OTHER_SCOPE)] * 2
    assert _explained(event_id) == [
        ("skipped", f"rule {rule['id']} did not run {OWNER}'s script: {rule_runs.OTHER_SCOPE}")]
    assert [line for line in logged if "did not run script" in line[2]] == [(
        "automation.script_rule_runs", "WARNING",
        f"rule {rule['id']} did not run script {old}: the script was registered in project:project-a and "
        "the rule is in project:project-b; 2 waiting runs skipped")]


def test_a_rule_and_script_of_one_project_still_run_after_their_owner_moves(projects):
    """Unchanged by the scope check: both were written in project-a, and the run reads that project."""
    rule = _rule(_script(projects, "stays.sh"))
    _emit()
    _move("project-b")
    _sweep()
    assert _ran(projects) == ["stays.sh"] and _outcomes(rule["id"]) == [("ran", None)]


def test_a_workspace_rule_runs_its_workspace_script_and_refuses_a_project_s(projects):
    """Outside any project a rule's scope is ``workspace`` and a script's the automation token."""
    from_project = _script(projects, "project.sh")
    _move(None)
    assert _create(from_project).startswith(
        f"Refused: Your script schedule {from_project} was registered in project:project-a, and this rule "
        "is in workspace; ")
    rule = json.loads(_create(_register(projects, "workspace.sh", WORKSPACE_SCOPE)))
    assert _rule_scopes() == ["workspace"]
    _emit()
    _sweep()
    assert _ran(projects) == ["workspace.sh"] and _outcomes(rule["id"]) == [("ran", None)]


def test_a_project_rule_refuses_a_workspace_script(projects):
    workspace_script = _register(projects, "loose.sh", WORKSPACE_SCOPE)
    assert _create(workspace_script).startswith(
        f"Refused: Your script schedule {workspace_script} was registered in workspace, and this rule is "
        "in project:project-a; ")


def test_a_shipped_rule_set_s_rule_still_starts_its_script_under_each_conductor(isolated_db, tmp_path, monkeypatch):
    """The shipped screen stores its rules and its script for one project, whoever conducts it."""
    mk_thread("screen-owner", project_id="screen-project")
    mk_thread("screen-new-owner", project_id="screen-project")
    db = get_db()
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('screen-project','Screen','t','t')")
    db.commit()
    monkeypatch.setattr(install, "tracked_github_repositories", lambda project: ["example/repo"])
    monkeypatch.setattr(install, "owner_root", lambda owner, project, conn: tmp_path / owner)
    key = install._key("screen-project")
    now = datetime.now(timezone.utc).isoformat()

    def claimed(owner: str) -> list[tuple[str, str]]:
        db.execute("INSERT INTO event_route_decisions (at,event_id,connector,event_type,watch_event,rule_id,"
                   "thread_id,outcome,via,run_input) VALUES ('t','e','github','pr.opened','pr.opened',?,?,"
                   "'queued','rule','{}')", (key + "_opened", owner))
        db.commit()
        claims = script_rule_runs.claim(now, 2, set(), db)
        for schedule, _run in claims:  # free the script for the next claim
            db.execute("UPDATE automation_schedules SET running_since=NULL WHERE id=?", (schedule.id,))
        db.commit()
        return [(schedule.id, run.rule_id) for schedule, run in claims]

    assert set_project_conductor("screen-project", "screen-owner", db=db)
    assert claimed("screen-owner") == [(key + "_script", key + "_opened")]
    assert set_project_conductor("screen-project", "screen-new-owner", db=db)
    install.sync(db, "screen-project")
    assert claimed("screen-new-owner") == [(key + "_script", key + "_opened")]
    assert not db.execute("SELECT 1 FROM event_route_decisions WHERE outcome='skipped'").fetchone()
