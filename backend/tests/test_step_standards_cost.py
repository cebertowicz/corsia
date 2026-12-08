"""Measured scale of the standards attach on the plan tool's request path (#3792).

Composition as in ``test_step_standards_composed``: the real plan tool, real selection, the file
registered through the registry. A SQLite trace callback on the plan tool's pooled connection
counts every statement the plan tool's own operation runs. ``added`` is every statement the
standards code runs inside that operation: the plan tool's two entry points whole (so finding the
doer's step is counted, not only the delivery), and the trial draw's standards wrapper less the
draw itself. A call's total less ``added`` is what it costs without this change. The numbers are
the PR's scale budget and print with ``-s``.
"""
import threading

import pytest

from infra.database import get_db
from plans import admission
from tests.test_step_standards_composed import _receipts, _read, _standards, _steps
from tests.test_workflow_runs import SHIP_BODY, SHIP_STEPS, Run

pytestmark = pytest.mark.asyncio


class _Cost:
    def __init__(self, reply, stmts: list[str], added: int, asked_selection: bool) -> None:
        self.reply, self.stmts, self.total, self.added, self.asked_selection = (
            reply, stmts, len(stmts), added, asked_selection)

    def __str__(self) -> str:
        return f"{self.total} stmts, {self.added} added" + (", selection read" if self.asked_selection else "")


class _Trace:
    """Counts the plan tool's SQL statements, and those the standards code runs among them."""

    def __init__(self, monkeypatch) -> None:
        import tools.plans as plan_tools

        from core import step_standards_attach as sa
        from tests import test_workflow_runs as workflow_run_tests

        real_fts, fts_ready = workflow_run_tests._init_messages_fts, [False]

        def init_fts_once(db):  # the runs share one database; the FTS tables exist after the first
            if not fts_ready[0]:
                fts_ready[0] = True
                real_fts(db)

        real_open_turn, turns = workflow_run_tests.open_turn, iter(("turn-plain", "turn-quiet", "turn-loud"))

        def open_unique_turn(db, thread_id, turn_id: str = "turn-1"):
            return real_open_turn(db, thread_id, next(turns))  # active_turns.id is one table for all

        monkeypatch.setattr(workflow_run_tests, "_init_messages_fts", init_fts_once)
        monkeypatch.setattr(workflow_run_tests, "open_turn", open_unique_turn)

        self.statements: list[str] = []
        self.tracing = True
        self._added: list[int] = []
        self.added_text: list[str] = []      # the statements the two plan-tool entry points ran, in order
        self._selection_reads = 0
        real_get_db = plan_tools.get_db
        operation = threading.local()

        def record(statement: str) -> None:
            # The callback stays on its pooled connection after the operation ends. The same tool call's
            # other database jobs (the registry's thread load, the restart hold, the update reminder) run
            # on whichever pool thread is free, so counting them would make a total depend on which
            # threads earlier tests left alive and which of their connections were already traced.
            if getattr(operation, "depth", 0):
                self.statements.append(statement)

        def traced_get_db():
            db = real_get_db()
            db.set_trace_callback(record if self.tracing else None)
            return db

        def in_operation(real):
            def run(*args, **kwargs):
                operation.depth = getattr(operation, "depth", 0) + 1
                try:
                    return real(*args, **kwargs)
                finally:
                    operation.depth -= 1

            return run

        monkeypatch.setattr(plan_tools, "get_db", traced_get_db)
        for name in ("_current_operation", "_mutation_operation"):
            monkeypatch.setattr(plan_tools, name, in_operation(getattr(plan_tools, name)))
        for name in ("attach_at_own_read", "attach_at_call"):
            monkeypatch.setattr(plan_tools, name, self._counted(getattr(plan_tools, name)))
        real_doing, real_with_standards = sa._doing, sa.run_with_standards

        def spy_doing(*args):
            self._selection_reads += 1
            return real_doing(*args)

        def spy_with_standards(db, facts, *, draw, **kwargs):
            mark, inner = len(self.statements), [0]

            def timed_draw(extra):
                start = len(self.statements)
                try:
                    return draw(extra)
                finally:
                    inner[0] = len(self.statements) - start

            try:
                return real_with_standards(db, facts, draw=timed_draw, **kwargs)
            finally:
                self._added.append(len(self.statements) - mark - inner[0])

        monkeypatch.setattr(sa, "_doing", spy_doing)
        monkeypatch.setattr(sa, "run_with_standards", spy_with_standards)

    def _counted(self, real):
        def spy(*args, **kwargs):
            mark = len(self.statements)
            try:
                return real(*args, **kwargs)
            finally:
                self._added.append(len(self.statements) - mark)
                self.added_text.extend(self.statements[mark:])

        return spy

    async def measure(self, coro) -> _Cost:
        start, at, asked = len(self.statements), len(self._added), self._selection_reads
        reply = await coro
        assert not str(reply).startswith("Error"), reply
        return _Cost(reply, self.statements[start:], sum(self._added[at:]), self._selection_reads > asked)

    def write_window(self, stmts: list[str]) -> list[str]:
        """The statements of the transaction that wrote the receipts, inclusive of BEGIN and COMMIT."""
        insert = next(i for i, s in enumerate(stmts)
                      if s.strip().upper().startswith("INSERT INTO STEP_STANDARDS_RECEIPTS"))
        begin = next(j for j in reversed(range(insert)) if stmts[j].upper().startswith("BEGIN"))
        commit = next(j for j in range(insert + 1, len(stmts)) if stmts[j].upper().startswith("COMMIT"))
        return stmts[begin:commit + 1]


def _activate(run, node):
    """Select a step outside the plan tool, so the doer's next read or call is the first to carry its standards."""
    db = get_db()
    try:
        admission.activate(node, expected_revision=run.revision(node), actor_id=run.thread_id,
                           provenance="test.standards", db=db)
        db.commit()
    finally:
        db.close()


def _follow_up(run, node):
    return run.update("add_follow_up", {
        "node_id": node, "expected_revision": run.revision(node), "title": "Later cleanup",
        "acceptance_criteria": "Cleanup recorded", "size": "S"})


def _start(run, node):
    return run.update("start", {"node_id": node, "expected_revision": run.revision(node)})


async def test_the_request_path_pays_for_standards_only_when_something_is_owed(
    isolated_db, tmp_path, monkeypatch, capsys,
):
    """Scale budget for the doer's reads and plan calls (#3792 review): SQL statements, measured.

    (a) is a selected step whose workflow has no standards file, (c) the doer's first status read
    delivering the text, (b) every read and plan call after that. A steady call asks only the cheap
    questions and never the facade's selection read; only a call that may owe something pays that
    read and the full resolution, and its receipts cost one short write transaction.
    """
    trace = _Trace(monkeypatch)

    plain = Run(tmp_path / "plain", monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    idle = await trace.measure(_read(plain, plain.thread_id))
    task = (await plain.update("add", {
        "title": "Tidy the shelf", "acceptance_criteria": "Shelf tidied", "size": "S", "intent": "A tidy shelf"}))["node"]
    await plain.update("start", {"node_id": task["id"], "expected_revision": plain.revision(task["id"])})
    no_step = await trace.measure(_read(plain, plain.thread_id))
    assert idle.added == 0 and no_step.added <= 1 and not no_step.asked_selection   # the task's own row says it is no step
    assert no_step.reply["current_task"]["id"] == task["id"]

    quiet = Run(tmp_path / "quiet", monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    quiet_draft, *_ = await _steps(quiet)
    _activate(quiet, quiet_draft)
    a_status = await trace.measure(_read(quiet, quiet.thread_id))
    a_node = await trace.measure(_read(quiet, quiet.thread_id, quiet_draft))
    a_call = await trace.measure(_follow_up(quiet, quiet_draft))
    for cost in (a_status, a_node, a_call):
        assert "standards" not in cost.reply and not cost.asked_selection
        assert cost.added <= 3          # the step's ref, its plan's owner, the owner's project: no file, so no more

    loud = Run(tmp_path / "loud", monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    _standards(tmp_path / "loud", monkeypatch)
    loud_draft, *_ = await _steps(loud)
    _activate(loud, loud_draft)
    c_status = await trace.measure(_read(loud, loud.thread_id))
    assert c_status.reply["standards"]["files"][0]["text"] == "Be careful.\n" and c_status.asked_selection
    b_status = await trace.measure(_read(loud, loud.thread_id))
    b_call = await trace.measure(_follow_up(loud, loud_draft))
    for cost in (b_status, b_call):
        assert "standards" not in cost.reply and not cost.asked_selection
        assert cost.added <= 4          # the three above and the step's receipts
    b_node = await trace.measure(_read(loud, loud.thread_id, loud_draft))    # lists the file and the revision sent
    assert "text" not in b_node.reply["standards"]["files"][0] and not b_node.asked_selection
    assert [r["kind"] for r in _receipts() if r["node_id"] == loud_draft] == ["delivered"]

    trace.tracing = False
    await _read(loud, loud.thread_id)  # clears the trace callback from the pooled connection

    window = trace.write_window(c_status.stmts)
    assert len(window) == 4  # BEGIN, the receipt re-read under the lock, the INSERT, COMMIT
    assert b_status.total - b_status.added == a_status.total - a_status.added   # the same read without this change

    with capsys.disabled():
        print(f"\nplan_read status: nothing selected {idle}; a task outside any workflow {no_step}")
        print(f"plan_read status: step with no standards file {a_status}; file delivered {b_status}; "
              f"first delivery {c_status} (write tx {len(window)})")
        print(f"plan call naming the running step (add_follow_up): no file {a_call}; delivered {b_call}")
        print(f"plan_read of the running step by id: no file {a_node}; delivered {b_node}")
        print("write tx statements:", " | ".join(s.split("(")[0].strip()[:48] for s in window))


async def test_a_start_through_the_plan_tool_pays_once_for_its_standards(
    isolated_db, tmp_path, monkeypatch, capsys,
):
    """Scale budget for the start itself: the text rides the trial draw, whose transaction takes the receipt."""
    trace = _Trace(monkeypatch)

    quiet = Run(tmp_path / "quiet", monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    quiet_draft, *_ = await _steps(quiet)
    a_start = await trace.measure(_start(quiet, quiet_draft))
    assert "standards" not in a_start.reply and a_start.added <= 6     # the draw's wrapper and the call's own check

    loud = Run(tmp_path / "loud", monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    _standards(tmp_path / "loud", monkeypatch)
    loud_draft, loud_next, *_ = await _steps(loud)
    c_start = await trace.measure(_start(loud, loud_draft))
    assert c_start.reply["standards"]["files"][0]["text"] == "Be careful.\n"
    b_status = await trace.measure(_read(loud, loud.thread_id))
    assert "standards" not in b_status.reply and not b_status.asked_selection and b_status.added <= 4
    # A call naming a step the caller is not doing, whose file it has not been sent: the receipts
    # cannot rule it out, so the selection read is paid, and it answers that nothing is owed here.
    waiting = await trace.measure(loud.update("edit", {
        "node_id": loud_next, "expected_revision": loud.revision(loud_next), "description": "Second pass"}))
    assert "standards" not in waiting.reply and waiting.asked_selection
    assert [r["node_id"] for r in _receipts()] == [loud_draft]

    trace.tracing = False
    await _read(loud, loud.thread_id)  # clears the trace callback from the pooled connection

    with capsys.disabled():
        print(f"\nplan_update start: step with no standards file {a_start}; first delivery {c_start}; "
              f"status read after it {b_status}")
        print(f"plan call naming a step not being done, its file not yet sent (edit): {waiting}")


async def test_a_file_the_owner_check_refuses_costs_the_full_answer_on_every_call(
    isolated_db, tmp_path, monkeypatch, capsys,
):
    """The one steady case that stays dear: receipts cannot prove a refused file owes nothing.

    A file in the standards folder that is not registered to the workflow's owner is never attached
    and never receipted, so each of the doer's reads and calls on that step asks the selection read
    and resolves the files again, and attaches nothing. Bounded by the step's three scopes.
    """
    trace = _Trace(monkeypatch)
    run = Run(tmp_path, monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    _standards(tmp_path, monkeypatch, register=False)
    draft, *_ = await _steps(run)
    _activate(run, draft)
    first = await trace.measure(_read(run, run.thread_id))
    again = await trace.measure(_read(run, run.thread_id))
    assert "standards" not in again.reply and again.asked_selection and _receipts() == []

    trace.tracing = False
    await _read(run, run.thread_id)  # clears the trace callback from the pooled connection

    with capsys.disabled():
        print(f"\nplan_read status, the step's only file refused by the owner check: first {first}; every later one {again}")
