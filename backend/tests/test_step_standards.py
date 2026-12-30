"""Standards files delivered with a workflow step, and their receipts."""
import sqlite3

import pytest

from core import step_standards as ss
from core import step_standards_attach as sa
from core.lesson_delivery import start_trials
from core.step_standards_attach import attach_at_call, attach_at_own_read
from infra.schema import SCHEMA_SQL
from tests.plan_writer_authorizer import raw_plan_seed


@pytest.fixture
def db():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA_SQL)
    yield connection
    connection.close()


@pytest.fixture
def env(tmp_path, monkeypatch, db):
    """One workspace root holding ship.md; every file is registered to the lead 'lead'."""
    root = tmp_path / "ws"
    (root / "shared" / "standards").mkdir(parents=True)
    monkeypatch.setattr(ss, "_scope_roots", lambda _db, owner: [("workspace", "workspace", root)])
    monkeypatch.setattr("registry.instruction_owners.recorded_owner", lambda path, db: "lead")
    monkeypatch.setattr("registry.instruction_owners.workflow_owner", lambda file, db, workflows=None: None)
    monkeypatch.setattr("registry.instruction_owners.get_scope_coordinator", lambda *_a, **_k: "lead")
    monkeypatch.setattr("plans.public.node_owner_thread", lambda node_id, db=None: "doer")
    return root


def _node_row(db, node="n1", ref="ship"):
    with raw_plan_seed(db):
        db.execute(
            "INSERT INTO plan_nodes (id,plan_id,order_key,kind,title,acceptance_criteria,state,commitment_id,"
            "requirements_revision,revision,created_at,updated_at,workflow_ref,workflow_step) "
            "VALUES (?, 'plan', 1, 'task', 't', 'c', 'pending', 'c', 1, 1, 't', 't', ?, 'draft')", (node, ref))
    db.commit()
    return node


def _write(root, text="Be careful.\n", name="ship"):
    path = root / "shared" / "standards" / f"{name}.md"
    path.write_text(text)
    return path


def _receipts(db):
    return [tuple(r) for r in db.execute(
        "SELECT kind, error IS NOT NULL FROM step_standards_receipts ORDER BY created_at, id")]


def test_no_files_changes_nothing(db, env):
    node = _node_row(db)
    facts: dict = {}
    sa.deliver_alone(db, facts, thread_id="doer", node_id=node)
    assert facts == {} and _receipts(db) == []


def test_not_a_workflow_step_changes_nothing(db, env):
    _write(env)
    node = _node_row(db, ref=None)
    facts: dict = {}
    sa.deliver_alone(db, facts, thread_id="doer", node_id=node)
    assert facts == {} and _receipts(db) == []


def test_delivers_whole_text_once_then_lists_revision(db, env):
    path = _write(env)
    node = _node_row(db)
    first: dict = {}
    sa.deliver_alone(db, first, thread_id="doer", node_id=node)
    [entry] = first["standards"]["files"]
    assert entry["text"] == "Be careful.\n" and entry["path"] == str(path)
    assert _receipts(db) == [("delivered", 0)]
    again: dict = {}
    sa.deliver_alone(db, again, thread_id="doer", node_id=node)
    [later] = again["standards"]["files"]
    assert "text" not in later and "revision_sent" in later and "changed_since" not in later
    assert _receipts(db) == [("delivered", 0)]


def test_changed_file_is_flagged_not_resent(db, env):
    path = _write(env)
    node = _node_row(db)
    sa.deliver_alone(db, {}, thread_id="doer", node_id=node)
    path.write_text("Different.\n")
    facts: dict = {}
    sa.attach_listing(db, facts, thread_id="doer", node_id=node)
    [entry] = facts["standards"]["files"]
    assert "changed_since" in entry and "text" not in entry


def test_path_guard_delivers_nothing(db, env):
    (env / "context").mkdir()
    (env / "context" / "PROJECT.md").write_text("secret")
    node = _node_row(db, ref="../../context/PROJECT")
    facts: dict = {}
    sa.deliver_alone(db, facts, thread_id="doer", node_id=node)
    assert facts == {} and _receipts(db) == []


def test_unowned_file_is_not_attached_and_has_no_receipt(db, env, monkeypatch):
    _write(env)
    monkeypatch.setattr("registry.instruction_owners.recorded_owner", lambda path, db: "someone-else")
    node = _node_row(db)
    facts: dict = {}
    sa.deliver_alone(db, facts, thread_id="doer", node_id=node)
    assert "text" not in str(facts) and facts["standards"]["not_attached"]
    assert _receipts(db) == []


def test_unowned_file_leaves_due_reads_alone(db, env, monkeypatch):
    _write(env)
    monkeypatch.setattr("registry.instruction_owners.recorded_owner", lambda path, db: "someone-else")
    node = _node_row(db)
    facts: dict = {}
    sa.deliver_alone(db, facts, thread_id="doer", node_id=node, only_due=True)
    assert facts == {} and _receipts(db) == []       # the owner check still runs, and still owes nothing


def test_unreadable_file_is_reported_and_receipted_named(db, env):
    _write(env).write_bytes(b"\xff\xfe\x00bad")
    node = _node_row(db)
    facts: dict = {}
    sa.deliver_alone(db, facts, thread_id="doer", node_id=node)
    assert facts["standards"]["errors"]
    assert _receipts(db) == [("named", 1)]
    again: dict = {}
    sa.deliver_alone(db, again, thread_id="doer", node_id=node)
    assert again == {} and len(_receipts(db)) == 1   # the receipted error is not repeated on later reads
    _write(env)                                      # a later revision becomes readable again
    fixed: dict = {}
    sa.deliver_alone(db, fixed, thread_id="doer", node_id=node, only_due=True)
    assert fixed["standards"]["files"][0]["text"] == "Be careful.\n"   # the cheap answer still owes it
    assert _receipts(db) == [("named", 1), ("delivered", 0)]


def test_oversized_file_is_named_not_cut(db, env):
    _write(env, "x " * 40000)
    node = _node_row(db)
    facts: dict = {}
    sa.deliver_alone(db, facts, thread_id="doer", node_id=node)
    assert facts["standards"]["named"] and "files" not in facts["standards"]
    assert _receipts(db) == [("named", 0)]
    again: dict = {}
    sa.deliver_alone(db, again, thread_id="doer", node_id=node, only_due=True)
    assert again == {}                               # the receipted note is not repeated on later calls
    listed: dict = {}
    sa.deliver_alone(db, listed, thread_id="doer", node_id=node)
    [entry] = listed["standards"]["files"]           # a named read of the step lists the path only
    assert entry["path"].endswith("ship.md") and "note" not in entry and "text" not in entry
    assert _receipts(db) == [("named", 0)]


def test_receipt_write_failure_is_reported_not_raised(db, env, monkeypatch):
    _write(env)
    node = _node_row(db)

    def boom(*_a, **_k):
        raise sqlite3.OperationalError("locked")

    monkeypatch.setattr(ss, "_insert", boom)
    facts: dict = {}
    sa.deliver_alone(db, facts, thread_id="doer", node_id=node)
    assert facts["receipt_error"] and facts["standards"]["files"][0]["text"]
    assert _receipts(db) == []


def test_overlapping_calls_write_once(db, env):
    _write(env)
    node = _node_row(db)
    a, b = {}, {}
    first = ss.StepStandards(db, a, thread_id="doer", node_id=node)
    second = ss.StepStandards(db, b, thread_id="doer", node_id=node)
    first.prepare(); second.prepare()
    first.finish(); second.finish()
    assert _receipts(db) == [("delivered", 0)]


def _drawn(db, env, monkeypatch):
    """A step with a standards file and one pending trial, drawn into the ``with`` half."""
    from tests.test_lesson_delivery import _node, _resolved, _trial

    _write(env)
    node = _node_row(db, _node("with"))
    _resolved(monkeypatch, [_trial()])
    standards = ss.StepStandards(db, {}, thread_id="doer", node_id=node)
    assert standards.prepare()
    return node, standards


def test_receipt_and_trial_are_written_in_one_draw_transaction(db, env, monkeypatch):
    node, standards = _drawn(db, env, monkeypatch)
    seen = []
    real = standards.in_trial_draw

    def watch(delivered):
        write = real(delivered)
        seen.append(write is not None)
        return write

    assert len(start_trials(db, thread_id="doer", node_id=node, extra=watch)) == 1
    assert seen == [True]
    assert _receipts(db) == [("delivered", 0)]
    assert db.execute("SELECT variant FROM guidance_loads WHERE node_id=?", (node,)).fetchone()[0] == "with"
    standards.finish()                      # nothing left to write
    assert _receipts(db) == [("delivered", 0)]


def test_a_failure_after_the_receipt_insert_rolls_back_receipt_and_trial_together(db, env, monkeypatch):
    node, standards = _drawn(db, env, monkeypatch)
    real = standards.in_trial_draw

    def fail_after_the_receipt(delivered):
        write = real(delivered)

        def run(tx):
            write(tx)
            assert tx.execute("SELECT COUNT(*) FROM step_standards_receipts").fetchone()[0] == 1
            raise sqlite3.OperationalError("disk full")
        return run

    with pytest.raises(sqlite3.OperationalError):
        start_trials(db, thread_id="doer", node_id=node, extra=fail_after_the_receipt)
    assert _receipts(db) == []
    assert db.execute(
        "SELECT COUNT(*) FROM guidance_loads WHERE node_id=? AND variant IS NOT NULL", (node,),
    ).fetchone()[0] == 0
    standards.trial_draw_failed()
    facts: dict = {}
    again = ss.StepStandards(db, facts, thread_id="doer", node_id=node)
    again.prepare()
    again.finish()                          # the doer is told the text, and a retry can still record it
    assert facts["standards"]["files"][0]["text"] and _receipts(db) == [("delivered", 0)]


def test_recorded_trials_count_against_the_reply_budget(db, env, monkeypatch):
    """The draw returns already-recorded lessons without consulting in_trial_draw: finish must still
    size the standards against the reply that carries them, so the text is named, never squeezed in."""
    from core.step_standards_attach import run_with_standards
    from tests.test_lesson_delivery import _node, _resolved, _trial

    node = _node_row(db, _node("with"))
    trial = _trial(payload="- trial (trial, unproven): " + "check the ledger twice. " * 410 + "(SKILL.md)")
    _resolved(monkeypatch, [trial])
    assert start_trials(db, thread_id="doer", node_id=node)      # an earlier start recorded the trial
    _write(env, "Rule. " * 1300)                                 # text that fits alone but not beside the lesson
    facts: dict = {}
    lessons = run_with_standards(
        db, facts, thread_id="doer", node_id=node,
        draw=lambda extra: start_trials(db, thread_id="doer", node_id=node, extra=extra),
    )
    assert lessons and len(str(lessons)) > 3000
    facts["trial_lessons"] = lessons                             # as _attach does after the delivery
    assert facts["standards"]["named"] and "text" not in str(facts["standards"])
    assert _receipts(db) == [("named", 0)]                       # named once, never delivered over budget


def test_first_read_after_wake_delivers_then_lists(db, env, monkeypatch):
    _write(env)
    node = _node_row(db)
    monkeypatch.setattr("plans.public.attributed_selection", lambda _db, _t: {"node_id": node})
    section: dict = {"section": "later", "rows": []}
    attach_at_own_read(db, section, thread_id="doer", node_id=None)
    assert "standards" not in section and _receipts(db) == []   # a page that shows no current task sends nothing
    first: dict = {"current_task": {"id": node}}                # the status page names the step the doer runs
    attach_at_own_read(db, first, thread_id="doer", node_id=None)
    assert first["standards"]["files"][0]["text"]
    status: dict = {"current_task": {"id": node}}
    attach_at_own_read(db, status, thread_id="doer", node_id=None)
    assert "standards" not in status          # status read carries nothing once sent
    step: dict = {}
    attach_at_own_read(db, step, thread_id="doer", node_id=node)
    assert "revision_sent" in step["standards"]["files"][0]
    assert _receipts(db) == [("delivered", 0)]


def test_plan_call_on_attributed_step_delivers_once(db, env, monkeypatch):
    _write(env)
    node = _node_row(db)
    monkeypatch.setattr("plans.public.attributed_selection", lambda _db, _t: {"node_id": node})
    first: dict = {}
    attach_at_call(db, first, thread_id="doer", node_id=node)
    assert first["standards"]["files"][0]["text"]
    second: dict = {}
    attach_at_call(db, second, thread_id="doer", node_id=node)
    assert second == {}
    other: dict = {}
    attach_at_call(db, other, thread_id="doer", node_id="not-mine")
    assert other == {}


def test_worker_read_lists_but_never_delivers(db, env, monkeypatch):
    _write(env)
    node = _node_row(db)
    monkeypatch.setattr("plans.public.attributed_selection", lambda _db, _t: None)
    facts: dict = {}
    attach_at_own_read(db, facts, thread_id="worker", node_id=node)
    assert "text" not in str(facts) and facts["standards"]["files"][0]["path"].endswith("ship.md")
    assert _receipts(db) == []


def _boom(*_a, **_k):
    raise RuntimeError("forced")


def test_failed_delivery_tells_the_doer_and_writes_no_receipt(db, env, monkeypatch):
    from core.step_standards_reply import STANDARDS_ERROR
    _write(env)
    node = _node_row(db)
    monkeypatch.setattr(ss, "resolve_files", _boom)
    facts: dict = {}
    sa.deliver_alone(db, facts, thread_id="doer", node_id=node)
    assert facts == {"standards_error": STANDARDS_ERROR} and _receipts(db) == []
    assert str(env) not in STANDARDS_ERROR


def test_failed_due_delivery_tells_the_doer(db, env, monkeypatch):
    from core.step_standards_reply import STANDARDS_ERROR
    _write(env)
    node = _node_row(db)
    monkeypatch.setattr(ss, "resolve_files", _boom)
    facts: dict = {}
    sa.deliver_alone(db, facts, thread_id="doer", node_id=node, only_due=True)
    assert facts == {"standards_error": STANDARDS_ERROR} and _receipts(db) == []


def test_failed_prepare_in_a_draw_tells_the_doer_and_the_draw_still_runs(db, env, monkeypatch):
    from core.step_standards_reply import STANDARDS_ERROR
    _write(env)
    node = _node_row(db)
    monkeypatch.setattr(ss, "resolve_files", _boom)
    facts: dict = {}
    result = sa.run_with_standards(db, facts, thread_id="doer", node_id=node, draw=lambda extra: ["drawn", extra])
    assert result == ["drawn", None]
    assert facts == {"standards_error": STANDARDS_ERROR}


def test_failed_prepare_on_a_plain_task_says_nothing(db, env, monkeypatch):
    _write(env)
    node = _node_row(db, ref=None)
    monkeypatch.setattr(ss, "resolve_files", _boom)
    facts: dict = {}
    result = sa.run_with_standards(db, facts, thread_id="doer", node_id=node, draw=lambda extra: "ok")
    assert result == "ok" and facts == {}


def test_failed_plan_call_attribution_tells_the_doer(db, env, monkeypatch):
    from core.step_standards_reply import STANDARDS_ERROR
    _write(env)
    node = _node_row(db)
    monkeypatch.setattr(sa, "may_owe", _boom)
    facts: dict = {}
    attach_at_call(db, facts, thread_id="doer", node_id=node)
    assert facts == {"standards_error": STANDARDS_ERROR}


def test_the_failure_notice_adds_nothing_when_its_own_probe_fails(db, env, monkeypatch):
    _write(env)
    node = _node_row(db)
    monkeypatch.setattr(sa, "candidate_files", _boom)
    facts: dict = {"keep": 1}
    sa._tell_failed(db, facts, node)
    assert facts == {"keep": 1}


def test_failed_finish_in_a_draw_tells_the_doer_and_returns_the_draw(db, env, monkeypatch):
    from core.step_standards_reply import STANDARDS_ERROR
    _write(env)
    node = _node_row(db)
    monkeypatch.setattr(ss.StepStandards, "finish", _boom)
    facts: dict = {}
    result = sa.run_with_standards(db, facts, thread_id="doer", node_id=node, draw=lambda extra: "ok")
    assert result == "ok" and facts == {"standards_error": STANDARDS_ERROR} and _receipts(db) == []


def test_failed_own_read_attribution_tells_the_doer(db, env, monkeypatch):
    from core.step_standards_reply import STANDARDS_ERROR
    _write(env)
    node = _node_row(db)
    monkeypatch.setattr(sa, "may_owe", _boom)
    by_id: dict = {}
    attach_at_own_read(db, by_id, thread_id="doer", node_id=node)
    assert by_id == {"standards_error": STANDARDS_ERROR}
    status: dict = {"current_task": {"id": node}}
    attach_at_own_read(db, status, thread_id="doer", node_id=None)
    assert status["standards_error"] == STANDARDS_ERROR
    no_task: dict = {"section": "later", "rows": []}
    attach_at_own_read(db, no_task, thread_id="doer", node_id=None)
    assert no_task == {"section": "later", "rows": []}             # no step is known, so nothing is said


def test_a_later_delivery_in_the_same_reply_clears_the_failure_notice(db, env, monkeypatch):
    """The start's delivery fails once; the plan call's own attempt on the same reply then sends the text."""
    from core.step_standards_reply import STANDARDS_ERROR
    _write(env)
    node = _node_row(db)
    monkeypatch.setattr("plans.public.attributed_selection", lambda _db, _t: {"node_id": node})
    real, calls = ss.resolve_files, []

    def fails_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("forced")
        return real(*args, **kwargs)

    monkeypatch.setattr(ss, "resolve_files", fails_once)
    reply: dict = {}
    sa.run_with_standards(db, reply, thread_id="doer", node_id=node, draw=lambda extra: None)
    assert reply == {"standards_error": STANDARDS_ERROR}
    attach_at_call(db, reply, thread_id="doer", node_id=node)
    assert "standards_error" not in reply and reply["standards"]["files"][0]["text"]
    assert _receipts(db) == [("delivered", 0)]
