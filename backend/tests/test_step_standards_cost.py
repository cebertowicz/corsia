"""Measured scale of the standards attach on the plan tool's request path (#3792).

Composition as in ``test_step_standards_composed``: the real plan tool, real selection, the file
registered through the registry. A SQLite trace callback counts the SQL statements each call runs;
the numbers are the PR's scale budget and print with ``-s``.
"""
import pytest

from infra.database import get_db
from plans import admission
from tests.test_step_standards_composed import _receipts, _read, _standards, _steps
from tests.test_workflow_runs import SHIP_BODY, SHIP_STEPS, Run

pytestmark = pytest.mark.asyncio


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


