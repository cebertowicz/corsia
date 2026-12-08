"""Standards reach a step's doer through the real plan tool, real selection, owner lookup and wake.

Nothing in ``plans.public``, the artifact registry or the scope roots is stubbed: the plan is
seeded through the plan tool, the file is registered to the workspace's lead through the
registry, and the workspace root is a fresh directory.
"""
import json
import sqlite3

import pytest

from infra.conductor import WORKSPACE_SCOPE, set_scope_coordinator
from infra.database import get_db
from plans import admission, service
from plans.boundary import PlanActor, mutate
from registry import service as registry_service
from tests.event_routing_helpers import mk_session
from tests.project_ref_helpers import select_workspace
from tests.plan_execution_helpers import execute_as, open_turn, registry_of
from tests.test_workflow_runs import SHIP_BODY, SHIP_STEPS, Run
from tools.plans import PlanReadTool

pytestmark = pytest.mark.asyncio
@pytest.fixture(autouse=True)
def _fresh_turns():
    _turns.clear()


HUMAN = PlanActor(None, "user-1", None, kind="user")


def _standards(tmp_path, monkeypatch, text="Be careful.\n", *, register=True):
    """A workspace standards file for the ``ship`` workflow, registered to the workspace's lead."""
    workspace = (tmp_path / "workspace").resolve()
    select_workspace(monkeypatch, workspace)
    monkeypatch.setattr(registry_service, "get_allowed_dirs_rw", lambda **_kwargs: [workspace])
    db = get_db()
    try:
        lead = mk_session("lead-agent")
        assert set_scope_coordinator(WORKSPACE_SCOPE, lead, db=db)
        db.commit()
        path = workspace / "shared" / "standards" / "ship.md"
        path.parent.mkdir(parents=True)
        path.write_text(text)
        if register:
            registry_service.register_write_strict(lead, str(path), db=db)
            db.commit()
        return path
    finally:
        db.close()


def _receipts():
    db = get_db()
    try:
        return [dict(r) for r in db.execute(
            "SELECT node_id, kind, sha256 IS NOT NULL AS hashed FROM step_standards_receipts ORDER BY created_at, id")]
    finally:
        db.close()


async def _read(run, reader, node_id=None):
    if reader == run.thread_id:
        identity = run.identity
    else:
        identity = _turns.get(reader)
        if identity is None:
            db = get_db()
            try:
                identity = _turns[reader] = open_turn(db, reader, f"turn-{reader}")
            finally:
                db.close()
    args = {"thread_id": run.thread_id}
    if node_id:
        args["node_id"] = node_id
    reply = await execute_as(registry_of(PlanReadTool()), identity, reader, "plan_read", args)
    assert reply.startswith("{"), reply
    return json.loads(reply)


_turns: dict = {}


async def _steps(run):
    return [step["id"] for step in (await run.start("ship"))["steps"]]


async def test_a_direct_start_delivers_the_text_once(isolated_db, tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    path = _standards(tmp_path, monkeypatch)
    draft, review, _ = await _steps(run)

    started = await run.update("start", {"node_id": draft, "expected_revision": run.revision(draft)})
    [entry] = started["standards"]["files"]
    assert entry["text"] == "Be careful.\n" and entry["path"] == str(path) and entry["scope"] == "workspace"
    assert [(r["node_id"], r["kind"]) for r in _receipts()] == [(draft, "delivered")]

    # (d) the next read of the step lists the revision sent and no text
    later = await _read(run, run.thread_id, draft)
    [listed] = later["standards"]["files"]
    assert "text" not in listed and listed["revision_sent"]
    assert len(_receipts()) == 1
    # a status read right after carries nothing: the text was sent
    assert "standards" not in await _read(run, run.thread_id)

    # (e) a changed file is flagged, not resent
    path.write_text("Be very careful.\n")
    [changed] = (await _read(run, run.thread_id, draft))["standards"]["files"]
    assert "changed_since" in changed and "text" not in changed
    assert len(_receipts()) == 1
    # a step with its own files only: the other step has none delivered
    other = await _read(run, run.thread_id, review)
    assert "text" not in json.dumps(other.get("standards", {}))


async def test_no_standards_file_changes_nothing(isolated_db, tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    draft, *_ = await _steps(run)
    started = await run.update("start", {"node_id": draft, "expected_revision": run.revision(draft)})
    assert "standards" not in started and _receipts() == []


async def test_a_file_registered_to_someone_else_is_not_attached(isolated_db, tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    _standards(tmp_path, monkeypatch, register=False)
    draft, *_ = await _steps(run)
    started = await run.update("start", {"node_id": draft, "expected_revision": run.revision(draft)})
    assert started["standards"]["not_attached"] and "files" not in started["standards"]
    assert _receipts() == []


async def test_a_workers_first_read_delivers_once(isolated_db, tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    _standards(tmp_path, monkeypatch)
    draft, review, _ = await _steps(run)
    worker = mk_session("step-worker", spawned_by=run.thread_id)
    bystander = mk_session("step-bystander", spawned_by=run.thread_id)
    await run.update("start", {"node_id": draft, "expected_revision": run.revision(draft)})
    await run.update("mark_done", {
        "node_id": draft, "expected_revision": run.revision(draft), "verification_result": "passed",
        "evidence": "Draft exists"})
    attached = await run.update("attach_spawned_thread", {
        "node_id": review, "expected_revision": run.revision(review), "spawned_thread_id": worker})
    assert not isinstance(attached, str), attached
    before = len(_receipts())

    seen = await _read(run, bystander, review)
    assert "text" not in json.dumps(seen["standards"])        # a bystander is only told the paths
    assert len(_receipts()) == before
    first = await _read(run, worker, review)
    assert first["standards"]["files"][0]["text"] == "Be careful.\n"
    assert len(_receipts()) == before + 1
    second = await _read(run, worker, review)
    assert "revision_sent" in second["standards"]["files"][0] and "text" not in second["standards"]["files"][0]
    assert len(_receipts()) == before + 1


def _wake(run, plan_id):
    """Resume a paused step as the person: the real work-selected wake for the doer."""
    db = get_db()
    try:
        return [dict(r) for r in db.execute(
            "SELECT id, content FROM messages WHERE id LIKE 'plan-wake:work_selected:%'")]
    finally:
        db.close()


async def test_the_first_read_after_a_real_wake_delivers_once(isolated_db, tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    _standards(tmp_path, monkeypatch)
    draft, *_ = await _steps(run)
    db = get_db()
    try:
        admission.activate(draft, expected_revision=run.revision(draft), actor_id=run.thread_id,
                           provenance="test.standards", db=db)
        db.commit()
        revision = int(service._node_row(db, draft)["revision"])
        parked = mutate(run.plan_id, "pause_node", {
            "node_id": draft, "reason": "Operator paused the work", "expected_revision": revision},
            actor=HUMAN, provenance="test.standards", mutation_id="pause-1", db=db).result
        db.commit()
        hold = parked["admission"]["causes"][0]["id"]
        mutate(run.plan_id, "resume_node", {
            "node_id": draft, "hold_id": hold,
            "expected_revision": int(service._node_row(db, draft)["revision"])},
            actor=HUMAN, provenance="test.standards", mutation_id="resume-1", db=db)
        db.commit()
    finally:
        db.close()

    wakes = _wake(run, run.plan_id)
    assert len(wakes) == 1
    # (f) the wake is real and has been sent, but no Turn has read the step: nothing is receipted
    assert "Be careful." not in wakes[0]["content"] and _receipts() == []

    first = await _read(run, run.thread_id)
    assert first["standards"]["files"][0]["text"] == "Be careful.\n"
    assert [(r["node_id"], r["kind"]) for r in _receipts()] == [(draft, "delivered")]
    again = await _read(run, run.thread_id)
    assert "standards" not in again and len(_receipts()) == 1
    assert "revision_sent" in (await _read(run, run.thread_id, draft))["standards"]["files"][0]


async def test_a_start_with_a_pending_trial_records_trial_and_receipt_together(isolated_db, tmp_path, monkeypatch):
    from dataclasses import replace

    from core.skill_scanning import scan_scope
    from tests.test_lesson_delivery import _row

    run = Run(tmp_path, monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    _standards(tmp_path, monkeypatch)
    draft, *_ = await _steps(run)
    row = _row(tmp_path, 1, target_file="skills/ship/SKILL.md")
    lesson = replace(row.trial.lesson, case_metadata={
        "target_file": "skills/ship/SKILL.md", "target_section": "Drafting"})
    row = replace(row, trial=replace(row.trial, lesson=lesson))
    workspace = tmp_path / "workspace"
    monkeypatch.setattr("tools.sandbox_config._STATIC_ALLOWED_RW", [workspace.resolve(), tmp_path.resolve()])
    included = scan_scope(workspace, "workspace", "workspace")
    monkeypatch.setattr("core.skills_registry.trial_delivery_rows", lambda **_kwargs: ([row], included))
    monkeypatch.setattr("core.lesson_delivery.draw", lambda *_: "with")

    started = await run.update("start", {"node_id": draft, "expected_revision": run.revision(draft)})

    assert started["trial_lessons"] and started["standards"]["files"][0]["text"] == "Be careful.\n"
    assert [r["kind"] for r in _receipts()] == ["delivered"]
    assert run.rows("SELECT variant FROM guidance_loads WHERE node_id=?", draft) == [{"variant": "with"}]


async def test_the_request_path_pays_for_standards_only_when_something_is_owed(
    isolated_db, tmp_path, monkeypatch, capsys,
):
    """Scale budget for the request-path attach (#3792 review): SQL statements, measured.

    A SQLite trace callback on the plan tool's pooled connection counts every statement each call
    runs, and a spy on ``deliver_alone`` counts the slice the standards attach itself pays.
    (a) is a selected step whose workflow has no standards file, (c) the doer's first status read
    delivering the text, (b) every read and node-named plan call after that. The steady calls pay
    the cheap receipts answer; only the first delivery pays the full resolution, and its receipts
    cost one short write transaction. Every number prints with ``-s``; the return quotes them.
    """
    import tools.plans as plan_tools

    from core import step_standards_attach as sa
    from tests import test_workflow_runs as workflow_run_tests

    real_fts = workflow_run_tests._init_messages_fts
    fts_ready = [False]

    def init_fts_once(db):  # two runs share one database; the FTS tables exist after the first
        if not fts_ready[0]:
            fts_ready[0] = True
            real_fts(db)

    real_open_turn = workflow_run_tests.open_turn
    turn_ids = iter(("turn-quiet", "turn-loud"))

    def open_unique_turn(db, thread_id, turn_id: str = "turn-1"):
        return real_open_turn(db, thread_id, next(turn_ids))  # active_turns.id is one table for both

    monkeypatch.setattr(workflow_run_tests, "_init_messages_fts", init_fts_once)
    monkeypatch.setattr(workflow_run_tests, "open_turn", open_unique_turn)

    statements: list[str] = []
    tracing = [True]
    real_get_db = plan_tools.get_db

    def traced_get_db():
        db = real_get_db()
        db.set_trace_callback(statements.append if tracing[0] else None)
        return db

    monkeypatch.setattr(plan_tools, "get_db", traced_get_db)
    attaches: list[list[str]] = []
    real_deliver = sa.deliver_alone

    def spy_deliver(db, facts, **kwargs):
        mark = len(statements)
        real_deliver(db, facts, **kwargs)
        attaches.append(statements[mark:])

    monkeypatch.setattr(sa, "deliver_alone", spy_deliver)

    def activate(run, node):
        db = get_db()
        try:
            admission.activate(node, expected_revision=run.revision(node), actor_id=run.thread_id,
                               provenance="test.standards", db=db)
            db.commit()
        finally:
            db.close()

    async def measure(coro):
        start, drawn = len(statements), len(attaches)
        reply = await coro
        return reply, statements[start:], attaches[drawn:]

    async def follow_up(run, node):
        reply = await run.update("add_follow_up", {
            "node_id": node, "expected_revision": run.revision(node), "title": "Later cleanup",
            "acceptance_criteria": "Cleanup recorded", "size": "S"})
        assert not str(reply).startswith("Error"), reply
        return reply

    # (a) the doer runs a step whose workflow has no standards file anywhere.
    quiet = Run(tmp_path / "quiet", monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    quiet_draft, *_ = await _steps(quiet)
    activate(quiet, quiet_draft)
    a_reply, a_status, a_status_att = await measure(_read(quiet, quiet.thread_id))
    a_watch, a_call, a_call_att = await measure(follow_up(quiet, quiet_draft))
    assert "standards" not in a_reply and "standards" not in a_watch

    # the same step with a registered standards file: (c) the first delivery, (b) everything after.
    loud = Run(tmp_path / "loud", monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    _standards(tmp_path / "loud", monkeypatch)
    loud_draft, *_ = await _steps(loud)
    activate(loud, loud_draft)
    c_reply, c_status, c_status_att = await measure(_read(loud, loud.thread_id))
    assert c_reply["standards"]["files"][0]["text"] == "Be careful.\n"
    b_reply, b_status, b_status_att = await measure(_read(loud, loud.thread_id))
    b_watch, b_call, b_call_att = await measure(follow_up(loud, loud_draft))
    assert "standards" not in b_reply and "standards" not in b_watch
    assert [r["kind"] for r in _receipts() if r["node_id"] == loud_draft] == ["delivered"]

    tracing[0] = False
    await _read(loud, loud.thread_id)  # clears the trace callback from the pooled connection

    def write_window(stmts):
        """The statements of the transaction that wrote the receipts, inclusive of BEGIN and COMMIT."""
        insert = next(i for i, s in enumerate(stmts)
                      if s.strip().upper().startswith("INSERT INTO STEP_STANDARDS_RECEIPTS"))
        begin = next(j for j in reversed(range(insert)) if stmts[j].upper().startswith("BEGIN"))
        commit = next(j for j in range(insert + 1, len(stmts)) if stmts[j].upper().startswith("COMMIT"))
        return stmts[begin:commit + 1]

    window = write_window(c_status)
    assert len(window) == 4  # BEGIN, the receipt re-read under the lock, the INSERT, COMMIT
    for label, att in (("status", b_status_att), ("node-named call", b_call_att)):
        assert len(att) == 1, label          # one attach, and it answered from receipts alone
    assert [s.split("(")[0] for s in b_call_att[0]] == [s.split("(")[0] for s in b_status_att[0]]
    assert len(b_status) <= len(a_status) + 2
    assert len(c_status) - len(b_status) >= len(window)

    with capsys.disabled():
        print(f"\nplan_read status: no standards {len(a_status)} stmts (attach {len(a_status_att[0])}), "
              f"delivered {len(b_status)} (attach {len(b_status_att[0])}), "
              f"first delivery {len(c_status)} (attach {len(c_status_att[0])}, write tx {len(window)})")
        print(f"node-named plan call (add_follow_up on the running step): "
              f"no standards {len(a_call)} stmts (attach {len(a_call_att[0])}), "
              f"delivered {len(b_call)} stmts (attach {len(b_call_att[0])})")
        print("write tx statements:", " | ".join(s.split("(")[0].strip()[:48] for s in window))


def _hold_write_lock(path, seconds):
    """Hold SQLite's write lock from a second connection for ``seconds``; returns once it is held."""
    import threading
    import time

    held = threading.Event()

    def hold():
        conn = sqlite3.connect(path, timeout=5, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            held.set()
            time.sleep(seconds)
            conn.execute("ROLLBACK")
        finally:
            conn.close()

    thread = threading.Thread(target=hold)
    thread.start()
    assert held.wait(5)
    return thread


async def test_a_first_read_waits_for_the_write_lock_and_then_delivers(isolated_db, tmp_path, monkeypatch, capsys):
    """Design 7.6: the doer's first read writes a receipt, so it queues behind another writer.

    The wait is the other writer's hold, bounded by the connection's busy timeout; the read neither
    fails nor delivers twice. The measured wait is printed with ``-s`` and recorded in the return.
    """
    import time

    from infra.database import CONNECTION_BUSY_TIMEOUT_MS

    run = Run(tmp_path, monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    _standards(tmp_path, monkeypatch)
    draft, *_ = await _steps(run)
    db = get_db()
    try:
        admission.activate(draft, expected_revision=run.revision(draft), actor_id=run.thread_id,
                           provenance="test.standards", db=db)
        db.commit()
        path = db.execute("PRAGMA database_list").fetchone()["file"]
    finally:
        db.close()
    hold_seconds = 0.3
    holder = _hold_write_lock(path, hold_seconds)
    began = time.monotonic()
    first = await _read(run, run.thread_id)
    waited_ms = (time.monotonic() - began) * 1000
    holder.join()

    assert first["standards"]["files"][0]["text"] == "Be careful.\n"
    assert [(r["node_id"], r["kind"]) for r in _receipts()] == [(draft, "delivered")]
    assert hold_seconds * 1000 * 0.5 <= waited_ms < CONNECTION_BUSY_TIMEOUT_MS
    with capsys.disabled():
        print(f"\nfirst-read wait behind a {hold_seconds * 1000:.0f} ms write hold: {waited_ms:.0f} ms")

    began = time.monotonic()
    await _read(run, run.thread_id)
    quiet_ms = (time.monotonic() - began) * 1000
    with capsys.disabled():
        print(f"read after delivery, no contention: {quiet_ms:.0f} ms")
