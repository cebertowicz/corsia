"""A workflow step's script records the events of the workflow its file is kept in, and no one else's.

The scope's coordinator registers every step script, so the registrant is rarely the workflow's owner.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

import plans.public
from automation import public, script_runner, step_script_runs
from automation import script_schedules as store
from automation.script_sandbox import ScriptRun
from core.skill_scanning import scan_scope
from core.skills_registry import SkillResolution
from infra.database import write_transaction
from infra.measure_registry import REGISTRY, sync
from infra.schema import SCHEMA_SQL
from tests.skill_sidecar_helpers import POINTER
from tools import workflow_owners as owners_module

NOW = "2026-01-01T12:00:00+00:00"
LEAD, GATE, OTHER = "agent-lead", "agent-gate", "agent-other"
STEPS = "workflow:\n  steps:\n    - {id: review, title: Review it, required: true, check: reviewed}\n"
VERDICT = {"verdict": {"result": "pass", "findings": "the totals are right", "version": "v1"}}


def measures(namespace: str, workflow: str | None = None) -> str:
    return (
        f"schema: corsia.measures/1\nnamespace: {namespace}\n" + (f"workflow: {workflow}\n" if workflow else "")
        + f"events:\n  {namespace}.done:\n    attributes: {{item: id}}\n    dedupe: [item]\n"
    )


class World:
    """A lead that registers step scripts, and two agents with a workflow of their own."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.monkeypatch = root, monkeypatch
        REGISTRY.reset()
        self.db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA_SQL)
        for thread in (LEAD, GATE, OTHER):
            self.db.execute("INSERT INTO threads (id,user_id,created_at,updated_at) VALUES (?,'user','t','t')", (thread,))
        monkeypatch.setattr(owners_module, "resolve_effective_skills", self._skills)
        monkeypatch.setattr(owners_module, "_workflow_version", lambda skill: f"{skill.name}-v1")
        monkeypatch.setattr("infra.conductor.get_scope_coordinator", lambda scope, db=None: LEAD)
        monkeypatch.setattr(public, "get_scope_coordinator", lambda scope, db=None: LEAD)
        monkeypatch.setattr(public, "_wake_sweep", lambda items: None)
        self.settled: list[dict] = []
        monkeypatch.setattr(plans.public, "settle_step_from_script", lambda conn, **kw: self.settled.append(kw))
        monkeypatch.setattr(plans.public, "thread_paused_since", lambda conn, thread: None)
        monkeypatch.setattr(script_runner, "get_db", lambda: _Shared(self.db))
        script_runner._in_flight.clear()
        script_runner._holds.clear()
        self.gate = self.workflow(GATE, "gate-review", "gate")
        self.other = self.workflow(OTHER, "other-review", "other")
        text = measures("lead")
        sync(self.db, owner_thread_id=LEAD, path=str(root / ".threads" / LEAD / "measures.yaml"), text=text, workflows={})

    def _skills(self, *, thread_id, **_):
        own = scan_scope(self.root / ".threads" / thread_id, "thread", thread_id)
        return SkillResolution([*own, *scan_scope(self.root, "workspace", "__workspace__")], [], [])

    def workflow(self, agent: str, name: str, namespace: str) -> Path:
        folder = self.root / ".threads" / agent / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: A workflow.\n{POINTER}---\n# {name}\n")
        (folder / "corsia.yaml").write_text(STEPS)
        text = measures(namespace, name)
        (folder / "measures.yaml").write_text(text)
        sync(self.db, owner_thread_id=agent, path=str(folder / "measures.yaml"), text=text,
             workflows=owners_module.thread_workflow_owners(agent, self.db))
        return folder

    def shared(self, owner: str | None) -> Path:
        """A workflow in the shared skills folder, with ``owner`` in its owner key."""
        folder = self.root / "skills" / "shared-review"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: shared-review\ndescription: A workflow.\n{POINTER}---\n# shared-review\n")
        (folder / "corsia.yaml").write_text(STEPS + (f"  owner: {owner}\n" if owner else ""))
        return folder

    def place(self, thread: str, user: str, project: str | None) -> None:
        self.db.execute("UPDATE threads SET user_id=?, project_id=? WHERE id=?", (user, project, thread))

    async def step(self, folder: Path, *events: str | dict, project: str | None = None) -> None:
        """The lead registers a script kept in ``folder``; one step run of it prints a record per event.

        A dict is printed as the measure itself, so a test can print a malformed one.
        """
        async def run(*args, **kwargs):
            lines = [{"measure": event if isinstance(event, dict) else {"event.name": event, "attributes": {"item": "i1"}}}
                     for event in events]
            return ScriptRun(0, "\n".join(json.dumps(line) for line in [*lines, VERDICT]).encode(), b"", False)

        async def call(owned, fn, *args, **kwargs):
            return fn(*args, **kwargs)

        self.monkeypatch.setattr(script_runner, "run_script", run)
        self.monkeypatch.setattr(script_runner, "run_in_db_unless_owned", call)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "settle.py"
        path.write_text("pass")
        store.create_script(LEAD, project or "__workspace__", script_path=path, script_sha256=store.file_sha256(path),
                            cadence_seconds=None, series=[], timeout_seconds=5, now=NOW, db=self.db, settle_name="post")
        with write_transaction(self.db, scope="test") as conn:
            public.start_step_script(conn, settle_name="post", project_id=project, node_id="n", attempt_id="a1", stdin=b"")
        [(schedule, step_run)] = step_script_runs.claim(NOW, 1, set(), self.db)
        await script_runner.run_claimed(schedule, NOW, db=self.db, step_run=step_run)

    def rows(self) -> list[tuple]:
        return [
            (row["event_name"], row["agent_thread_id"], json.loads(row["attributes"]).get("workflow_ref"),
             json.loads(row["attributes"]).get("workflow_version"))
            for row in self.db.execute("SELECT event_name,agent_thread_id,attributes FROM outcome_events ORDER BY id")
        ]

    def last_measures(self) -> str:
        return self.db.execute("SELECT last_measures FROM automation_schedules").fetchone()[0]

    def refused(self) -> list[tuple]:
        return [tuple(row) for row in self.db.execute(
            "SELECT counter,agent_thread_id,n FROM outcome_event_counters WHERE counter='namespace_not_owned'")]


class _Shared:
    """The test's one connection, handed to code that closes what it opens."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def __getattr__(self, name: str):
        return getattr(self._db, name)

    def close(self) -> None:
        pass


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    made = World(tmp_path, monkeypatch)
    yield made
    made.db.close()
    REGISTRY.reset()


@pytest.mark.asyncio
async def test_a_step_script_records_its_workflows_events_for_the_workflows_owner(world: World) -> None:
    await world.step(world.gate / "scripts", "gate.done")
    assert world.rows() == [("gate.done", GATE, "gate-review", "gate-review-v1")]
    assert world.settled[0]["verdict"] == "pass"


@pytest.mark.asyncio
async def test_a_step_script_cannot_record_another_agents_event_or_its_registrants(world: World) -> None:
    await world.step(world.gate, "other.done", "lead.done")
    assert world.rows() == []
    assert world.refused() == [("namespace_not_owned", GATE, 2)]
    assert world.settled[0]["verdict"] == "pass"  # a refused record never costs the step its verdict


@pytest.mark.asyncio
@pytest.mark.parametrize("good", [(), ("gate.done",)])
async def test_a_step_scripts_malformed_lines_are_refused_as_the_workflows_owners(world: World, good: tuple) -> None:
    await world.step(world.gate, {"event.name": "gate.done", "attributes": [1]}, *good)
    assert [tuple(row) for row in world.db.execute(
        "SELECT agent_thread_id,event_name,n FROM outcome_event_counters WHERE counter='record_refused'",
    )] == [(GATE, "gate.done", 1)]
    assert set(REGISTRY.refusals) == {GATE}


@pytest.mark.asyncio
async def test_the_registrants_status_line_names_whose_measure_status_holds_the_refusals(world: World) -> None:
    await world.step(world.gate, "gate.done", "other.done")
    assert world.last_measures() == f"measures: 1 recorded, 1 refused (measure_status of agent {GATE})"


@pytest.mark.asyncio
async def test_a_failed_workflow_lookup_of_any_kind_never_costs_the_step_its_verdict(world: World) -> None:
    def broken(*_args):
        raise KeyError("a kind of failure nobody listed")

    world.monkeypatch.setattr(owners_module, "script_workflow_stamp", broken)
    await world.step(world.gate, "lead.done", "gate.done")
    assert world.rows() == [("lead.done", LEAD, None, None)]
    assert world.settled[0]["verdict"] == "pass"


@pytest.mark.asyncio
async def test_a_step_script_kept_in_no_workflow_records_as_its_registrant(world: World) -> None:
    await world.step(world.root / ".threads" / LEAD / "scripts", "lead.done", "gate.done")
    assert world.rows() == [("lead.done", LEAD, None, None)]
    assert world.refused() == [("namespace_not_owned", LEAD, 1)]
    assert world.last_measures() == "measures: 1 recorded, 1 refused (measure_status)"


@pytest.mark.asyncio
@pytest.mark.parametrize("owner,recorder,ref", [(GATE, GATE, "shared-review"), (None, LEAD, None)])
async def test_a_step_script_in_a_shared_workflow_records_for_the_owner_that_workflow_names(
    world: World, owner: str | None, recorder: str, ref: str | None,
) -> None:
    await world.step(world.shared(owner), "gate.done", "lead.done")
    assert world.rows() == [("gate.done" if owner else "lead.done", recorder, ref, f"{ref}-v1" if ref else None)]
    assert world.refused() == [("namespace_not_owned", recorder, 1)]


@pytest.mark.asyncio
async def test_an_owner_in_the_schedules_own_project_records(world: World) -> None:
    for thread in (LEAD, GATE):
        world.place(thread, "user", "p1")
    await world.step(world.shared(GATE), "gate.done", project="p1")
    assert world.rows() == [("gate.done", GATE, "shared-review", "shared-review-v1")]
    assert world.db.execute("SELECT project_id FROM outcome_events").fetchone()[0] == "p1"


@pytest.mark.asyncio
@pytest.mark.parametrize("user,owner_project,project", [
    pytest.param("user", "p2", "p1", id="another project"),
    pytest.param("someone-else", "p1", "p1", id="another user in the project"),
    pytest.param("someone-else", None, None, id="another user in the workspace"),
    pytest.param("user", None, "p1", id="a workspace agent, for a project's step"),
    pytest.param("user", "p1", None, id="a project's agent, for a workspace step"),
])
async def test_an_owner_key_naming_an_agent_outside_the_schedules_scope_puts_nothing_on_that_agent(
    world: World, user: str, owner_project: str | None, project: str | None,
) -> None:
    world.place(LEAD, "user", project)
    world.place(OTHER, user, owner_project)
    await world.step(world.shared(OTHER), "other.done", "nobody.done", "lead.done", project=project)
    assert world.rows() == [("lead.done", LEAD, None, None)]
    counted = world.db.execute("SELECT DISTINCT agent_thread_id FROM outcome_event_counters").fetchall()
    assert [row[0] for row in counted] == [LEAD]
    assert set(REGISTRY.refusals) == {LEAD}
    assert world.settled[0]["verdict"] == "pass"


@pytest.mark.asyncio
async def test_an_owner_key_naming_no_thread_records_as_the_registrant(world: World) -> None:
    await world.step(world.shared("agent-gone"), "lead.done")
    assert world.rows() == [("lead.done", LEAD, None, None)]


@pytest.mark.asyncio
async def test_a_file_beside_a_workflow_but_outside_its_folder_gains_nothing(world: World) -> None:
    await world.step(world.gate.parent / "gate-review-extra", "gate.done")
    assert world.rows() == []
    assert world.refused() == [("namespace_not_owned", LEAD, 1)]


@pytest.mark.asyncio
async def test_a_file_inside_two_agents_folders_gains_nothing(world: World) -> None:
    await world.step(world.gate / ".threads" / OTHER / "scripts", "gate.done")
    assert world.rows() == []
    assert world.refused() == [("namespace_not_owned", LEAD, 1)]
