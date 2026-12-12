"""The comment side run: its kind, its scope, its instruction and its end (O3, O13, O14, O16, O33, O39)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from doc_feedback_helpers import add_comment, add_person_comment, feedback_nodes, seed_document, seed_thread
from doceditor import feedback_answered, feedback_batch_edits, feedback_batches, page_claims
from infra.database import get_db, write_transaction
from page_claim_helpers import person_reply, side_run_page
from plan_execution_helpers import open_turn
from prompts import comment_side_run as text
from tests.test_shared_document_ownership import ownership_scope as ownership_scope  # noqa: F401


@pytest.fixture
def started(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(page_claims, "start_side_run", calls.append)
    return calls


def _request(fork_id: str, working_dir: str = "/workspace") -> SimpleNamespace:
    return SimpleNamespace(fork_id=fork_id, thread_id="owner", working_dir=working_dir)


def _doc(fork_id: str) -> str:
    from doceditor.side_run_scope import page_of

    db = get_db()
    try:
        doc = page_of(db, fork_id)["doc"]
        assert doc and doc != "None"
        return doc
    finally:
        db.close()


def _person_edit(db, artifact_id: str) -> str:
    with write_transaction(db, scope="test_side_run_edit") as connection:
        batch_id = feedback_batch_edits.record_edit(
            connection, artifact_id=artifact_id, recipient_id="owner", author_kind="user",
            author_id=feedback_batches.USER_AUTHOR_ID, actor_display="Steve",
            path=Path("/workspace/shared/Design.md"), before=b"old\n", after=b"new\n",
        )
    feedback_batches.deliver_person_comment(db, [batch_id], artifact_id)
    return batch_id


# --- the kind (O3, O33 fix 1, condition 6) ------------------------------------------------------


def test_the_side_run_kind_has_no_plan_tools_and_no_other_writes():
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND

    assert COMMENT_SIDE_RUN_KIND.tool_allowlist == {
        "read_file", "list_dir", "glob", "grep", "edit_file", "multi_edit",
        "doc_comments_list", "doc_comment_create", "doc_comment_update",
    }
    assert not any(name.startswith("plan_") for name in COMMENT_SIDE_RUN_KIND.tool_allowlist)


def test_the_review_kind_is_unchanged():
    """Condition 6: building the side run touched nothing on the review kind."""
    from core import artifact_review_capture as capture
    from core.artifact_review_fork_kind import ARTIFACT_REVIEW_KIND, execute_review_tool
    from core.artifact_review_usage import bind_usage
    from core.checkpoint_fork_kind import FORK_STEP_LIMITS

    assert ARTIFACT_REVIEW_KIND.name == "artifact_review"
    assert ARTIFACT_REVIEW_KIND.tool_allowlist == {
        "read_file", "list_dir", "glob", "grep", "doc_comments_list", "doc_comment_create", "doc_feedback_send",
    }
    assert ARTIFACT_REVIEW_KIND.tool_refusal == (
        "Reviews can read files, but can write comments and feedback only on their requested document.")
    assert ARTIFACT_REVIEW_KIND.over_room_text == (
        "{excess} tokens over the remaining review room and was not sent; "
        "leave your comments and call doc_feedback_send now.")
    assert ARTIFACT_REVIEW_KIND.tool_executor is execute_review_tool
    assert ARTIFACT_REVIEW_KIND.step_limits is FORK_STEP_LIMITS
    assert ARTIFACT_REVIEW_KIND.end_handler is capture.review_end_handler
    assert ARTIFACT_REVIEW_KIND.limit_or_failure_handler is capture.review_limit_or_failure_handler
    assert ARTIFACT_REVIEW_KIND.usage_binder is bind_usage
    assert ARTIFACT_REVIEW_KIND.shutdown_handler is capture.preserve_on_shutdown
    assert ARTIFACT_REVIEW_KIND.provider_failure is capture.provider_failure


def test_a_plan_tool_or_another_write_is_refused_before_it_reaches_any_tool():
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from core.fork_tools import execute_fork_tool

    request = SimpleNamespace(fork_id="fork-1", thread_id="owner", working_dir="/workspace", turn_identity=None)
    for name, arguments in (("plan_update", {}), ("write_file", {"path": "x", "content": "y"}),
                            ("tool_call", {"name": "plan_update", "arguments": {}})):
        result = asyncio.run(execute_fork_tool(COMMENT_SIDE_RUN_KIND, request, None, asyncio.Event(), name, arguments))
        assert result == COMMENT_SIDE_RUN_KIND.tool_refusal
    # O40: a tool outside the allowlist gets the general line alone, whole.
    assert COMMENT_SIDE_RUN_KIND.tool_refusal == (
        "A side run can read files, and can change only its page and that page's comments.")


def test_the_over_room_line_says_1_token_and_2_tokens_and_the_older_kinds_are_byte_identical():
    """O40: this kind's plural is correct; the checkpoint and review kinds keep their text ('1 tokens')."""
    from core.artifact_review_fork_kind import ARTIFACT_REVIEW_KIND
    from core.checkpoint_fork_kind import CHECKPOINT_KIND
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND

    def over(kind, excess: int) -> str:
        return kind.over_room_text.format(excess=excess, tokens="token" if excess == 1 else "tokens")

    tail = " over the remaining side-run room and was not sent; " \
        "answer what you can on the page now and end with your note for the agent."
    assert over(COMMENT_SIDE_RUN_KIND, 1) == "1 token" + tail
    assert over(COMMENT_SIDE_RUN_KIND, 2) == "2 tokens" + tail
    assert over(CHECKPOINT_KIND, 1) == (
        "1 tokens over the remaining checkpoint room and was not sent; write the checkpoint now.")
    assert over(ARTIFACT_REVIEW_KIND, 1) == (
        "1 tokens over the remaining review room and was not sent; "
        "leave your comments and call doc_feedback_send now.")


def test_a_comment_tool_reached_through_tool_call_is_unwrapped_for_the_allowlist():
    from core.comment_side_run_kind import unwrap_side_run_tool

    assert unwrap_side_run_tool("tool_call", {"name": "doc_comment_update", "arguments": {"comment_id": "c"}}) == (
        "doc_comment_update", {"comment_id": "c"})
    assert unwrap_side_run_tool("tool_call", {"name": "plan_update", "arguments": {}})[0] == "tool_call"


def test_only_an_account_usage_limit_is_named_a_limit():
    from core.comment_side_run_kind import SideRunUsageLimit, provider_failure
    from core.fork_types import ProviderForkRejected

    with pytest.raises(SideRunUsageLimit):
        provider_failure("codex", "limit", "usageLimitExceeded")
    with pytest.raises(ProviderForkRejected) as other:
        provider_failure("codex", "boom", "process_exited")
    assert not isinstance(other.value, SideRunUsageLimit)


# --- scope (conditions 1 and 4) -----------------------------------------------------------------


def test_page_writes_bind_by_real_path_and_refuse_a_symlink_a_relative_path_and_another_file(
        isolated_db, started, tmp_path):
    from doceditor.side_run_scope import authorize_tool

    db = get_db()
    try:
        artifact_id, _root, _page, fork_id = side_run_page(db)
        page = tmp_path / "page.md"
        other = tmp_path / "other.md"
        page.write_text("page\n")
        other.write_text("other\n")
        (tmp_path / "link.md").symlink_to(other)
        db.execute("UPDATE artifact_identities SET path=? WHERE id=?", (str(page), artifact_id))
        db.commit()
    finally:
        db.close()
    request = _request(fork_id, str(tmp_path / "work"))
    (tmp_path / "work").mkdir()
    authorize_tool(request, "edit_file", {"path": str(page)})
    authorize_tool(request, "multi_edit", {"path": "../page.md"})
    for path in (str(tmp_path / "link.md"), "../other.md", str(other)):
        with pytest.raises(PermissionError) as refused:
            authorize_tool(request, "edit_file", {"path": path})
        assert str(refused.value) == f"This side run can change only {_doc(fork_id)} and its comments. It can still read files."


def test_comment_tools_must_name_the_page(isolated_db, started):
    from doceditor.side_run_scope import authorize_tool

    db = get_db()
    try:
        artifact_id, root, _page, fork_id = side_run_page(db)
        elsewhere = seed_document(db, "owner", name="Elsewhere")
        other_root, _ = add_person_comment(db, elsewhere)
    finally:
        db.close()
    request = _request(fork_id)
    authorize_tool(request, "doc_comment_create", {"artifact_id": artifact_id, "body": "x"})
    authorize_tool(request, "doc_comment_update", {"comment_id": root["id"], "resolved": True})
    authorize_tool(request, "doc_comments_list", {"artifact_id": artifact_id})
    for name, arguments in (
        ("doc_comment_create", {"artifact_id": elsewhere, "body": "x"}),
        ("doc_comment_create", {"parent_id": other_root["id"], "body": "x"}),
        ("doc_comment_update", {"comment_id": other_root["id"]}),
        ("doc_comments_list", {}),
    ):
        with pytest.raises(PermissionError):
            authorize_tool(request, name, arguments)


def test_every_call_is_refused_once_the_claim_is_gone(isolated_db, started):
    from doceditor.side_run_scope import authorize_tool

    db = get_db()
    try:
        _artifact, _root, page, fork_id = side_run_page(db)
        authorize_tool(_request(fork_id), "read_file", {"path": "/anything"})
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
        db.commit()
    finally:
        db.close()
    with pytest.raises(PermissionError) as refused:
        authorize_tool(_request(fork_id), "read_file", {"path": "/anything"})
    assert str(refused.value) == (
        "This side run no longer has its page, so it can't change anything. End now with your note for the agent.")


def test_the_executor_returns_the_scope_refusal_naming_the_page(isolated_db, started):
    from core.comment_side_run_kind import execute_side_run_tool

    db = get_db()
    try:
        _artifact, _root, _page, fork_id = side_run_page(db)
    finally:
        db.close()

    class NeverCalled:
        async def execute(self, *_args, **_kwargs):
            raise AssertionError("a refused call reached the tool")

    result = asyncio.run(execute_side_run_tool(
        SimpleNamespace(tools=NeverCalled()), "edit_file", {"path": "/elsewhere.md"}, asyncio.Event(),
        _request(fork_id)))
    # O40: the scope refusal names the page and stands alone, without the general line.
    assert result == f"This side run can change only {_doc(fork_id)} and its comments. It can still read files."


# --- instruction (O13, O33, condition 5) --------------------------------------------------------


def test_the_instruction_holds_the_task_its_open_items_and_says_never_change_the_person_s_edits(
        isolated_db, started):
    from core.comment_side_run_runtime import _instruction

    db = get_db()
    try:
        _artifact, root, page, fork_id = side_run_page(db)
        from plans import public

        public.append_task_note(db, page, text.note_block("Doc", "Update the index."), event="side_run_note_appended",
                                key="fork_id", value=fork_id, provenance="test")
        db.commit()
        instruction, thread_id = _instruction(db, fork_id)
    finally:
        db.close()
    assert thread_id == "owner"
    assert instruction.startswith("You are a side run of yourself: the same agent")
    assert "You have no plan tools." in instruction
    assert "Check that each one fits the rest of the page, and change nothing in it." in instruction
    assert f"- comment {root['id']} on " in instruction
    assert "Update the index." not in instruction and text.NOTE_LAST_LINE not in instruction


def test_a_note_is_cut_from_its_opening_through_its_closing_line_and_later_text_survives():
    note = text.note_block("Doc", "Line one.\n\nLine two.")
    description = f"Comment 1\nFeedback: a\n\n{note}\n\nComment 2\nFeedback: b"
    assert text.without_notes(description) == "Comment 1\nFeedback: a\n\n\nComment 2\nFeedback: b"
    assert note.splitlines()[0] == "For the agent, from a side run on Doc:"
    assert note.splitlines()[-1] == "End of the side run's note."


def test_the_note_is_the_for_the_agent_section_of_the_last_message():
    assert text.note_from("Done.\n\nFor the agent:\n- update INDEX.md\n") == "- update INDEX.md"
    assert text.note_from("Done.") is None
    assert text.note_from("For the agent:\n  ") is None


# --- strings (O39) ------------------------------------------------------------------------------


def test_the_side_run_row_reads_whole_with_plurals_and_no_zero_clauses():
    full = text.side_run_news(doc="Doc", task="Answer", answered=1, comments=2, checked=1, writes=3,
                              open_lines="- comment c on Doc: \"x\"", note="Update INDEX.md")
    assert full == (
        "A side run of yours worked on Doc (task \u201cAnswer\u201d). It answered 1 of the 2 comments it was "
        "given, checked 1 edit and changed the page 3 times.\nStill open:\n- comment c on Doc: \"x\"\n"
        "It left this for you:\nUpdate INDEX.md")
    assert text.side_run_news(doc="Doc", task="T", answered=1, comments=1, checked=0, writes=1,
                              open_lines="", note=None) == (
        "A side run of yours worked on Doc (task \u201cT\u201d). It answered 1 of the 1 comment it was given "
        "and changed the page 1 time.")
    assert text.side_run_news(doc="Doc", task="T", answered=0, comments=0, checked=2, writes=0,
                              open_lines="", note=None) == (
        "A side run of yours worked on Doc (task \u201cT\u201d). It checked 2 edits.")
    assert text.side_run_news(doc="Doc", task="T", answered=0, comments=0, checked=0, writes=0,
                              open_lines="", note=None) == "A side run of yours worked on Doc (task \u201cT\u201d)."


def test_the_stopped_rows_read_whole():
    assert text.side_run_stopped(doc="Doc", task="T", at_limit=False, open_lines="- an edit on Doc, not checked yet") == (
        "A side run of yours on Doc stopped before it finished. What it wrote stays. Still open on \u201cT\u201d:\n"
        "- an edit on Doc, not checked yet")
    # O41: the break that unblocks the page says who has it now.
    assert text.side_run_stopped(doc="Doc", task="T", at_limit=True, open_lines="- x") == (
        "A side run of yours on Doc stopped at an account usage limit. What it wrote stays. The page is yours "
        "now. Still open on \u201cT\u201d:\n- x")
    assert text.side_run_stopped(doc="Doc", task="T", at_limit=True, open_lines="- x", new_run=True) == (
        "A side run of yours on Doc stopped at an account usage limit. What it wrote stays. A new side run "
        "has the page. Still open on \u201cT\u201d:\n- x")
    assert text.side_run_stopped(doc="Doc", task="T", at_limit=False, open_lines="") == (
        "A side run of yours on Doc stopped before it finished. What it wrote stays.")


# --- the end (MAP 3.2, 3.5, O14, O16, O25, O33, O34) --------------------------------------------


def test_a_clean_end_checks_its_edits_leaves_its_note_and_a_news_row_and_lets_go(isolated_db, started):
    db = get_db()
    try:
        artifact_id, _root, page, fork_id = side_run_page(db)
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
        db.commit()
        edit = _person_edit(db, artifact_id)
        (fork_id,) = started[-1:]
        assert db.execute("SELECT given_run FROM doc_feedback_batches WHERE id=?", (edit,)).fetchone()[0] == fork_id
        with write_transaction(db, scope="test_release") as connection:
            assert page_claims.release_side_run(connection, fork_id, note="Update INDEX.md", writes=2) is None
        assert page_claims.holder(db, page) is None
        assert db.execute("SELECT edit_checked_at FROM doc_feedback_batches WHERE id=?", (edit,)).fetchone()[0]
        from plans import public

        assert public.get_node(page, db=db).description.endswith(
            f"{text.note_block(public.artifact_name(db, artifact_id), 'Update INDEX.md')}")
        (news,) = db.execute("SELECT kind,text FROM doc_page_news WHERE node_id=? AND kind='side_run'", (page,)).fetchall()
        assert "checked 1 edit and changed the page 2 times." in news["text"]
        assert "Still open:" in news["text"] and "It left this for you:\nUpdate INDEX.md" in news["text"]
    finally:
        db.close()


def test_what_landed_while_the_run_held_the_page_goes_through_rule_3_at_its_release(isolated_db, started):
    """The re-read takes only batches never given to the releasing run; still on unrelated work, a new run."""
    db = get_db()
    try:
        artifact_id, root, page, fork_id = side_run_page(db)
        person_reply(db, artifact_id, root["id"])
        with write_transaction(db, scope="test_release") as connection:
            holder = page_claims.release_side_run(connection, fork_id, note=None, writes=0)
        assert holder == "fork"
        claim = page_claims.holder(db, page)
        assert claim["fork_id"] != fork_id and started == [fork_id, claim["fork_id"]]
    finally:
        db.close()


def test_nothing_new_since_the_run_started_leaves_the_page_free(isolated_db, started):
    db = get_db()
    try:
        _artifact, _root, page, fork_id = side_run_page(db)
        with write_transaction(db, scope="test_release") as connection:
            assert page_claims.release_side_run(connection, fork_id, note=None, writes=0) is None
        assert page_claims.holder(db, page) is None and started == [fork_id]
    finally:
        db.close()


def test_main_on_related_work_gets_no_news_row_at_the_end(isolated_db, started):
    """O34 limit 2: main hears a side run through its O15 note when on related work."""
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
            page_claims.release_side_run(connection, "fork-1", note=None, writes=1)
        assert db.execute("SELECT COUNT(*) FROM doc_page_news").fetchone()[0] == 0
    finally:
        db.close()


@pytest.mark.parametrize("at_limit", [False, True])
def test_a_failed_run_returns_its_edits_without_a_re_read(isolated_db, started, at_limit):
    db = get_db()
    try:
        artifact_id, root, page, _first = side_run_page(db)
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
        db.commit()
        edit = _person_edit(db, artifact_id)
        fork_id = started[-1]
        person_reply(db, artifact_id, root["id"])
        with write_transaction(db, scope="test_fail") as connection:
            assert page_claims.fail_side_run(connection, fork_id, at_limit=at_limit)
        claim = page_claims.holder(db, page)
        assert (claim["holder"] == "blocked" and claim["fork_id"] is None) if at_limit else claim is None
        assert started[-1] == fork_id  # no re-read started another run
        assert db.execute("SELECT given_run FROM doc_feedback_batches WHERE id=?", (edit,)).fetchone()[0] is None
        assert feedback_answered.unchecked_edits(db, page)
        news = db.execute("SELECT text FROM doc_page_news WHERE node_id=? AND kind='side_run'", (page,)).fetchone()
        # O41: a stop at a limit is told by the break that unblocks the page, so it leaves no row here.
        assert news is None if at_limit else "Still open on " in news[0]
    finally:
        db.close()


def test_a_rolled_back_delivery_starts_no_side_run(isolated_db, started):
    """O39 (b): the run starts only once the claim that names it commits."""
    from doceditor.page_claims import route
    from plans import public
    from page_claim_helpers import busy_elsewhere

    db = get_db()
    try:
        artifact_id, root, nodes = busy_elsewhere(db)
        page = nodes["page"]["id"]
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
        db.commit()
        open_turn(db, "owner")
        batch = db.execute("SELECT * FROM doc_feedback_batches WHERE delivered_node_id=?", (page,)).fetchone()
        with pytest.raises(RuntimeError, match="roll back"):
            with write_transaction(db, scope="test_rollback") as connection:
                assert route(connection, "owner", page, batch, public.load_feedback_items(connection, batch)) == "fork"
                raise RuntimeError("roll back")
        assert started == [] and page_claims.holder(db, page) is None
    finally:
        db.close()


def test_startup_lets_go_of_every_side_run_without_starting_one(isolated_db, started):
    from core.comment_side_run_runtime import reconcile_startup_side_runs

    db = get_db()
    try:
        _artifact, _root, page, fork_id = side_run_page(db)
    finally:
        db.close()
    assert asyncio.run(reconcile_startup_side_runs()) == [fork_id]
    db = get_db()
    try:
        assert page_claims.holder(db, page) is None and started == [fork_id]
        assert feedback_answered.unanswered(db, page)
    finally:
        db.close()


def test_side_run_spend_is_recorded_as_its_own_source(isolated_db, started, monkeypatch):
    """Condition 3: spend binds the way a review's does, under the side run's own source."""
    from core import comment_side_run_runtime, fork_usage

    seen = {}

    async def bind(request, *, source, freeze_binding, record_call):
        seen["source"] = source
        seen["binding"] = await freeze_binding(request, None)
        return request

    monkeypatch.setattr(fork_usage, "bind_usage", bind)
    asyncio.run(comment_side_run_runtime.bind_usage(SimpleNamespace(fork_id="fork-1", thread_id="owner")))
    assert seen["source"] == "comment_side_run"
    assert all(value is None for value in seen["binding"][0].values()) and seen["binding"][1] == ()


# --- condition 2: page writes go through the live editor ----------------------------------------


@pytest.mark.asyncio
async def test_a_side_run_write_merges_with_the_person_s_typing(ownership_scope, tmp_path, monkeypatch):
    """The executor hands the write to the same edit tool a foreground write uses, which writes through
    the live document; the person's concurrent typing survives. The registry hop is a stand-in here."""
    from core.comment_side_run_kind import execute_side_run_tool
    from doceditor import side_run_scope
    from doceditor.live_store import BrowserMessage
    from doceditor.live_text import clone
    from tests.test_document_live_file_tools import opened
    from tools.filesystem_edit import EditFileTool

    scope = ownership_scope
    manager, entry, context = await opened(scope, tmp_path, monkeypatch)
    monkeypatch.setattr(side_run_scope, "authorize_tool", lambda *_args: None)

    class Registry:
        async def execute(self, name, arguments):
            assert name == "edit_file"
            return await EditFileTool(workspace=scope["workspace"]).execute(**arguments, **context)

    try:
        client = clone(entry.live.doc.get_update())
        vector = client.get_state()
        client["text"].insert(0, "USER ")
        entry.live.receive(BrowserMessage("typing", client.get_update(vector)))
        result = await execute_side_run_tool(
            SimpleNamespace(tools=Registry()), "edit_file",
            {"path": str(entry.live.path), "old_string": "second", "new_string": "last"}, asyncio.Event(),
            SimpleNamespace(fork_id="fork-1", thread_id=scope["owner"], working_dir=str(tmp_path)))
        assert not result.startswith("Error")
        assert entry.live.text == "USER a b\nlast\n" == entry.live.path.read_text()
    finally:
        await manager.close()


# --- O40 ----------------------------------------------------------------------------------------


def test_the_note_goes_once_per_run_through_the_notes_path_and_a_stale_edit_conflicts(isolated_db, started):
    """O40 (c): the note advances the task's revision, so an edit from an older read can't overwrite it."""
    from plans import mutations, public
    from plans.errors import RevisionConflict

    db = get_db()
    try:
        artifact_id, _root, page, fork_id = side_run_page(db)
        before = public.get_node(page, db=db).revision
        with write_transaction(db, scope="test_release") as connection:
            page_claims.release_side_run(connection, fork_id, note="Update INDEX.md", writes=0)
        block = text.note_block(public.artifact_name(db, artifact_id), "Update INDEX.md")
        public.append_task_note(db, page, block, event="side_run_note_appended", key="fork_id", value=fork_id,
                                provenance="document.side_run")
        node = public.get_node(page, db=db)
        assert node.revision == before + 1 and node.description.count(block) == 1
        assert db.execute("SELECT COUNT(*) FROM plan_node_events WHERE node_id=? AND event='side_run_note_appended'",
                          (page,)).fetchone()[0] == 1
        with pytest.raises(RevisionConflict):
            mutations.edit_node(page, description="from an older read", expected_revision=before, db=db)
        assert public.get_node(page, db=db).description.endswith(block)
    finally:
        db.close()


def test_main_taking_the_page_hears_three_owed_batches_in_one_wake(isolated_db, started):
    """O40 (d): one wake carries every batch that landed while the run held the page."""
    from plan_execution_helpers import finish_turn

    db = get_db()
    try:
        artifact_id, root, page, fork_id = side_run_page(db)
        replies = [person_reply(db, artifact_id, root["id"])["id"] for _ in range(3)]
        batches = {row[0] for row in db.execute(
            "SELECT batch_id FROM doc_feedback_batch_items WHERE comment_id IN (?,?,?)", replies)}
        assert len(batches) == 3
        finish_turn(db, "turn-1")
        wakes = "SELECT id FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%' " \
            "AND id NOT LIKE 'plan-wake:work_selected:%'"
        before = {row[0] for row in db.execute(wakes)}
        with write_transaction(db, scope="test_release") as connection:
            assert page_claims.release_side_run(connection, fork_id, note=None, writes=0) == "main"
        (wake,) = {row[0] for row in db.execute(wakes)} - before
        given = {row[0] for row in db.execute(
            f"SELECT given_message_id FROM doc_feedback_batches WHERE id IN ({','.join('?' * len(batches))})",
            tuple(batches))}
        assert given == {wake} and started == [fork_id]
    finally:
        db.close()


def test_a_step_limit_failure_starts_no_new_run(isolated_db, started):
    """O40 (a): a failed run never starts another run by itself, even with something owed."""
    from core.comment_side_run_runtime import failed
    from core.fork_runtime import ForkStepLimitReached

    db = get_db()
    try:
        artifact_id, root, page, fork_id = side_run_page(db)
        person_reply(db, artifact_id, root["id"])
    finally:
        db.close()
    asyncio.run(failed(fork_id, ForkStepLimitReached("step limit")))
    db = get_db()
    try:
        assert page_claims.holder(db, page) is None and started == [fork_id]
        assert feedback_answered.owed_batches(db, page)
    finally:
        db.close()


def test_a_failed_run_s_edit_stays_unchecked_and_goes_to_the_next_holder(isolated_db, started):
    """O40 (b) with O25: the next run that has the page is given the edit the failed run left."""
    db = get_db()
    try:
        artifact_id, root, page, _first = side_run_page(db)
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
        db.commit()
        edit = _person_edit(db, artifact_id)
        failed_run = started[-1]
        with write_transaction(db, scope="test_fail") as connection:
            assert page_claims.fail_side_run(connection, failed_run, at_limit=False)
        row = db.execute("SELECT given_run, edit_checked_at FROM doc_feedback_batches WHERE id=?", (edit,)).fetchone()
        assert row["given_run"] is None and row["edit_checked_at"] is None
        person_reply(db, artifact_id, root["id"])
        next_run = started[-1]
        assert next_run != failed_run and page_claims.holder(db, page)["fork_id"] == next_run
        assert db.execute("SELECT given_run FROM doc_feedback_batches WHERE id=?", (edit,)).fetchone()[0] == next_run
    finally:
        db.close()


def test_a_blocked_page_survives_a_restart(isolated_db, started):
    """O40 (f): startup's reconcile lets go of running side runs only, never an O16 blocked row."""
    from core.comment_side_run_runtime import reconcile_startup_side_runs

    db = get_db()
    try:
        _artifact, _root, page, fork_id = side_run_page(db)
        with write_transaction(db, scope="test_fail") as connection:
            assert page_claims.fail_side_run(connection, fork_id, at_limit=True)
    finally:
        db.close()
    assert asyncio.run(reconcile_startup_side_runs()) == []
    db = get_db()
    try:
        claim = page_claims.holder(db, page)
        assert claim["holder"] == "blocked" and claim["fork_id"] is None and started == [fork_id]
    finally:
        db.close()
