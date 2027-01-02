"""A side run's one plan change: adding a follow-up to its page's task, which main's next break lists."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from types import SimpleNamespace

import pytest

from doc_feedback_helpers import add_person_comment, feedback_nodes, seed_document, seed_thread
from doceditor import page_breaks, page_claims, side_run_notes, side_run_progress
from infra.database import get_db, write_transaction
from page_claim_helpers import side_run_page
from prompts import comment_side_run as text

NOTE_WAKES = "SELECT content FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:page_news:%' ORDER BY rowid"
# The page task's ids as the instruction gives them, which is all a run that read nothing has.
IDS = re.compile(r'Your task for this page is ".*" \(task (\S+) in plan (\S+)\)\. Here is what it holds')


def _refusal(node_id: str, plan_id: str) -> str:
    return (f"A side run can read any task, but the only plan change it can make is adding a follow-up to its "
            f"page's task ({node_id} in plan {plan_id}). "
            "Leave any other plan change for your main run in your \"For the agent:\" note.")


@pytest.fixture
def started(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(page_claims, "start_side_run", calls.append)
    return calls


@pytest.fixture
def plan_tools(monkeypatch):
    """The real plan tools, run as the owner's thread; ``calls`` lists each call that reached one."""
    from tools import plans as tool_plans

    # The owner's thread as ``seed_thread`` writes it.
    monkeypatch.setattr(tool_plans, "_require_context",
                        lambda _kwargs: ("owner", {"user_id": "owner-token", "project_id": None}))
    calls: list[str] = []

    class Tools:
        async def execute(self, name, arguments):
            if name == "tool_call":
                name, arguments = arguments["name"], arguments["arguments"]
            calls.append(name)
            tool = {"plan_update": tool_plans.PlanUpdateTool, "plan_read": tool_plans.PlanReadTool}[name]()
            return await tool.execute(**arguments)

    return SimpleNamespace(tools=Tools(), calls=calls)


def _setup():
    db = get_db()
    try:
        _artifact, _root, page, fork_id = side_run_page(db)
        (busy,) = [str(node["id"]) for node in feedback_nodes(db, "owner") if str(node["id"]) != page]
        return page, busy, fork_id
    finally:
        db.close()


def _node(node_id: str):
    from plans import service

    db = get_db()
    try:
        return dict(service._node_row(db, node_id))
    finally:
        db.close()


def _ids(fork_id: str) -> tuple[str, str]:
    """The page task's node and plan ids, parsed from the run's instruction text."""
    from core.comment_side_run_runtime import _instruction

    db = get_db()
    try:
        instruction, _thread, _working_dir = _instruction(db, fork_id)
    finally:
        db.close()
    (ids,) = IDS.findall(instruction)
    return ids


def _add(plan_tools, fork_id: str, title: str, *, node_id: str | None = None, **overrides) -> dict:
    """An add_follow_up the way a run makes one: ids from its instruction, the revision from its own
    allowed read of the page's task. ``node_id`` aims it at another task instead."""
    page, plan_id = _ids(fork_id)
    read = json.loads(_call(plan_tools, fork_id, "plan_read", {"node_id": page}))
    return {"plan_id": plan_id, "mutation_id": uuid.uuid4().hex, "operation": "add_follow_up",
            "params": {"node_id": node_id or page, "expected_revision": read["revision"], "title": title,
                       "acceptance_criteria": "The index lists the page.", "size": "S", **overrides}}


def _call(plan_tools, fork_id: str, name: str, arguments: dict) -> str:
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from core.fork_tools import execute_fork_tool

    request = SimpleNamespace(fork_id=fork_id, thread_id="owner", working_dir="/workspace", turn_identity=None)
    return asyncio.run(execute_fork_tool(COMMENT_SIDE_RUN_KIND, request, plan_tools.tools, asyncio.Event(), name,
                                         arguments))


def test_a_follow_up_on_the_page_s_task_is_added_under_each_harness_s_name_and_kept_for_the_end(
        isolated_db, started, plan_tools):
    """Native and Codex call ``plan_update``, Claude Code ``mcp__corsia__plan_update``; any of them may
    wrap it in ``tool_call``. Each follow-up is an ordinary task after the page's task."""
    from core import comment_side_run_runtime as runtime

    page, _busy, fork_id = _setup()
    added = []
    for name, title in (("plan_update", "Index the page"), ("mcp__corsia__plan_update", "Link it from the plan"),
                        ("tool_call", "Tell the reviewers")):
        arguments = _add(plan_tools, fork_id, title)
        if name == "tool_call":
            arguments = {"name": "plan_update", "arguments": arguments}
        result = json.loads(_call(plan_tools, fork_id, name, arguments))
        created = result["follow_up"]
        assert created["title"] == title and _node(created["id"])["state"] == "pending"
        added.append((created["id"], title))
    assert plan_tools.calls == ["plan_read", "plan_update"] * 3
    assert runtime._follow_ups[fork_id] == added
    assert _node(page)["state"] != "done"  # the page's task stays where it was
    runtime._forget(fork_id)


def test_a_follow_up_on_any_other_task_is_refused_before_it_reaches_the_plan_and_any_task_can_be_read(
        isolated_db, started, plan_tools):
    from core import comment_side_run_runtime as runtime

    page, busy, fork_id = _setup()
    refusal = _refusal(page, _node(page)["plan_id"])
    assert _call(plan_tools, fork_id, "plan_update", _add(plan_tools, fork_id, "Elsewhere", node_id=busy)) == refusal
    assert plan_tools.calls == ["plan_read"] and fork_id not in runtime._follow_ups
    # Reading another task, or another thread's plan, reaches the plan tool as the main run's read does.
    assert busy in _call(plan_tools, fork_id, "plan_read", {"node_id": busy})
    _call(plan_tools, fork_id, "plan_read", {"node_id": page, "thread_id": "someone-else"})
    assert plan_tools.calls == ["plan_read"] * 3


def test_an_add_follow_up_whose_params_is_not_an_object_is_told_the_exact_call_and_writes_nothing(
        isolated_db, started, plan_tools):
    """A list of key names, or a string the tool could parse into params naming another task, never reaches the
    plan: the refusal is the call to make, at the task's current revision."""
    from core import comment_side_run_runtime as runtime

    page, busy, fork_id = _setup()
    node = _node(page)
    told = text.follow_up_call(node_id=page, plan_id=node["plan_id"], revision=node["revision"])
    before = _count_nodes()
    for params in (["acceptance_criteria", "expected_revision", "intent", "node_id", "size", "title"],
                   json.dumps({"node_id": busy, "expected_revision": _node(busy)["revision"], "title": "Elsewhere",
                               "acceptance_criteria": "x", "size": "S"})):
        arguments = {"plan_id": node["plan_id"], "mutation_id": uuid.uuid4().hex, "operation": "add_follow_up",
                     "params": params}
        assert _call(plan_tools, fork_id, "plan_update", arguments) == told
    assert plan_tools.calls == [] and _count_nodes() == before and fork_id not in runtime._follow_ups


def test_an_add_follow_up_on_another_task_still_gets_the_plan_refusal(isolated_db, started, plan_tools):
    page, busy, fork_id = _setup()
    arguments = _add(plan_tools, fork_id, "Elsewhere", node_id=busy)
    assert _call(plan_tools, fork_id, "plan_update", arguments) == _refusal(page, _node(page)["plan_id"])
    assert plan_tools.calls == ["plan_read"]


def _count_nodes() -> int:
    db = get_db()
    try:
        return db.execute("SELECT COUNT(*) FROM plan_nodes").fetchone()[0]
    finally:
        db.close()


def test_the_instruction_names_the_page_s_task_and_plan_by_the_ids_its_plan_calls_take(isolated_db, started):
    page, _busy, fork_id = _setup()
    assert _ids(fork_id) == (page, _node(page)["plan_id"])


def test_a_plan_change_naming_no_task_is_told_the_page_s_task_and_plan_ids(isolated_db, started, plan_tools):
    page, _busy, fork_id = _setup()
    assert _call(plan_tools, fork_id, "plan_update", {"operation": "edit"}) == _refusal(page, _node(page)["plan_id"])
    assert plan_tools.calls == []


def test_a_plan_refusal_whose_task_can_no_longer_be_read_is_the_page_gone_refusal(
        isolated_db, started, plan_tools, monkeypatch):
    from plans import public

    _page, _busy, fork_id = _setup()

    def gone(node_id, **_kwargs):
        raise public.PlanError(f"unknown plan node: {node_id}")

    monkeypatch.setattr(public, "get_node", gone)
    assert _call(plan_tools, fork_id, "plan_update", {"operation": "edit"}) == text.PAGE_GONE_REFUSAL
    assert plan_tools.calls == []


def test_every_other_plan_operation_is_refused(isolated_db, started, plan_tools):
    page, _busy, fork_id = _setup()
    node = _node(page)
    refusal = _refusal(page, node["plan_id"])
    for operation, params in (
            ("mark_done", {"node_id": page, "expected_revision": node["revision"], "evidence": "x",
                           "verification_result": "passed"}),
            ("edit", {"node_id": page, "expected_revision": node["revision"], "title": "Renamed"}),
            ("add", {"title": "New", "acceptance_criteria": "x", "size": "S", "parent_id": page}),
            ("accept_with_follow_up", {"node_id": page, "expected_revision": node["revision"], "title": "x",
                                       "acceptance_criteria": "x", "size": "S"})):
        arguments = {"plan_id": node["plan_id"], "mutation_id": uuid.uuid4().hex, "operation": operation,
                     "params": params}
        assert _call(plan_tools, fork_id, "plan_update", arguments) == refusal
    assert plan_tools.calls == []
    assert _node(page)["title"] == node["title"]
    read = _call(plan_tools, fork_id, "plan_read", {"node_id": page})
    assert plan_tools.calls == ["plan_read"] and page in read


def test_main_s_next_break_lists_the_follow_ups_after_the_run_s_end_and_after_a_stop(isolated_db, started):
    from core import comment_side_run_runtime as runtime

    page, _busy, fork_id = _setup()
    asyncio.run(runtime.record_step(fork_id, "add_follow_up", {"id": "f-1", "title": "Index the page"}))
    asyncio.run(runtime.record_step(fork_id, "add_follow_up", {"id": "f-2", "title": "Link it"}))
    asyncio.run(runtime.ended(fork_id, SimpleNamespace(raw_body="Done.")))
    assert fork_id not in runtime._follow_ups
    db = get_db()
    try:
        doc = side_run_progress.page_name(db, page)
        listed = text.FOLLOW_UPS_ADDED.format(page=doc, list="\n- f-1 “Index the page”\n- f-2 “Link it”")
        assert listed == (
            f"Your side run on {doc} added these follow-ups to your plan. They're ordinary tasks: keep them as "
            "they are, edit them, or close them with a reason: \n- f-1 “Index the page”\n- f-2 “Link it”")
        (row,) = db.execute("SELECT text FROM doc_page_news WHERE node_id=?", (page,)).fetchall()
        assert row[0].startswith("A side run of yours worked on ") and row[0].endswith("\n\n" + listed)
        page_breaks.on_break("owner", page, page_breaks.RELEASE)
        ((content,),) = db.execute(NOTE_WAKES).fetchall()
        assert listed in content
    finally:
        db.close()


def test_a_run_out_of_time_with_no_note_tells_a_busy_main_at_its_next_break(isolated_db, started, monkeypatch):
    """Cut off at its wall after its follow-up and before its note, with main on unrelated work: main hears
    nothing live, reads the end note before its next input, and its break says why the run stopped, what is
    still open and what was added."""
    from core import comment_side_run_runtime as runtime
    from infra.passive_changes import materialize_pending_digest

    monkeypatch.setattr("infra.passive_changes.clock_event", lambda *_args: None)
    page, _busy, fork_id = _setup()
    side_run_notes.start_comment_note(fork_id)
    monkeypatch.setitem(runtime._start_mode, fork_id, "warm")
    asyncio.run(runtime.record_step(fork_id, "add_follow_up", {"id": "f-1", "title": "Index the page"}))
    asyncio.run(runtime.failed(fork_id))
    db = get_db()
    try:
        doc = side_run_progress.page_name(db, page)
        still_open = side_run_progress.open_lines(db, page)
        assert still_open
        ((row,),) = db.execute("SELECT text FROM doc_page_news WHERE node_id=?", (page,)).fetchall()
        assert row.startswith(f"A side run of yours on {doc} ran out of its 30 minutes. What it wrote stays.")
        assert still_open in row
        assert row.endswith(text.follow_ups_added(doc, [("f-1", "Index the page")]))
        assert "It left this for you" not in row
        assert db.execute(NOTE_WAKES).fetchall() == []
        accepted = materialize_pending_digest(db, "owner")
        db.commit()
        (digest,) = db.execute("SELECT content FROM messages WHERE id=?", (accepted.message_id,)).fetchone()
        assert text.SIDE_RUN_ENDED.format(page=doc) in digest
        page_breaks.on_break("owner", page, page_breaks.RELEASE)
        ((content,),) = db.execute(NOTE_WAKES).fetchall()
        assert row in content
    finally:
        db.close()


def test_a_stop_at_a_limit_still_lists_the_follow_ups_in_a_row_of_their_own(isolated_db, started):
    """A limit has no end row (the break that unblocks the page tells it), so the line stands alone."""
    from core import comment_side_run_runtime as runtime
    from core.fork_failures import ForkUsageLimit

    page, _busy, fork_id = _setup()
    asyncio.run(runtime.record_step(fork_id, "add_follow_up", {"id": "f-1", "title": "Index the page"}))
    asyncio.run(runtime.failed(fork_id, ForkUsageLimit("limit")))
    db = get_db()
    try:
        assert page_claims.holder(db, page)["holder"] == "blocked"
        ((only,),) = db.execute("SELECT text FROM doc_page_news WHERE node_id=?", (page,)).fetchall()
        assert only == text.follow_ups_added(side_run_progress.page_name(db, page), [("f-1", "Index the page")])
    finally:
        db.close()


def test_main_on_related_work_hears_the_end_live_and_gets_the_follow_ups_line_alone(isolated_db, started):
    from plan_execution_helpers import open_turn

    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        add_person_comment(db, artifact_id)
        (node,) = feedback_nodes(db, "owner")
        db.execute("UPDATE doc_page_claims SET holder='fork', fork_id='fork-1' WHERE node_id=?", (node["id"],))
        db.commit()
        open_turn(db, "owner")
        with write_transaction(db, scope="test_release") as connection:
            page_claims.release_side_run(connection, "fork-1", note=None, writes=1, follow_ups=[("f-3", "Link it")])
        ((alone,),) = db.execute("SELECT text FROM doc_page_news").fetchall()
        assert alone == text.follow_ups_added(side_run_progress.page_name(db, node["id"]), [("f-3", "Link it")])
    finally:
        db.close()


def test_a_run_that_added_no_follow_ups_leaves_no_follow_ups_line(isolated_db, started):
    from core import comment_side_run_runtime as runtime

    page, _busy, fork_id = _setup()
    asyncio.run(runtime.ended(fork_id, SimpleNamespace(raw_body="Done.")))
    db = get_db()
    try:
        (row,) = db.execute("SELECT text FROM doc_page_news WHERE node_id=?", (page,)).fetchall()
        assert "follow-up" not in row[0]
        with write_transaction(db, scope="test_follow_ups") as connection:
            side_run_progress.add_news(connection, "owner", page, side_run_progress.news_text(None, "Doc", []))
        assert db.execute("SELECT COUNT(*) FROM doc_page_news").fetchone()[0] == 1
    finally:
        db.close()


def test_a_follow_up_stays_open_when_the_run_s_clean_end_marks_the_page_s_task_done(
        isolated_db, started, plan_tools):
    """A follow-up is a task of its own after the page's task, so marking that one done leaves it open."""
    from core import comment_side_run_runtime as runtime

    page, _busy, fork_id = _setup()
    created = json.loads(_call(plan_tools, fork_id, "plan_update", _add(plan_tools, fork_id, "Index the page")))
    follow_up = created["follow_up"]["id"]
    db = get_db()
    try:
        db.execute("UPDATE doc_feedback_batch_items SET answered_at='t' WHERE batch_id IN "
                   "(SELECT id FROM doc_feedback_batches WHERE delivered_node_id=?)", (page,))
        db.commit()
    finally:
        db.close()

    runtime._release(fork_id, None, 0)
    runtime._forget(fork_id)

    assert _node(page)["state"] in ("done", "accepted")
    assert _node(follow_up)["state"] == "pending"

