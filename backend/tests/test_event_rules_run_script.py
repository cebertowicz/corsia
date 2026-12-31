"""``run_script`` rules: a matching event runs its writer's script once, through the real
intake, evaluation, script runner and settlement. Only the sandboxed process is faked."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from automation import script_runner, script_schedules
from automation.script_sandbox import ScriptRun
from infra.database import get_db
from infra.measure_registry import REGISTRY, sync
from tests.event_routing_helpers import mk_thread
from tests.test_script_github_channel import spawned  # noqa: F401 - real sandbox path, process faked
from tools.event_rules import EventRulesTool

OWNER, OTHER = "run-owner", "run-other"
_START = datetime(2026, 1, 1, tzinfo=timezone.utc)

_DECLARATIONS = """schema: corsia.measures/1
namespace: qa
events:
  qa.route:
    attributes: {code: id}
    dedupe: [code]
    use: route
  qa.two:
    attributes: {code: id}
    dedupe: [code]
    use: route
  qa.three:
    attributes: {code: id}
    dedupe: [code]
    use: route
  qa.forged:
    attributes: {code: id, repo: id}
    dedupe: [code]
    use: route
"""


@pytest.fixture
def world(isolated_db, tmp_path: Path, monkeypatch):
    REGISTRY.reset()
    script_runner._in_flight.clear()
    mk_thread(OWNER, project_id="project-a")
    mk_thread(OTHER, project_id="project-a")
    folder = tmp_path / ".threads" / OWNER
    folder.mkdir(parents=True)
    path = folder / "measures.yaml"
    path.write_text(_DECLARATIONS)
    db = get_db()
    sync(db, owner_thread_id=OWNER, path=str(path), text=_DECLARATIONS)
    db.commit()
    db.close()
    driven: list[str] = []

    async def drive_owner(thread_id):
        driven.append(thread_id)

    monkeypatch.setattr(script_runner, "_drive_owner", drive_owner)
    return {"tmp": tmp_path, "driven": driven, "outputs": {}, "calls": [], "traces": []}


@pytest.fixture
def runs(world, monkeypatch):
    """The sandboxed process: each script's stdout by file name, and every call's stdin."""

    async def fake(thread_id, project_id, path, *, run_id, timeout_seconds, stdin=None, trace=(), rule_id=None,
                   github_repo=None):
        world["calls"].append((path.name, json.loads(stdin) if stdin is not None else None))
        world["traces"].append(trace)
        return world["outputs"].get(path.name, ScriptRun(0, b"", b"", False))

    monkeypatch.setattr(script_runner, "run_script", fake)
    return world


def _tool(thread: str, **kwargs) -> str:
    return asyncio.run(EventRulesTool().execute(_thread_id=thread, **kwargs))


def _script(world, name: str, owner: str = OWNER, cadence: int | None = None) -> str:
    """A script schedule; with no cadence only rules start it."""
    path = world["tmp"] / name
    path.write_text(f"# {name}\n")
    db = get_db()
    try:
        return script_schedules.create_script(
            owner, "project-a", script_path=path, script_sha256=script_schedules.file_sha256(path),
            cadence_seconds=cadence, series=[], timeout_seconds=30, now=_START.isoformat(), db=db,
        ).id
    finally:
        db.close()


def _rule(script_id: str, event_type: str = "route", owner: str = OWNER, **kwargs) -> dict:
    return json.loads(_tool(owner, operation="create", connector="qa", event_type=event_type,
                            action="run_script", script_id=script_id,
                            match=[{"field": "code", "op": "present"}], **kwargs))


def _emit(event_type: str = "qa.route", code: str = "ok") -> str:
    return json.loads(_tool(OWNER, operation="emit", event_type=event_type, facts={"code": code}))["event_id"]


def _emits(*lines: tuple[str, str]) -> ScriptRun:
    out = "".join(json.dumps({"event": {"type": t, "facts": {"code": c}}}) + "\n" for t, c in lines)
    return ScriptRun(0, out.encode(), b"", False)


def _sweep(at: datetime | None = None) -> None:
    """Sweep until no run starts, settling each sweep's runs before the next."""

    async def go():
        now = (at or datetime.now(timezone.utc)).isoformat()
        while await script_runner.drive(now):
            await asyncio.gather(*script_runner._in_flight.values())

    asyncio.run(go())


def _outcomes(rule_id: str) -> list[tuple]:
    db = get_db()
    try:
        return [tuple(row) for row in db.execute(
            "SELECT outcome, reason FROM event_route_decisions WHERE rule_id=? ORDER BY id", (rule_id,))]
    finally:
        db.close()


def _explained(event_id: str) -> list[tuple[str, str]]:
    decisions = json.loads(_tool(OWNER, operation="explain", event_id=event_id))["decisions"]
    return [(d["outcome"], d["explanation"]) for d in decisions]


# 1, 3, 4 -- one run with the event's facts, shown by explain and counted by list.
def test_a_matching_rule_runs_the_script_once_with_the_event_and_explain_and_list_show_it(runs):
    rule = _rule(_script(runs, "once.sh"))
    event_id = _emit(code="ok")
    _sweep()
    _sweep()  # nothing is left to run

    assert runs["calls"] == [("once.sh", {"type": "qa.route", "id": event_id, "rule_id": rule["id"],
                                           "facts": {"code": "ok"}, "origin": "agent"})]
    assert _outcomes(rule["id"]) == [("ran", None)]
    explained = json.loads(_tool(OWNER, operation="explain", event_id=event_id))["decisions"]
    assert [(d["outcome"], d["explanation"]) for d in explained] == [
        ("ran", f"rule {rule['id']} ran {OWNER}'s script with it")]
    [listed] = json.loads(_tool(OWNER, operation="list"))["rules"]
    assert (listed["script_id"], listed["starts_24h"], listed["wakes_24h"]) == (rule["script_id"], 1, 0)
    assert listed["last_fired"] is not None


# 2 -- the run's event lines go through the intake.
def test_the_runs_event_lines_are_admitted(runs):
    _rule(_script(runs, "emits.sh"))
    runs["outputs"]["emits.sh"] = _emits(("qa.two", "a"), ("qa.three", "b"))
    _emit()
    _sweep()
    db = get_db()
    try:
        admitted = [tuple(row) for row in db.execute(
            "SELECT event_type, outcome FROM event_intake_records WHERE producer LIKE 'script:%' ORDER BY id")]
    finally:
        db.close()
    assert admitted == [("qa.two", "accepted"), ("qa.three", "accepted")]


# 5 -- a paused owner's run is skipped and never starts.
def test_a_paused_owner_gives_skipped_owner_paused_and_no_run(runs, monkeypatch):
    rule = _rule(_script(runs, "paused.sh"))
    _emit()
    monkeypatch.setattr("plans.public.thread_paused_since",
                        lambda _db, thread: "2026-01-01T00:00:00+00:00" if thread == OWNER else None)
    _sweep()
    assert runs["calls"] == [] and _outcomes(rule["id"]) == [("skipped", "owner paused")]


# 6 -- a script that emits what its own rule matches runs once, then the loop guard holds.
def test_a_self_loop_runs_once_then_records_skipped_loop(runs):
    rule = _rule(_script(runs, "loop.sh"))
    runs["outputs"]["loop.sh"] = _emits(("qa.route", "again"))
    _emit()
    _sweep()
    assert [name for name, _ in runs["calls"]] == ["loop.sh"]
    assert _outcomes(rule["id"]) == [("ran", None), ("skipped", "loop")]


# 7 -- distinct rules chain freely.
def test_a_chain_of_three_distinct_rules_all_run(runs):
    first = _rule(_script(runs, "one.sh"))
    second = _rule(_script(runs, "two.sh"), event_type="two")
    third = _rule(_script(runs, "three.sh"), event_type="three")
    runs["outputs"]["one.sh"] = _emits(("qa.two", "x"))
    runs["outputs"]["two.sh"] = _emits(("qa.three", "y"))
    _emit()
    _sweep()
    assert [(name, event["type"]) for name, event in runs["calls"]] == [
        ("one.sh", "qa.route"), ("two.sh", "qa.two"), ("three.sh", "qa.three")]
    assert [_outcomes(rule["id"]) for rule in (first, second, third)] == [[("ran", None)]] * 3


# 8 -- a failed run reaches its owner the way a failed scheduled run does.
def test_a_failed_run_reports_to_its_owner_through_the_existing_failure_path(runs):
    script_id = _script(runs, "fails.sh")
    rule = _rule(script_id)
    runs["outputs"]["fails.sh"] = ScriptRun(3, b"", b"boom", False)
    _emit()
    _sweep()
    db = get_db()
    try:
        row = db.execute("SELECT last_status, last_error, running_since, next_run_at FROM automation_schedules "
                         "WHERE id=?", (script_id,)).fetchone()
    finally:
        db.close()
    [(outcome, reason)] = _outcomes(rule["id"])
    assert outcome == "failed" and reason == row["last_error"] and "boom" in reason
    assert (row["last_status"], row["running_since"]) == ("error", None)
    assert runs["driven"] == [OWNER]


# A script with no cadence runs only from rules; a cadence script with a rule runs both ways.
def test_a_rules_only_script_never_runs_on_the_sweep_and_a_cadence_script_runs_both_ways(runs):
    from automation.schedules import get
    from tools.automations import _listed

    rules_only = _script(runs, "events-only.sh")
    both = _script(runs, "both.sh", cadence=86400)
    _rule(rules_only)
    _rule(both)
    for day in range(8):  # eight simulated days of hourly sweeps
        for hour in range(24):
            _sweep(_START + timedelta(days=day, hours=hour))
    assert [name for name, _ in runs["calls"]] == ["both.sh"] * 8
    assert all(stdin is None for _, stdin in runs["calls"])
    db = get_db()
    try:
        row = db.execute("SELECT runs, last_status, next_run_at FROM automation_schedules WHERE id=?",
                         (rules_only,)).fetchone()
        [listed] = _listed(OWNER, "project-a", [get(rules_only, db=db)])
    finally:
        db.close()
    assert (row["runs"], row["last_status"]) == (0, None)  # never ran, so never reported no data
    assert listed["next_run_at"] is None and listed["runs_from"].startswith("event rules only")

    runs["calls"].clear()
    event_id = _emit()
    _sweep(_START + timedelta(days=8, minutes=30))  # day 8's slot is due as well
    assert sorted((name, stdin["id"] if stdin else "") for name, stdin in runs["calls"]) == [
        ("both.sh", ""), ("both.sh", event_id), ("events-only.sh", event_id)]


# 9 -- create refuses what a run_script rule can't run.
def test_create_refuses_an_unknown_or_foreign_script_and_other_actions_fields(runs):
    foreign = _script(runs, "theirs.sh", owner=OTHER)
    mine = _script(runs, "mine.sh")

    def create(**kwargs) -> str:
        return _tool(OWNER, operation="create", connector="qa", event_type="route", action="run_script",
                     **kwargs)

    assert create(script_id="no-such-script").startswith("Refused: no-such-script isn't one of your")
    assert create(script_id=foreign).startswith(f"Refused: {foreign} isn't one of your")
    for extra in ({"to": "self"}, {"mode": "wake"}, {"note": "do it"}):
        assert create(script_id=mine, **extra).startswith("Refused: A run_script rule takes no")
    assert _tool(OWNER, operation="create", connector="qa", event_type="route",
                 script_id=mine).startswith("Refused: script_id goes only with action run_script")
    assert json.loads(_tool(OWNER, operation="list"))["rules"] == []


# 11 -- the writer's own drop stops its run.
def test_a_drop_rule_stops_a_run_script_rule(runs):
    rule = _rule(_script(runs, "dropped.sh"))
    drop = json.loads(_tool(OWNER, operation="create", connector="qa", event_type="route", action="drop"))
    _emit()
    _sweep()
    assert runs["calls"] == []
    assert _outcomes(rule["id"]) == [("dropped", f"dropped by rule {drop['id']}")]


# The guards around a run: the loop guard through the CLI (A), the bounded queue (B), one run
# of a script at a time (C), no stored next run for a rules-only script (D) and truthful skips (E).

def _cli_emit(capsys, monkeypatch, trace: str | None, code: str = "cli") -> tuple[int, str]:
    import cli as corsia_cli

    if trace is not None:
        monkeypatch.setenv("CORSIA_EVENT_TRACE", trace)
    try:
        rc = corsia_cli.main(["event", "emit", "qa.route", "--facts", json.dumps({"code": code}),
                              "--as-session", OWNER])
    except SystemExit as exc:
        rc = exc.code
    return rc, capsys.readouterr().err


def _write(sql: str, *args) -> None:
    db = get_db()
    try:
        db.execute(sql, args)
        db.commit()
    finally:
        db.close()


def test_a_rule_run_hands_its_chain_to_the_script_and_a_cli_emit_with_it_is_skipped_loop(
        runs, capsys, monkeypatch):
    from events.trace_env import encode

    rule = _rule(_script(runs, "cli-loop.sh"))
    _emit()
    _sweep()
    assert runs["traces"] == [(rule["id"],)]  # the runner passes the run's chain to the sandbox
    rc, err = _cli_emit(capsys, monkeypatch, encode(runs["traces"][0]))
    _sweep()
    assert (rc, err) == (0, "")
    assert len(runs["calls"]) == 1 and _outcomes(rule["id"]) == [("ran", None), ("skipped", "loop")]


@pytest.mark.parametrize("raw", ['{"not": "a list"}', "[1]", json.dumps([""]), "not json"])
def test_a_malformed_chain_is_a_usage_error_and_nothing_is_admitted(runs, capsys, monkeypatch, raw):
    rule = _rule(_script(runs, "bad-trace.sh"))
    rc, err = _cli_emit(capsys, monkeypatch, raw)
    assert rc == 2 and err.count("\n") == 1
    assert err.startswith("error: usage: CORSIA_EVENT_TRACE must be a JSON list")
    assert _outcomes(rule["id"]) == []


def test_a_long_chain_of_long_rule_ids_parses():
    """A real chain names each rule once and rule ids have no length limit, so neither is capped."""
    from events.trace_env import encode, parse

    chain = tuple(f"rule_{index}_" + "x" * 80 for index in range(150))
    assert parse(encode(chain)) == chain


def test_the_sandbox_sets_the_chain_only_for_a_rule_run_and_never_inherits_one(monkeypatch, tmp_path):
    from automation import script_clients, script_sandbox
    from host_access.processes import ForegroundProcessResult

    envs: list[dict] = []

    async def nothing(*_a, **_k):
        return None

    async def cwd(*_a, **_k):
        return str(tmp_path), None

    async def prepare(*_a):
        (tmp_path / "profile").write_text("")
        return tmp_path / "profile", ["true"]

    async def spawn(_argv, **kwargs):
        envs.append(kwargs["env"])
        return ForegroundProcessResult(None, b"", b"", 0)

    monkeypatch.setenv("CORSIA_EVENT_TRACE", '["inherited"]')
    monkeypatch.setattr(script_sandbox, "_checked_environment", nothing)
    monkeypatch.setattr(script_sandbox, "load_shell_repo_policies", lambda *_a: ([], []))
    monkeypatch.setattr(script_sandbox, "_resolve_execution_cwd", cwd)
    monkeypatch.setattr(script_sandbox, "execution_envelope_for_consumed_action", lambda *_a, **_k: None)
    monkeypatch.setattr(script_sandbox, "prepare_execution_envelope", prepare)
    monkeypatch.setattr(script_sandbox, "corsia_temp_root_for_bind", lambda _thread: tmp_path)
    monkeypatch.setattr(script_clients, "corsia_temp_root_for_bind", lambda _thread: tmp_path)
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def channel(*_args):
        yield tmp_path / "socket"

    monkeypatch.setattr(script_clients, "github_channel", channel)
    monkeypatch.setattr(script_sandbox.PROCESS_OWNER, "spawn", spawn)
    script = tmp_path / "s.sh"
    for kwargs in ({}, {"stdin": b"{}", "trace": ("rule_a", "rule_b")}):
        asyncio.run(script_sandbox.run_script(OWNER, None, script, run_id="r", timeout_seconds=5, **kwargs))
    assert [env.get("CORSIA_EVENT_TRACE") for env in envs] == [None, '["rule_a", "rule_b"]']


@pytest.mark.parametrize("stored, repo", [
    (None, None),  # the agent's own qa event names no repository
    ({"type": "github.pr.opened", "origin": "connector", "facts": {"repo": "o/r", "pr_number": 1}}, "o/r"),
    # A worker result's repo is its claimed event's; the model's result text never names the scope.
    ({"type": "worker.result", "origin": "platform",
      "facts": {"repo": "o/r", "result": json.dumps({"repo": "x/y"})}}, "o/r"),
    ({"type": "worker.result", "origin": "platform", "facts": {"result": json.dumps({"repo": "x/y"})}}, None),
    ({"type": "github.pr.opened", "origin": "connector", "facts": {"repo": "o/r/../x"}}, None),
    # An emitter's repo binds only when the owner's project registers it (tests below).
    ({"type": "qa.forged", "origin": "emitter", "facts": {"repo": "o/r"}}, "o/r"),
    ({"type": "qa.forged", "origin": "agent", "facts": {"repo": "o/r"}}, None),
])
def test_a_rule_run_reads_github_only_for_the_repository_its_stored_event_names(
        world, spawned, monkeypatch, stored, repo):
    from dataclasses import replace
    from events import connectors, rule_runs

    manifest = connectors.get_manifest("github")
    monkeypatch.setitem(connectors._REGISTRY, "github", replace(
        manifest, project_repositories=lambda _project: frozenset({"o/r"})))
    rule = _rule(_script(world, "bound.sh"))
    _emit()
    if stored is not None:
        real = rule_runs.start

        def start(db, decision_id):
            run_input = real(db, decision_id)
            run_input["event"].update(stored)
            return run_input

        monkeypatch.setattr(rule_runs, "start", start)
    _sweep()
    assert _outcomes(rule["id"]) == [("ran", None)]
    assert spawned["channels"] == ([(rule["id"], repo)] if repo else [])
    assert len(spawned["commands"]) == 1
    assert bool(spawned["envs"][0].get("CORSIA_SCRIPT_GITHUB_SOCKET")) is (repo is not None)


@pytest.mark.parametrize("repositories", [None, frozenset({"other/repo"})])
def test_unregistered_event_repository_starts_without_channel(world, spawned, monkeypatch, repositories):
    from dataclasses import replace
    from events import connectors, rule_runs

    manifest = connectors.get_manifest("github")
    monkeypatch.setitem(connectors._REGISTRY, "github", replace(
        manifest, project_repositories=lambda _project: repositories))
    rule = _rule(_script(world, "unbound.sh"))
    _emit()
    real = rule_runs.start

    def start(db, decision_id):
        run_input = real(db, decision_id)
        run_input["event"].update({"type": "github.pr.opened", "origin": "connector", "facts": {"repo": "o/r"}})
        return run_input

    monkeypatch.setattr(rule_runs, "start", start)
    _sweep()
    assert _outcomes(rule["id"]) == [("ran", None)]
    assert spawned["channels"] == []
    assert len(spawned["commands"]) == 1
    assert not spawned["envs"][0].get("CORSIA_SCRIPT_GITHUB_SOCKET")


def test_a_script_cannot_open_a_channel_for_an_unregistered_repository_its_own_event_names(world, monkeypatch):
    """Script A emits an event naming a repository the run's project does not register; rule B
    runs a script on it. Neither run gets a channel. (A registered one does: see the test
    below for an emitter event naming a registered repository.)"""
    from contextlib import asynccontextmanager

    from automation import script_clients, script_sandbox
    from host_access.processes import ForegroundProcessResult

    channels, commands, envs = [], [], []
    forged = json.dumps({"event": {"type": "qa.forged", "facts": {"code": "f", "repo": "other/private"}}})

    async def nothing(*_a, **_k):
        return None

    async def cwd(*_a, **_k):
        return str(world["tmp"]), None

    async def prepare(command, *_a):
        commands.append(command)
        return None, ["true"]

    async def spawn(_argv, **kwargs):
        envs.append(kwargs["env"])
        stdout = forged.encode() + b"\n" if "forger.sh" in commands[-1] else b""
        return ForegroundProcessResult(None, stdout, b"", 0)

    @asynccontextmanager
    async def github_channel(*args, **kwargs):
        channels.append((args, kwargs))
        yield world["tmp"] / "socket"

    monkeypatch.setattr(script_sandbox, "_checked_environment", nothing)
    monkeypatch.setattr(script_sandbox, "load_shell_repo_policies", lambda *_a: ([], []))
    monkeypatch.setattr(script_sandbox, "_resolve_execution_cwd", cwd)
    monkeypatch.setattr(script_sandbox, "execution_envelope_for_consumed_action", lambda *_a, **_k: None)
    monkeypatch.setattr(script_sandbox, "prepare_execution_envelope", prepare)
    monkeypatch.setattr(script_sandbox, "corsia_temp_root_for_bind", lambda _thread: world["tmp"])
    monkeypatch.setattr(script_clients, "corsia_temp_root_for_bind", lambda _thread: world["tmp"])
    monkeypatch.setattr(script_clients, "github_channel", github_channel)
    monkeypatch.setattr(script_sandbox.PROCESS_OWNER, "spawn", spawn)
    first = _rule(_script(world, "forger.sh"))
    second = _rule(_script(world, "reader.sh"), event_type="forged")
    _emit()
    _sweep()
    assert _outcomes(first["id"]) == [("ran", None)] and _outcomes(second["id"]) == [("ran", None)]
    assert ["reader.sh" in command for command in commands] == [False, True]
    assert channels == []
    assert all("CORSIA_SCRIPT_GITHUB_SOCKET" not in env for env in envs)


def _emitter_run(world, monkeypatch, repo, *, registered, before_sweep=None):
    """One rule run whose stored emitter event names ``repo``. ``registered`` maps project to
    repositories and is read at the claim, so a test may change it or the owner first."""
    from dataclasses import replace
    from events import connectors, rule_runs

    manifest = connectors.get_manifest("github")
    monkeypatch.setitem(connectors._REGISTRY, "github", replace(
        manifest, project_repositories=lambda project: frozenset(registered.get(project, ()))))
    rule = _rule(_script(world, "emitted.sh"))
    _emit()
    real = rule_runs.start

    def start(db, decision_id):
        run_input = real(db, decision_id)
        run_input["event"].update({"type": "qa.forged", "origin": "emitter", "facts": {"repo": repo}})
        return run_input

    monkeypatch.setattr(rule_runs, "start", start)
    if before_sweep:
        before_sweep()
    _sweep()
    assert _outcomes(rule["id"]) == [("ran", None)]
    return rule


@pytest.mark.parametrize("repo", ["o/unregistered", "x/y", "fork-owner/r"])
def test_an_emitter_event_naming_an_unregistered_repository_opens_no_channel(world, spawned, monkeypatch, repo):
    """Not registered in the owner's project; registered only in another project (x/y);
    a fork's head repository."""
    _emitter_run(world, monkeypatch, repo, registered={"project-a": {"o/r"}, "project-b": {"x/y"}})
    assert spawned["channels"] == []
    assert not spawned["envs"][0].get("CORSIA_SCRIPT_GITHUB_SOCKET")


def test_an_emitter_event_naming_a_registered_repository_opens_a_channel_limited_to_it(
        world, spawned, monkeypatch):
    from automation import script_github_channel as channel
    from connections.github_broker import GithubReadRefused

    rule = _emitter_run(world, monkeypatch, "o/r", registered={"project-a": {"o/r"}})
    assert spawned["channels"] == [(rule["id"], "o/r")]
    assert spawned["envs"][0].get("CORSIA_SCRIPT_GITHUB_SOCKET")
    channel._bound_request(["repos/o/r/pulls/1"], "o/r")
    with pytest.raises(GithubReadRefused):
        channel._bound_request(["repos/o/other/pulls/1"], "o/r")


def test_a_workspace_scoped_script_binds_nothing(world, spawned, monkeypatch):
    """A workspace owner's script has no project; the resolver is never asked, even one
    that would answer for the workspace scope."""
    def to_workspace():
        _write("UPDATE threads SET project_id=NULL WHERE id=?", OWNER)
        _write("UPDATE automation_schedules SET scope_id='__workspace__'")
        _write("UPDATE event_rules SET scope='workspace'")  # a rule runs only a script of its own scope

    _emitter_run(world, monkeypatch, "o/r", before_sweep=to_workspace,
                 registered={"project-a": {"o/r"}, "__workspace__": {"o/r"}, None: {"o/r"}})
    assert spawned["channels"] == []


def test_removing_the_repository_before_the_claim_leaves_no_channel(world, spawned, monkeypatch):
    registered = {"project-a": {"o/r"}}
    _emitter_run(world, monkeypatch, "o/r", registered=registered, before_sweep=registered.clear)
    assert spawned["channels"] == []


@pytest.mark.parametrize("registered_in, bound", [("project-a", "o/r"), ("project-b", None)])
def test_an_owner_that_moved_projects_keeps_its_script_s_project_for_every_part_of_the_run(
        world, monkeypatch, registered_in, bound):
    """The binding, the stdin context and the staging root all read the script's project, the
    one the sandbox's repository policies and staging cleanup read; the owner's later move to
    another project changes none of them."""
    from dataclasses import replace
    from automation import schedules, script_rule_runs, worker_inputs
    from automation.script_rule_runs import RuleRun
    from events import connectors

    manifest = connectors.get_manifest("github")
    monkeypatch.setitem(connectors._REGISTRY, "github", replace(
        manifest, project_repositories=lambda project: frozenset({"o/r"} if project == registered_in else ())))
    roots: list[str | None] = []

    def owner_root(owner, project_id, _db):
        roots.append(project_id)
        return world["tmp"] / str(project_id)

    monkeypatch.setattr(worker_inputs, "owner_root", owner_root)
    script_id = _script(world, "producer.sh")
    _write("UPDATE threads SET project_id='project-b' WHERE id=?", OWNER)
    db = get_db()
    try:
        schedule = replace(schedules.get(script_id, db=db), payload={"event_type": "qa.route"})
    finally:
        db.close()
    assert schedule.scope_id == "project-a"
    stdin, repository = script_rule_runs.execution_input(
        schedule, RuleRun(1, "rule", json.dumps({"id": "e"}).encode(), (), github_repo="o/r"))
    context = json.loads(stdin)["context"]
    assert repository == bound and context["github_repo"] == bound
    assert context["project_id"] == "project-a" and roots == ["project-a"]
    assert context["staging_root"] == str(world["tmp"] / "project-a" / "staging")


def test_a_scheduled_run_gets_no_repository(world, spawned):
    _script(world, "scheduled.sh", cadence=300)
    _sweep(_START + timedelta(minutes=6))
    assert spawned["channels"] == [] and len(spawned["commands"]) == 1
    assert "CORSIA_SCRIPT_GITHUB_SOCKET" not in spawned["envs"][0]


def test_every_match_is_queued_past_the_worker_bound_and_runs_oldest_first(runs):
    from events import rule_runs

    rule = _rule(_script(runs, "burst.sh"))
    codes = [f"c{i}" for i in range(rule_runs.QUEUE_CAP + 3)]
    events = [_emit(code=code) for code in codes]
    assert _outcomes(rule["id"]) == [("queued", None)] * len(codes)
    assert _explained(events[-1])[0][0] == "queued"
    [listed] = json.loads(_tool(OWNER, operation="list"))["rules"]
    assert (listed["starts_24h"], listed["skips_24h"]) == (len(codes), 0)
    _sweep()
    assert [event["facts"]["code"] for _, event in runs["calls"]] == codes
    assert _outcomes(rule["id"]) == [("ran", None)] * len(codes)


def test_an_unsettled_run_outlives_retention_and_a_settled_one_does_not(runs):
    from events import rule_runs, rules

    rule = _rule(_script(runs, "old.sh"))
    for code in ("waits", "runs", "settled"):
        _emit(code=code)
    db = get_db()
    try:
        _, running, settled = [row["id"] for row in db.execute(
            "SELECT id FROM event_route_decisions WHERE rule_id=? ORDER BY id", (rule["id"],))]
        assert rule_runs.start(db, running) is not None
        rule_runs.finish(db, settled)
        old = (datetime.now(timezone.utc) - rules.RETENTION - timedelta(days=1)).isoformat()
        db.execute("UPDATE event_route_decisions SET at=? WHERE rule_id=?", (old, rule["id"]))
        db.commit()
    finally:
        db.close()
    _emit(code="new")  # the next write of outcomes runs the delete
    assert _outcomes(rule["id"]) == [("queued", None), ("running", None), ("queued", None)]


def test_a_sweep_reads_only_its_free_capacity_of_the_queue(runs, monkeypatch):
    from events import rule_runs

    rules = [_rule(_script(runs, f"many-{i}.sh")) for i in range(6)]
    _emit()  # one event, six rules: six runs queued
    reads: list[tuple[int, list[str]]] = []
    real = rule_runs.queued

    def spy(db, limit):
        rows = real(db, limit)
        reads.append((limit, sorted(rows[0].keys()) if rows else []))
        return rows

    monkeypatch.setattr(rule_runs, "queued", spy)

    async def once():
        started = await script_runner.drive(datetime.now(timezone.utc).isoformat())
        await asyncio.gather(*script_runner._in_flight.values())
        return started

    assert asyncio.run(once()) == script_runner.SCRIPT_RUN_CAP == 2
    assert reads == [(2, ["enabled", "id", "rule_id", "scope", "script_id", "thread_id"])]  # no run's input
    assert sorted(_outcomes(rule["id"])[0][0] for rule in rules) == ["queued"] * 4 + ["ran"] * 2


def test_a_scheduled_run_in_flight_keeps_a_rule_run_queued_and_the_other_way_round(runs):
    from automation import script_rule_runs

    script_id = _script(runs, "shared.sh", cadence=3600)
    rule = _rule(script_id)
    due = (_START + timedelta(minutes=1)).isoformat()
    db = get_db()
    try:
        [scheduled] = script_runner.claim_due(due, 2, set(), db)
        _emit()
        assert script_rule_runs.claim(due, 2, {script_id}, db) == []
        assert _outcomes(rule["id"]) == [("queued", None)]
        script_runner.settle(scheduled, script_runner._error_report(scheduled, "done"), due, db)
        [(_, rule_run)] = script_rule_runs.claim(due, 2, set(), db)
        later = (_START + timedelta(hours=2)).isoformat()  # the next slot is due, the script is busy
        assert script_runner.claim_due(later, 2, {rule_run.key, script_id}, db) == []
        script_runner.settle(scheduled, script_runner._error_report(scheduled, "done"), later, db,
                             rule_run=rule_run)
        assert [s.id for s in script_runner.claim_due(later, 2, set(), db)] == [script_id]
    finally:
        db.close()
    assert runs["calls"] == []  # claims only; nothing was spawned


def test_a_rules_only_script_stores_no_next_run_and_only_a_script_may(runs):
    import sqlite3

    rules_only = _script(runs, "stored.sh")
    db = get_db()
    try:
        assert db.execute("SELECT next_run_at FROM automation_schedules WHERE id=?",
                          (rules_only,)).fetchone()[0] is None
        assert script_schedules.due_scripts("9999-01-01T00:00:00+00:00", db=db) == []
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO automation_schedules (id,thread_id,scope_id,kind,spec,next_run_at,max_runs,"
                "created_by_actor,created_at,updated_at) VALUES ('c',?,'p','cadence','60',NULL,1,?,'t','t')",
                (OWNER, OWNER))
    finally:
        db.close()


@pytest.mark.parametrize("refusal", ["turned off", "cancelled", "paused", "deleted", "owner gone",
                                     "owner paused"])
def test_a_run_refused_before_it_starts_is_skipped_and_explain_says_it_did_not_run(
        runs, monkeypatch, refusal):
    from automation import script_rule_runs
    from events import rule_runs

    script_id = _script(runs, "refused.sh")
    rule = _rule(script_id)
    event_id = _emit()
    reason = {
        "turned off": rule_runs.TURNED_OFF, "cancelled": "its script schedule is cancelled",
        "paused": "its script schedule is paused", "deleted": "its script schedule no longer exists",
        "owner gone": "its owner is no longer available", "owner paused": rule_runs.OWNER_PAUSED,
    }[refusal]
    if refusal == "turned off":
        _tool(OWNER, operation="disable", rule_id=rule["id"])
    elif refusal in ("cancelled", "paused"):
        _write("UPDATE automation_schedules SET state=? WHERE id=?", refusal, script_id)
    elif refusal == "deleted":
        _write("DELETE FROM automation_schedules WHERE id=?", script_id)
    elif refusal == "owner gone":
        monkeypatch.setattr(script_rule_runs, "thread_is_available", lambda _row: False)
    else:
        import plans.public

        monkeypatch.setattr(plans.public, "thread_paused_since", lambda _db, _thread: "2026-01-01")
    _sweep()
    assert runs["calls"] == [] and _outcomes(rule["id"]) == [("skipped", reason)]
    assert _explained(event_id) == [("skipped", f"rule {rule['id']} did not run {OWNER}'s script: {reason}")]


def _claim(capacity: int = 2, live: set[str] | None = None) -> list:
    """One call of the sweep's claim for rule runs."""
    from automation import script_rule_runs

    db = get_db()
    try:
        return script_rule_runs.claim(datetime.now(timezone.utc).isoformat(), capacity, live or set(), db)
    finally:
        db.close()


@pytest.mark.parametrize("refusal", ["rule off", "script paused", "owner paused", "owner gone"])
def test_one_claim_settles_every_waiting_run_of_a_refused_rule_and_starts_the_next(runs, monkeypatch, refusal):
    from events import rule_runs

    script_id = _script(runs, "dead.sh")
    dead = _rule(script_id)
    live = _rule(_script(runs, "live.sh", owner=OTHER), "two", owner=OTHER)
    for index in range(7):
        _emit(code=f"d{index}")
    _emit("qa.two", "behind")
    if refusal == "rule off":
        _write("UPDATE event_rules SET enabled=0 WHERE id=?", dead["id"])
        reason = rule_runs.TURNED_OFF
    elif refusal == "script paused":
        _write("UPDATE automation_schedules SET state='paused' WHERE id=?", script_id)
        reason = "its script schedule is paused"
    elif refusal == "owner paused":
        monkeypatch.setattr("plans.public.thread_paused_since",
                            lambda _db, thread: "2026-01-01T00:00:00+00:00" if thread == OWNER else None)
        reason = rule_runs.OWNER_PAUSED
    else:
        _write("UPDATE threads SET lifecycle_state='purged' WHERE id=?", OWNER)
        reason = rule_runs.OWNER_GONE

    [(_schedule, run)] = _claim()

    assert run.rule_id == live["id"]
    assert _outcomes(dead["id"]) == [("skipped", reason)] * 7
    db = get_db()
    try:
        assert db.execute("SELECT COUNT(*) FROM event_route_decisions WHERE run_input IS NOT NULL").fetchone()[0] == 0
    finally:
        db.close()


def _read_work() -> int:
    """The SQLite instructions one read of the run queue takes."""
    from events import rule_runs

    steps: list[None] = []
    db = get_db()
    try:
        db.set_progress_handler(lambda: steps.append(None), 1)
        rule_runs.queued(db, 2)
    finally:
        db.set_progress_handler(None, 0)
        db.close()
    return len(steps)


def _copy_waiting_run(rule_id: str, copies: int) -> None:
    """Deepen one rule's backlog with copies of its waiting run."""
    columns = "at, event_id, connector, event_type, watch_event, rule_id, thread_id, outcome, via, run_input"
    _write(f"INSERT INTO event_route_decisions ({columns}) "
           "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<?) "
           f"SELECT {columns} FROM n, (SELECT {columns} FROM event_route_decisions "
           "WHERE rule_id=? AND outcome='queued' LIMIT 1)", copies, rule_id)


def test_a_busy_scripts_backlog_neither_holds_back_another_rule_nor_grows_the_queue_read(runs):
    busy = _rule(_script(runs, "busy.sh"))
    other = _rule(_script(runs, "other.sh"), "two")
    _emit(code="in-flight")
    [(_schedule, first)] = _claim()
    _emit(code="waiting")
    _copy_waiting_run(busy["id"], 9)
    _emit("qa.two", "behind")
    shallow = _read_work()
    _copy_waiting_run(busy["id"], 1990)
    deep = _read_work()

    # 10 and then 2000 waiting rows: a read that visits each one costs many times more at
    # the second depth, a read that seeks each rule's oldest costs about the same.
    # Measured, SQLite instructions (shallow, deep): the read that walked the queue 264 and
    # 40064, the read that seeks 324 and 324.
    assert deep < 2 * shallow, (shallow, deep)
    [(_schedule, run)] = _claim(live={first.key})
    assert run.rule_id == other["id"]


def test_the_rule_whose_oldest_run_is_older_starts_first(runs):
    _rule(_script(runs, "made-first.sh"))
    queued_first = _rule(_script(runs, "queued-first.sh"), "two")
    _emit("qa.two", "older")
    _emit(code="newer")
    [(_schedule, run)] = _claim(capacity=1)
    assert run.rule_id == queued_first["id"]


def test_a_run_waiting_under_a_rules_earlier_writer_is_still_read(runs):
    """A shipped rule's writer changes with its project's conductor; a run queued before the
    change keeps the earlier one."""
    rule = _rule(_script(runs, "handed.sh"))
    _emit(code="before")
    _write('UPDATE event_rules SET created_by=?, "to"=? WHERE id=?', OTHER, f"thread:{OTHER}", rule["id"])
    _emit(code="after")
    [(_schedule, run)] = _claim()
    assert json.loads(run.stdin)["facts"]["code"] == "before"
    assert _outcomes(rule["id"]) == [("running", None), ("queued", None)]


def _watch_claim_transactions(monkeypatch, between=None) -> list[int]:
    """The runs each of the claim's write transactions settled skipped; ``between(n)`` is
    called before the next one opens, once ``n`` have committed."""
    from automation import script_rule_runs

    real = script_rule_runs.write_transaction
    sizes: list[int] = []
    count = "SELECT COUNT(*) FROM event_route_decisions WHERE outcome='skipped'"

    @contextmanager
    def watched(db, *, scope):
        if between and sizes:
            between(len(sizes))
        with real(db, scope=scope) as connection:
            before = connection.execute(count).fetchone()[0]
            yield connection
            settled = connection.execute(count).fetchone()[0] - before
        sizes.append(settled)

    monkeypatch.setattr(script_rule_runs, "write_transaction", watched)
    return sizes


def _dead_backlog_and_one_behind(world, monkeypatch) -> tuple[dict, dict]:
    """A turned-off rule with seven waiting runs, a batch of three, and another rule's run after."""
    from events import rule_runs

    monkeypatch.setattr(rule_runs, "SETTLE_LIMIT", 3)
    dead = _rule(_script(world, "dead.sh"))
    live = _rule(_script(world, "live.sh", owner=OTHER), "two", owner=OTHER)
    for index in range(7):
        _emit(code=f"d{index}")
    _emit("qa.two", "behind")
    _write("UPDATE event_rules SET enabled=0 WHERE id=?", dead["id"])
    return dead, live


# With one slot the run behind is reached only after the backlog; with two it is claimed by the
# first transaction, and the later ones must not take it for a run the backend lost.
@pytest.mark.parametrize("capacity", [1, 2])
def test_one_claim_settles_a_backlog_a_batch_to_a_transaction(runs, monkeypatch, capacity):
    from events import rule_runs

    dead, live = _dead_backlog_and_one_behind(runs, monkeypatch)
    sizes = _watch_claim_transactions(monkeypatch)

    [(_schedule, run)] = _claim(capacity)

    assert sizes == [3, 3, 1]
    assert run.rule_id == live["id"]
    assert _outcomes(live["id"]) == [("running", None)]
    assert _outcomes(dead["id"]) == [("skipped", rule_runs.TURNED_OFF)] * 7


def test_a_refusal_lifted_between_transactions_keeps_the_runs_still_waiting(runs, monkeypatch):
    from events import rule_runs

    dead, live = _dead_backlog_and_one_behind(runs, monkeypatch)
    sizes = _watch_claim_transactions(
        monkeypatch, between=lambda _done: _write("UPDATE event_rules SET enabled=1 WHERE id=?", dead["id"]))

    [(_schedule, run)] = _claim(capacity=1)

    assert sizes == [3, 0]
    assert json.loads(run.stdin)["facts"]["code"] == "d3"  # the oldest still waiting
    assert _outcomes(dead["id"]) == (
        [("skipped", rule_runs.TURNED_OFF)] * 3 + [("running", None)] + [("queued", None)] * 3)
    assert _outcomes(live["id"]) == [("queued", None)]


def test_a_failed_later_transaction_still_returns_the_runs_already_claimed(runs, monkeypatch):
    def fail(_done):
        raise sqlite3.OperationalError("database is locked")

    dead, live = _dead_backlog_and_one_behind(runs, monkeypatch)
    _watch_claim_transactions(monkeypatch, between=fail)

    [(_schedule, run)] = _claim()

    assert run.rule_id == live["id"]
    assert [outcome for outcome, _reason in _outcomes(dead["id"])] == ["skipped"] * 3 + ["queued"] * 4


@pytest.mark.parametrize("asked, settled", [(-1, 0), (0, 0), (2, 2), (10**9, 3)])
def test_no_caller_settles_more_than_a_batch(runs, monkeypatch, asked, settled):
    from events import rule_runs

    monkeypatch.setattr(rule_runs, "SETTLE_LIMIT", 3)
    rule = _rule(_script(runs, "many.sh"))
    for index in range(5):
        _emit(code=f"m{index}")
    db = get_db()
    try:
        assert rule_runs.skip_waiting(db, rule["id"], "over", limit=asked) == settled
        db.commit()
    finally:
        db.close()
    assert _outcomes(rule["id"]) == [("skipped", "over")] * settled + [("queued", None)] * (5 - settled)
