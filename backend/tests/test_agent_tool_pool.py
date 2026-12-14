"""Read-only agent tool bodies in the helper pool: parity, fallback, slots, cancellation, kills."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
import uuid
from pathlib import Path

import pytest

from infra import agent_pool, agent_pool_route
from tests.registry_helpers import make_session
from tests.test_lesson_report_adapters import report_target  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def route_restored(monkeypatch):
    """Record the route's starting value first, so teardown restores it after any configure()."""
    monkeypatch.setattr(agent_pool_route, "_use_pool", False)
    monkeypatch.setattr(agent_pool, "_shutdown", False)


@pytest.fixture
def pool_on(monkeypatch):
    monkeypatch.setattr(agent_pool, "core_ceiling", lambda: 2)
    agent_pool_route.configure()
    assert agent_pool_route.enabled()


@pytest.fixture
async def pool_cleanup():
    yield
    await agent_pool.shutdown()


@pytest.fixture
def answers(monkeypatch):
    """Record what the route returned to each caller, to prove which path ran."""
    seen: list[tuple[str, object]] = []
    real = agent_pool_route.call

    async def recording(operation, payload, **kwargs):
        answer = await real(operation, payload, **kwargs)
        seen.append((operation, answer))
        return answer

    monkeypatch.setattr(agent_pool_route, "call", recording)
    return seen


def _pooled(seen, operation):
    return [answer for name, answer in seen if name == operation and answer is not agent_pool_route.FALLBACK]


def _fallen_back(seen, operation):
    return [answer for name, answer in seen if name == operation and answer is agent_pool_route.FALLBACK]


# --- shared-write detection -------------------------------------------------


@pytest.fixture
def scope(isolated_db, monkeypatch):
    """A project under the configured workspace, so a helper resolves the same scope."""
    from infra import config
    from infra.database import get_db
    from registry import service

    workspace = Path(config.WORKSPACE)
    name = f"pool-{uuid.uuid4().hex[:8]}"
    root = workspace / "projects" / name
    category = root / "shared" / "documents"
    category.mkdir(parents=True)
    (root / "shared" / "INDEX.md").write_text("# Shared\n", encoding="utf-8")
    (category / "INDEX.md").write_text("# Documents\n", encoding="utf-8")
    monkeypatch.setattr(service, "get_allowed_dirs_rw", lambda **_kwargs: [workspace.resolve()])
    db = get_db()
    project = f"project-{name}"
    db.execute(
        "INSERT INTO projects (id,name,path,status,created_at,updated_at) VALUES (?,?,?,?,?,?)",
        (project, name, f"workspace://{config.WORKSPACE_SELECTION.workspace_id}/projects/{name}", "active", "t", "t"),
    )
    owner = make_session(db, project_id=project, title="Documents", prefix="owner")
    other = make_session(db, project_id=project, title="Other Lane", prefix="other")
    worker = make_session(db, project_id=project, title="Worker", prefix="worker")
    db.execute("UPDATE threads SET agent_enabled=1 WHERE id IN (?,?)", (owner, other))
    db.execute("UPDATE threads SET spawned_by=? WHERE id=?", (owner, worker))
    db.commit()
    yield {"workspace": workspace, "root": root, "category": category, "db": db, "project": project,
           "owner": owner, "other": other, "worker": worker}
    shutil.rmtree(root, ignore_errors=True)


def _register(scope, name, content="first\n"):
    from registry.durable_writes import write_text

    return write_text(
        scope["category"] / name, content, thread_id=scope["owner"], project_id=scope["project"],
        workspace=scope["workspace"], description=f"Description for {name}", update_trigger="when facts change",
    )


def _shell_write(path: Path, text: str, started_ns: int) -> None:
    path.write_text(text, encoding="utf-8")
    stat = path.stat()
    if stat.st_mtime_ns < started_ns:
        os.utime(path, ns=(stat.st_atime_ns, started_ns))


def _bypass_events(db, artifact_id):
    return db.execute(
        "SELECT COUNT(*) FROM artifact_registration_events WHERE artifact_id=? AND event_type='ownership_bypass_write'",
        (artifact_id,),
    ).fetchone()[0]


class _Runner:
    def __init__(self):
        self.calls: list[str] = []

    async def __call__(self, fn, *args):
        self.calls.append(fn.__name__)
        return await asyncio.to_thread(fn, *args)


async def _collect(scope, thread, command, started, runner):
    from tools.shared_write_detection import collect_shell_shared_write_notices

    return await collect_shell_shared_write_notices(
        thread, scope["project"], command, started, scope["root"], runner=runner,
    )


@pytest.mark.asyncio
async def test_pooled_scan_matches_the_server_detector(scope, pool_on, pool_cleanup, answers):
    from tools.shared_write_detection import detect_shell_shared_writes

    pooled_file = _register(scope, "pooled.md")
    server_file = _register(scope, "server.md")
    started = time.time_ns()
    _shell_write(scope["category"] / "pooled.md", "edit\n", started)
    _shell_write(scope["category"] / "server.md", "edit\n", started)
    runner = _Runner()
    pooled = await _collect(scope, scope["other"], "printf x > shared/documents/pooled.md", started, runner)
    expected = await asyncio.to_thread(
        detect_shell_shared_writes, scope["other"], scope["project"],
        "printf x > shared/documents/server.md", started, scope["root"],
    )
    assert len(pooled) == len(expected) == 1
    assert pooled[0].replace("pooled.md", "X") == expected[0].replace("server.md", "X")
    assert _pooled(answers, "shared_write_scan")[0]["ok"]["changed"] == [str(scope["category"] / "pooled.md")]
    # The helper only scanned; the report ran here, once.
    assert runner.calls == ["report_scanned_shared_writes"]
    assert _bypass_events(scope["db"], pooled_file["artifact"]["id"]) == 1
    assert _bypass_events(scope["db"], server_file["artifact"]["id"]) == 1


@pytest.mark.asyncio
async def test_pooled_scan_with_no_named_change_does_no_server_work(scope, pool_on, pool_cleanup, answers):
    _register(scope, "quiet.md")
    started = time.time_ns()
    _shell_write(scope["category"] / "quiet.md", "edit\n", started)
    runner = _Runner()
    assert await _collect(scope, scope["other"], "ls", started, runner) == []
    assert runner.calls == []
    assert _pooled(answers, "shared_write_scan") == [{"ok": {"changed": []}}]


@pytest.mark.asyncio
async def test_a_spawned_threads_identity_is_resolved_in_the_helper(scope, pool_on, pool_cleanup, answers):
    """The helper resolves the calling thread's own scope, as the server would (fork and worker threads)."""
    created = _register(scope, "child.md")
    started = time.time_ns()
    _shell_write(scope["category"] / "child.md", "edit\n", started)
    notices = await _collect(scope, scope["worker"], "printf x > shared/documents/child.md", started, _Runner())
    assert _pooled(answers, "shared_write_scan")
    # Same decision the server makes for the owner's own worker: no bypass report.
    from tools.shared_write_detection import detect_shell_shared_writes

    assert notices == detect_shell_shared_writes(
        scope["worker"], scope["project"], "printf x > shared/documents/child.md", started, scope["root"],
    )
    assert _bypass_events(scope["db"], created["artifact"]["id"]) == 0


@pytest.mark.asyncio
async def test_a_refused_scope_is_decided_by_the_server_path_without_a_warning(
    scope, pool_on, pool_cleanup, answers, caplog,
):
    runner = _Runner()
    with caplog.at_level(logging.WARNING, logger="infra.agent_pool_route"):
        assert await _collect(scope, "no-such-thread", "ls", time.time_ns(), runner) == []
    assert _fallen_back(answers, "shared_write_scan")
    assert runner.calls == ["detect_shell_shared_writes"]
    assert not [r for r in caplog.records if r.name == "infra.agent_pool_route"]


@pytest.mark.asyncio
async def test_a_helper_killed_before_the_effect_falls_back_once_with_one_warning(
    scope, pool_on, pool_cleanup, answers, monkeypatch, caplog,
):
    created = _register(scope, "crash.md")
    started = time.time_ns()
    _shell_write(scope["category"] / "crash.md", "edit\n", started)
    real = agent_pool_route.target_payload
    monkeypatch.setattr(agent_pool_route, "target_payload", lambda **fields: {**real(**fields), "_test_crash": True})
    runner = _Runner()
    with caplog.at_level(logging.WARNING, logger="infra.agent_pool_route"):
        notices = await _collect(scope, scope["other"], "printf x > shared/documents/crash.md", started, runner)
    assert len(notices) == 1
    assert runner.calls == ["detect_shell_shared_writes"]
    assert _bypass_events(scope["db"], created["artifact"]["id"]) == 1
    warnings = [r for r in caplog.records if r.name == "infra.agent_pool_route" and r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "shared_write_scan failed" in warnings[0].getMessage()


@pytest.mark.asyncio
async def test_a_helper_killed_after_answering_leaves_one_effect_per_call_and_replays_alike(
    scope, pool_on, pool_cleanup, answers,
):
    """Kill after the effect, then replay the same call: the server's own report decides, as it always has."""
    from tools.shared_write_detection import detect_shell_shared_writes

    pooled_file = _register(scope, "again.md")
    server_file = _register(scope, "again-server.md")
    started = time.time_ns()
    _shell_write(scope["category"] / "again.md", "edit\n", started)
    _shell_write(scope["category"] / "again-server.md", "edit\n", started)
    first = await _collect(scope, scope["other"], "printf x > shared/documents/again.md", started, _Runner())
    for worker in list(agent_pool.start(limit=agent_pool_route.pool_limit())._workers.values()):
        worker.proc.kill()
    replay = await _collect(scope, scope["other"], "printf x > shared/documents/again.md", started, _Runner())
    expected = [
        await asyncio.to_thread(detect_shell_shared_writes, scope["other"], scope["project"],
                                "printf x > shared/documents/again-server.md", started, scope["root"])
        for _ in range(2)
    ]
    assert [len(first), len(replay)] == [len(expected[0]), len(expected[1])]
    assert _bypass_events(scope["db"], pooled_file["artifact"]["id"]) == _bypass_events(
        scope["db"], server_file["artifact"]["id"])


@pytest.mark.asyncio
async def test_a_saturated_pool_runs_the_caller_on_its_existing_lane_at_once(scope, pool_on, pool_cleanup, answers):
    pool = agent_pool.start(limit=agent_pool_route.pool_limit())
    busy = [asyncio.create_task(pool.call("fixture.echo", {"_test_delay": 3}, agent_id="t", thread_id="t",
                                          queue_timeout=None, execution_timeout=None))
            for _ in range(agent_pool_route.pool_limit())]
    try:
        while sum(w.state is agent_pool.WorkerState.BUSY for w in pool._workers.values()) < agent_pool_route.pool_limit():
            await asyncio.sleep(0.05)
        runner = _Runner()
        started = time.monotonic()
        assert await _collect(scope, scope["other"], "ls", time.time_ns(), runner) == []
        assert time.monotonic() - started < 2.5  # did not wait for a helper slot
        assert runner.calls == ["detect_shell_shared_writes"]
        assert _fallen_back(answers, "shared_write_scan")
    finally:
        await asyncio.gather(*busy, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_tool_never_takes_a_freed_slot_ahead_of_a_waiting_search():
    """A SearchHistory call waits for a slot; a tool arriving as that slot frees runs on its own lane."""
    pool = agent_pool.AgentPool(limit=1)
    outcome: dict[str, str] = {}

    async def call(name, *, wait, delay=None):
        try:
            await pool.call("fixture.echo", {"_test_delay": delay} if delay else {}, agent_id="a", thread_id=name,
                            queue_timeout=None, execution_timeout=None, wait_for_slot=wait)
            outcome[name] = "pool"
        except agent_pool.PoolSaturated:
            outcome[name] = "own lane"

    try:
        holder = asyncio.create_task(call("holder", wait=True, delay=1))
        while not any(w.state is agent_pool.WorkerState.BUSY for w in pool._workers.values()):
            await asyncio.sleep(0.02)
        search = asyncio.create_task(call("search", wait=True))
        while pool._waiting < 1:
            await asyncio.sleep(0.02)
        tool: list[asyncio.Task] = []
        notify_all = pool._condition.notify_all

        def tool_arrives_as_the_slot_frees():
            # Scheduled ahead of the woken search, as a tool call landing in the same instant would be.
            if not tool:
                tool.append(asyncio.create_task(call("tool", wait=False)))
            notify_all()

        pool._condition.notify_all = tool_arrives_as_the_slot_frees
        await asyncio.wait_for(holder, 30)
        await asyncio.wait_for(asyncio.gather(search, *tool), 30)
        assert outcome == {"holder": "pool", "search": "pool", "tool": "own lane"}
    finally:
        await pool.close()


@pytest.mark.parametrize("value", [float("nan"), object(), {1, 2}, b"raw"])
def test_an_answer_json_cannot_carry_is_declined_not_fatal(value):
    from infra.agent_pool_child import result_frame

    identity = {"call_id": "c", "agent_id": "a", "thread_id": "t"}
    frame = json.loads(result_frame(identity, {"value": value}))
    assert frame["payload"] == {"declined": "result not encodable"}


@pytest.mark.asyncio
async def test_a_long_helper_call_has_no_deadline(scope, pool_on, pool_cleanup, answers, monkeypatch):
    real = agent_pool_route.target_payload
    monkeypatch.setattr(agent_pool_route, "target_payload", lambda **fields: {**real(**fields), "_test_delay": 2.5})
    runner = _Runner()
    assert await _collect(scope, scope["other"], "ls", time.time_ns(), runner) == []
    assert runner.calls == []
    assert _pooled(answers, "shared_write_scan")


@pytest.mark.asyncio
async def test_cancelling_a_pooled_call_stops_the_helper_and_runs_nothing_here(scope, pool_on, pool_cleanup, monkeypatch):
    created = _register(scope, "cancel.md")
    started = time.time_ns()
    _shell_write(scope["category"] / "cancel.md", "edit\n", started)
    real = agent_pool_route.target_payload
    monkeypatch.setattr(agent_pool_route, "target_payload", lambda **fields: {**real(**fields), "_test_delay": 30})
    runner = _Runner()
    task = asyncio.create_task(_collect(scope, scope["other"], "printf x > shared/documents/cancel.md", started, runner))
    pool = agent_pool.start(limit=agent_pool_route.pool_limit())
    while not any(w.state is agent_pool.WorkerState.BUSY for w in pool._workers.values()):
        await asyncio.sleep(0.05)
    procs = [w.proc for w in pool._workers.values()]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Cancellation waited for the helper to be reaped before it propagated.
    assert all(proc.returncode is not None for proc in procs)
    assert not pool._workers
    assert runner.calls == []
    assert _bypass_events(scope["db"], created["artifact"]["id"]) == 0


@pytest.mark.asyncio
async def test_a_pool_that_cannot_start_falls_back_with_one_warning(scope, pool_on, answers, monkeypatch, caplog):
    def closed(**_kwargs):
        raise agent_pool.PoolClosed("previous pool has not completed shutdown")

    monkeypatch.setattr(agent_pool, "start", closed)
    runner = _Runner()
    with caplog.at_level(logging.WARNING, logger="infra.agent_pool_route"):
        assert await _collect(scope, scope["other"], "ls", time.time_ns(), runner) == []
    assert runner.calls == ["detect_shell_shared_writes"]
    assert len([r for r in caplog.records if r.name == "infra.agent_pool_route"]) == 1


@pytest.mark.asyncio
async def test_below_the_core_ceiling_every_caller_keeps_its_path(scope, monkeypatch, answers):
    monkeypatch.setattr(agent_pool, "core_ceiling", lambda: 1)
    agent_pool_route.configure()
    assert not agent_pool_route.enabled()
    started_pools = []
    monkeypatch.setattr(agent_pool, "start", lambda **kw: started_pools.append(kw))
    runner = _Runner()
    assert await _collect(scope, scope["other"], "ls", time.time_ns(), runner) == []
    assert runner.calls == ["detect_shell_shared_writes"]
    assert started_pools == [] and answers == []


def test_an_answer_that_cannot_be_one_frame_is_declined():
    from infra.agent_pool_child import MAX_FRAME, read_frame, result_frame

    identity = {"call_id": "c", "agent_id": "a", "thread_id": "t"}
    big = result_frame(identity, {"ok": "x" * MAX_FRAME})
    assert json.loads(big)["payload"] == {"declined": "result too large"}
    nan = result_frame(identity, {"ok": float("nan")})
    assert json.loads(nan)["payload"] == {"declined": "result not encodable"}
    small = result_frame(identity, {"ok": [1]})
    assert json.loads(small)["payload"] == {"ok": [1]}
    assert read_frame  # the parent reads these with the same bound


@pytest.mark.asyncio
async def test_a_request_too_large_for_a_frame_never_reaches_a_helper(pool_on, monkeypatch):
    monkeypatch.setattr(agent_pool, "start", lambda **kw: pytest.fail("pool must not start"))
    payload = {"command": "x" * agent_pool.MAX_FRAME}
    assert await agent_pool_route.call("shared_write_scan", payload, agent_id="a", thread_id="t") is agent_pool_route.FALLBACK


@pytest.mark.asyncio
async def test_a_reused_helper_refuses_a_different_workspace(pool_on, pool_cleanup, isolated_db, tmp_path, caplog):
    """A worker binds its target on first use; a later call for another workspace is refused, not served."""
    bound = agent_pool_route.target_payload(user_id="u", thread_id="none", grain={})
    pool = agent_pool.start(limit=agent_pool_route.pool_limit())
    with caplog.at_level(logging.WARNING, logger="infra.agent_pool_route"):
        await agent_pool_route.call("agent_kpis", bound, agent_id="a", thread_id="t")
        first = set(pool._workers)
        answer = await agent_pool_route.call(
            "agent_kpis", {**bound, "workspace": str(tmp_path)}, agent_id="a", thread_id="t",
        )
    assert set(pool._workers) == first  # the same worker answered both
    assert answer is agent_pool_route.FALLBACK
    assert any("differs" in r.getMessage() for r in caplog.records)


# --- lesson_report ----------------------------------------------------------


@pytest.fixture
def report_caller(isolated_db):
    from infra.database import get_db

    db = get_db()
    caller = make_session(db, title="Reporter", prefix="reporter")
    db.commit()
    return caller


def _stable(text: str):
    """The report stamps the read time; everything else must match exactly."""
    value = json.loads(text)

    def strip(node):
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items() if k not in {"now", "generated_at", "as_of"}}
        if isinstance(node, list):
            return [strip(v) for v in node]
        return node

    return strip(value)


async def _report(tool, caller, **kwargs):
    return await tool.execute(_thread_id=caller, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs", [{}, {"scope": "all"}, {"scope": "project"}, {"scope": "self", "range": "all"}])
async def test_lesson_report_in_a_helper_matches_the_server(report_caller, monkeypatch, tmp_path, pool_cleanup, answers, kwargs):
    from infra import config
    from tools.lesson_report import LessonReportTool

    tool = LessonReportTool(Path(config.WORKSPACE))
    expected = await _report(tool, report_caller, **kwargs)
    monkeypatch.setattr(agent_pool, "core_ceiling", lambda: 2)
    agent_pool_route.configure()
    try:
        actual = await _report(tool, report_caller, **kwargs)
    finally:
        monkeypatch.setattr(agent_pool_route, "_use_pool", False)
    assert _pooled(answers, "lesson_report"), "the report did not run in a helper"
    assert _stable(actual) == _stable(expected)


@pytest.mark.asyncio
async def test_a_seeded_lesson_report_pages_alike_in_a_helper(report_target, monkeypatch, pool_cleanup, answers):
    """24 reviewed lessons across owners: page one, its cursor page, and a scope refusal."""
    db, _app, tool = report_target
    # The helper is its own process and reads the live clock, which the fixture's in-process
    # pin cannot reach; read the live clock here too, so both sides report the same window.
    from datetime import datetime, timezone
    monkeypatch.setattr("core.measurement_scope._now", lambda: datetime.now(timezone.utc))

    async def pages():
        first = await tool.execute(_thread_id="owner", scope="project", project="project")
        cursor = json.loads(first)["next_cursor"]
        second = await tool.execute(_thread_id="owner", scope="project", project="project", cursor=cursor)
        wrong = await tool.execute(_thread_id="owner", cursor=cursor)
        return first, second, wrong

    before = list(db.iterdump())
    expected = await pages()
    monkeypatch.setattr(agent_pool, "core_ceiling", lambda: 2)
    agent_pool_route.configure()
    try:
        actual = await pages()
    finally:
        monkeypatch.setattr(agent_pool_route, "_use_pool", False)
    assert len(_pooled(answers, "lesson_report")) == 3
    assert [_stable(text) for text in actual] == [_stable(text) for text in expected]
    assert len(json.loads(actual[0])["rows"]) == 20 and "scope differs" in json.loads(actual[2])["error"]
    assert list(db.iterdump()) == before


@pytest.mark.asyncio
async def test_lesson_report_refusals_match_the_server(isolated_db, monkeypatch, pool_cleanup, answers):
    from infra import config
    from tools.lesson_report import LessonReportTool

    tool = LessonReportTool(Path(config.WORKSPACE))
    expected = await _report(tool, "no-such-thread")
    monkeypatch.setattr(agent_pool, "core_ceiling", lambda: 2)
    agent_pool_route.configure()
    try:
        actual = await _report(tool, "no-such-thread")
    finally:
        monkeypatch.setattr(agent_pool_route, "_use_pool", False)
    assert "refused" in _pooled(answers, "lesson_report")[0]
    assert actual == expected and "error" in json.loads(actual)


@pytest.mark.asyncio
async def test_lesson_report_logs_its_pool_route(report_caller, pool_on, pool_cleanup, monkeypatch):
    from core import lesson_report_access
    from infra import config
    from tools.lesson_report import LessonReportTool

    lines = []
    monkeypatch.setattr(lesson_report_access.logger, "info", lambda fmt, payload: lines.append(json.loads(payload)))
    await _report(LessonReportTool(Path(config.WORKSPACE)), report_caller)
    assert lines and lines[-1]["route"] == "pool" and lines[-1]["outcome"] == "ok"
    assert {"collect", "render"} <= set(lines[-1]["stages"])


@pytest.mark.asyncio
async def test_cancelling_a_pooled_lesson_report_reaps_its_helper(report_caller, pool_on, pool_cleanup, monkeypatch):
    from infra import config
    from tools.lesson_report import LessonReportTool

    real = agent_pool_route.target_payload
    monkeypatch.setattr(agent_pool_route, "target_payload", lambda **fields: {**real(**fields), "_test_delay": 30})
    task = asyncio.create_task(_report(LessonReportTool(Path(config.WORKSPACE)), report_caller))
    pool = agent_pool.start(limit=agent_pool_route.pool_limit())
    while not any(w.state is agent_pool.WorkerState.BUSY for w in pool._workers.values()):
        await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not pool._workers


# --- measure_status KPIs ------------------------------------------------------


@pytest.fixture
def kpi_owner(isolated_db, tmp_path):
    from infra.database import get_db
    from tests.test_agent_kpi_api import definition, fact
    from tests.test_measurement_api import _seed_thread

    db = get_db()
    db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('p','P','t','t')")
    _seed_thread(db, "owner", project_id="p", agent=True)
    definition(db, tmp_path, "event", "demo.done", {"attributes": {}})
    definition(db, tmp_path, "kpi", "items", {"title": "Items", "formula": "count", "num": {"event": "demo.done"}, "min_n": 1})
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).day
    fact(db, "demo.done", today, {"kind": "ok"})
    db.commit()
    db.close()
    return "owner"


@pytest.mark.asyncio
async def test_kpis_in_a_helper_match_the_bulk_lane(kpi_owner, monkeypatch, pool_cleanup, answers):
    from tools.measures import MeasureStatusTool

    expected = json.loads(await MeasureStatusTool().execute(_thread_id=kpi_owner, kpis=True))
    monkeypatch.setattr(agent_pool, "core_ceiling", lambda: 2)
    agent_pool_route.configure()
    try:
        actual = json.loads(await MeasureStatusTool().execute(_thread_id=kpi_owner, kpis=True))
    finally:
        monkeypatch.setattr(agent_pool_route, "_use_pool", False)
    assert _pooled(answers, "agent_kpis"), "the KPI read did not run in a helper"
    assert actual["kpis"] == expected["kpis"] and expected["kpis"]


@pytest.mark.asyncio
async def test_a_kpi_read_refusal_matches_the_bulk_lane(isolated_db, pool_on, pool_cleanup, answers):
    from tools.measures import _own_kpis

    assert await _own_kpis("nobody", "no-such-thread") == "Error: thread not found"
    assert "http_error" in _pooled(answers, "agent_kpis")[0]
