"""The comment side run: its kind, its scope, its instruction and its end."""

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


def _create_call(named: str) -> str:
    """What a side run is told about doc_comment_create: a reply names no page, a new comment does."""
    return ("To reply, send parent_id (the comment ID) and body. Omit doc_path and artifact_id. "
            f"For a new comment, name the page with {named}.")


def _doc(fork_id: str) -> str:
    from doceditor.side_run_scope import page_of

    db = get_db()
    try:
        doc = page_of(db, fork_id)["doc"]
        assert doc and doc != "None"
        return doc
    finally:
        db.close()


def _label(fork_id: str, working_dir: str = "/workspace") -> str:
    """The page as the instruction and the scope refusal name it: its name, then the path its tools take."""
    from doceditor.side_run_scope import page_label, page_of

    db = get_db()
    try:
        return page_label(page_of(db, fork_id), working_dir)
    finally:
        db.close()


def _person_edit(db, artifact_id: str) -> str:
    with write_transaction(db, scope="test_side_run_edit") as connection:
        batch_id = feedback_batch_edits.record_edit(
            connection, artifact_id=artifact_id, recipient_id="owner", author_kind="user",
            author_id=feedback_batches.USER_AUTHOR_ID, actor_display="Sam",
            path=Path("/workspace/shared/Design.md"), before=b"old\n", after=b"new\n",
        )
    feedback_batches.deliver_person_comment(db, [batch_id], artifact_id)
    return batch_id


# --- the kind -----------------------------------------------------------------------------------


def test_the_side_run_kind_opens_lookups_account_reads_the_shell_and_messaging_and_only_the_page_s_writes():
    """Where each write reaches is the scope's (``side_run_scope``): the page, its comments, and adding a
    follow-up to the page's task. Every tool in the catalog is sorted open or closed in
    ``test_side_run_tool_catalog``."""
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND

    assert COMMENT_SIDE_RUN_KIND.tool_allowlist == {
        "read_file", "list_dir", "glob", "grep",
        "get_thread_history", "search_history", "get_checkpoints", "read_tool_result", "workspace_history",
        "user_presence", "list_knowledge", "search_knowledge", "lesson_report", "web_search", "web_fetch",
        "artifact_list", "artifact_resolve", "agent_roster", "agent_roster_entry", "delegate_status",
        "model_catalog", "managed_process_list", "managed_process_status", "managed_process_logs", "host_cpu_top",
        "process_discover", "log_read", "audit_read", "automation_list", "measure_status",
        "coordination_instruction_file_read", "project_list", "project_repos", "model_sources",
        "email_read", "email_search", "calendar_list", "messages_chats", "messages_read", "messages_search",
        "microsoft_mail_read", "microsoft_mail_search", "microsoft_calendar_list", "microsoft_files_list",
        "microsoft_files_read", "google_status", "microsoft_status", "corsia_api",
        "bash", "delegate_send", "edit_file", "multi_edit",
        "doc_comments_list", "doc_comment_create", "doc_comment_update", "plan_read", "plan_update", "tools_load",
    }
    assert not COMMENT_SIDE_RUN_KIND.tool_allowlist & {
        "write_file", "delegate_task", "delegate_create_thread", "delegate_stop", "tool_call", "plan_ensure",
        "plan_decision", "artifact_register", "artifact_update"}
    assert {name for name in COMMENT_SIDE_RUN_KIND.tool_allowlist if name.startswith("plan_")} == {
        "plan_read", "plan_update"}


def test_the_review_kind_keeps_its_policy_and_names_a_usage_limit_like_a_side_run():
    """The review kind's tools, texts and handlers are its own; its provider failure now names an
    account usage limit (``ForkUsageLimit``), which its failure path records as reason usage_limit."""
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
    from core.fork_failures import ForkUsageLimit

    with pytest.raises(ForkUsageLimit) as limited:
        capture.provider_failure("codex", "limit", "usageLimitExceeded")
    assert type(limited.value) is ForkUsageLimit
    assert capture.failure_reason(limited.value) == "usage_limit"


def test_another_write_or_plan_tool_is_refused_before_it_reaches_any_tool():
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from core.fork_tools import execute_fork_tool

    request = SimpleNamespace(fork_id="fork-1", thread_id="owner", working_dir="/workspace", turn_identity=None)
    for name, arguments in (("plan_ensure", {}), ("write_file", {"path": "x", "content": "y"}),
                            ("tool_call", {"name": "write_file", "arguments": {"path": "x", "content": "y"}})):
        result = asyncio.run(execute_fork_tool(COMMENT_SIDE_RUN_KIND, request, None, asyncio.Event(), name, arguments))
        assert result == COMMENT_SIDE_RUN_KIND.tool_refusal
    # A tool outside the allowlist gets the general line alone, whole.
    assert COMMENT_SIDE_RUN_KIND.tool_refusal == (
        "A side run can look things up, run shell commands and ask other agents, and can change only its page and "
        "that page's comments. Leave anything else for your main run in your \"For the agent:\" note.")


def test_the_over_room_line_says_1_token_and_2_tokens_and_the_older_kinds_are_byte_identical():
    """This kind's plural is correct; the checkpoint and review kinds keep their text ('1 tokens')."""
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
    assert unwrap_side_run_tool("tool_call", {"name": "plan_update", "arguments": {"operation": "x"}}) == (
        "plan_update", {"operation": "x"})
    assert unwrap_side_run_tool("tool_call", {"name": "delegate_send", "arguments": {"thread_id": "t"}}) == (
        "delegate_send", {"thread_id": "t"})
    for closed in ("write_file", "delegate_task", "tool_call"):
        assert unwrap_side_run_tool("tool_call", {"name": closed, "arguments": {}})[0] == "tool_call"


def test_only_an_account_usage_limit_is_named_a_limit():
    from core.artifact_review_capture import failure_reason
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from core.fork_failures import ForkUsageLimit, at_usage_limit, provider_failure
    from core.fork_types import ProviderForkRejected

    assert COMMENT_SIDE_RUN_KIND.provider_failure is provider_failure
    with pytest.raises(ForkUsageLimit) as limited:
        provider_failure("codex", "limit", "usageLimitExceeded")
    with pytest.raises(ProviderForkRejected) as other:
        provider_failure("codex", "boom", "process_exited")
    assert not isinstance(other.value, ForkUsageLimit)
    assert at_usage_limit(limited.value) and not at_usage_limit(other.value) and not at_usage_limit(None)
    assert failure_reason(limited.value) == "usage_limit"
    assert failure_reason(other.value) == "provider_error:ProviderForkRejected"


@pytest.mark.parametrize(("reason", "blocked"), [("usage_limited", True), ("signed_out", False)])
def test_an_admission_refusal_blocks_the_page_only_when_the_account_is_usage_limited(
        isolated_db, started, reason, blocked):
    """Signed out (or any other hold) lets the page go like any failure; neither news text names a usage limit
    the account didn't hit."""
    from connections.account_policy import AccountAdmissionError
    from core import comment_side_run_runtime as runtime

    db = get_db()
    try:
        _artifact, _root, page, fork_id = side_run_page(db)
        asyncio.run(runtime.failed(fork_id, AccountAdmissionError(reason)))
        claim = page_claims.holder(db, page)
        assert (claim is not None and claim["holder"] == "blocked") is blocked
        news = [row[0] for row in db.execute("SELECT text FROM doc_page_news WHERE node_id=?", (page,))]
        assert not any("usage limit" in line for line in news)
        assert (news == []) is blocked
    finally:
        db.close()


# --- scope --------------------------------------------------------------------------------------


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
        assert str(refused.value) == (f"This side run can change only {_doc(fork_id)} ({page.resolve()}) and its comments. "
                                      "It can still look things up.")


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


def test_a_page_call_that_names_no_page_is_told_how_to_name_it_and_a_wrong_page_gets_the_scope_refusal(
        isolated_db, started):
    from core.comment_side_run_kind import execute_side_run_tool
    from core.fork_runtime import ForkToolRefused
    from doceditor.side_run_scope import authorize_tool
    from infra import config

    db = get_db()
    try:
        artifact_id, _root, _page, fork_id = side_run_page(db)
        inside = Path(config.WORKSPACE) / "shared" / "release-notes.md"
        db.execute("UPDATE artifact_identities SET path=? WHERE id=?", (str(inside), artifact_id))
        db.commit()
    finally:
        db.close()
    request = _request(fork_id, str(config.WORKSPACE))
    for arguments in ({}, {"path": str(inside)}):
        with pytest.raises(PermissionError) as refused:
            authorize_tool(request, "doc_comments_list", arguments)
        assert str(refused.value) == 'Name this page in the call: doc_path "shared/release-notes.md".'
    with pytest.raises(PermissionError) as refused:
        authorize_tool(request, "doc_comment_create", {"doc_path": "shared/other.md", "body": "x"})
    assert str(refused.value) == (f"This side run can change only {_doc(fork_id)} (shared/release-notes.md) and its "
                                  "comments. It can still look things up.")

    class NeverCalled:
        async def execute(self, *_args, **_kwargs):
            raise AssertionError("a refused call reached the tool")

    # The run gets the refusal whole, before the tool checks its own parameters.
    with pytest.raises(ForkToolRefused) as refused:
        asyncio.run(execute_side_run_tool(
            SimpleNamespace(tools=NeverCalled()), "doc_comments_list", {}, asyncio.Event(), request))
    assert str(refused.value) == 'Name this page in the call: doc_path "shared/release-notes.md".'


@pytest.mark.parametrize("given", ["name", "relative path", "absolute path"])
def test_the_page_s_name_or_path_passed_as_its_artifact_id_is_told_how_to_name_it(isolated_db, started, given):
    """Passing the page's name or path where its id goes is naming the page wrongly, not reaching for
    another one: the run is told the key and value that name it. Another document's id is still out of scope."""
    from doceditor.side_run_scope import authorize_tool
    from infra import config

    db = get_db()
    try:
        artifact_id, _root, _page, fork_id = side_run_page(db)
        inside = Path(config.WORKSPACE) / "shared" / "release-notes.md"
        db.execute("UPDATE artifact_identities SET path=? WHERE id=?", (str(inside), artifact_id))
        elsewhere = seed_document(db, "owner", name="Elsewhere")
        db.commit()
    finally:
        db.close()
    request = _request(fork_id, str(config.WORKSPACE))
    wrong = {"name": _doc(fork_id), "relative path": "shared/release-notes.md", "absolute path": str(inside)}[given]
    with pytest.raises(PermissionError) as refused:
        authorize_tool(request, "doc_comments_list", {"artifact_id": wrong})
    assert str(refused.value) == 'Name this page in the call: doc_path "shared/release-notes.md".'
    with pytest.raises(PermissionError) as refused:
        authorize_tool(request, "doc_comment_create", {"artifact_id": wrong, "body": "x"})
    assert str(refused.value) == _create_call('doc_path "shared/release-notes.md"')
    with pytest.raises(PermissionError) as refused:
        authorize_tool(request, "doc_comment_create", {"artifact_id": elsewhere, "body": "x"})
    assert str(refused.value) == (f"This side run can change only {_doc(fork_id)} (shared/release-notes.md) and its "
                                  "comments. It can still look things up.")


def test_a_page_with_no_stored_path_is_named_by_its_artifact_id(isolated_db, started):
    from doceditor.side_run_scope import authorize_tool

    db = get_db()
    try:
        artifact_id, _root, _page, fork_id = side_run_page(db)
        db.execute("UPDATE artifact_identities SET path=NULL WHERE id=?", (artifact_id,))
        db.commit()
        from core.comment_side_run_runtime import _instruction

        instruction, _thread, _working_dir = _instruction(db, fork_id)
    finally:
        db.close()
    with pytest.raises(PermissionError) as refused:
        authorize_tool(_request(fork_id), "doc_comment_create", {"body": "x"})
    named = f'artifact_id "{artifact_id}"'
    assert str(refused.value) == _create_call(named)
    # The instruction names the page the same way the refusal does, for listing and for a new comment.
    assert f"its comments. doc_comments_list names it as {named}. {_create_call(named)} The one plan" in instruction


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

    from core.fork_runtime import ForkToolRefused

    with pytest.raises(ForkToolRefused) as refused:
        asyncio.run(execute_side_run_tool(
            SimpleNamespace(tools=NeverCalled()), "edit_file", {"path": "/elsewhere.md"}, asyncio.Event(),
            _request(fork_id)))
    # The scope refusal names the page and stands alone, without the general line.
    assert str(refused.value) == f"This side run can change only {_label(fork_id)} and its comments. It can still look things up."


def test_scope_plan_and_tool_refusals_reach_the_run_whole_and_log_as_refused(isolated_db, started):
    from loguru import logger

    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from core.fork_tools import execute_fork_tool

    db = get_db()
    try:
        _artifact, _root, page, fork_id = side_run_page(db)
        plan_id = db.execute("SELECT plan_id FROM plan_nodes WHERE id=?", (page,)).fetchone()[0]
    finally:
        db.close()

    class NeverCalled:
        async def execute(self, *_args, **_kwargs):
            raise AssertionError("a refused call reached the tool")

    request = SimpleNamespace(fork_id=fork_id, thread_id="owner", working_dir="/workspace", turn_identity=None)
    calls = (
        ("edit_file", {"path": "/elsewhere.md"},
         f"This side run can change only {_label(fork_id)} and its comments. It can still look things up."),
        ("plan_update", {"operation": "close_node", "params": {"node_id": page}},
         f"A side run can read any task, but the only plan change it can make is adding a follow-up to its page's "
         f"task ({page} in plan {plan_id}). "
         'Leave any other plan change for your main run in your "For the agent:" note.'),
        ("delegate_task", {"task": "x"}, COMMENT_SIDE_RUN_KIND.tool_refusal),
    )
    lines = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="INFO")
    try:
        for name, arguments, refusal in calls:
            assert asyncio.run(execute_fork_tool(
                COMMENT_SIDE_RUN_KIND, request, NeverCalled(), asyncio.Event(), name, arguments)) == refusal
    finally:
        logger.remove(sink)
    assert [line for line in lines if line.startswith("fork.tool_call ")] == [
        f"fork.tool_call fork={fork_id} kind=comment_side_run tool={name} "
        f"operation={arguments.get('operation', '-')} outcome=refused error=- result_chars={len(refusal)}"
        for name, arguments, refusal in calls
    ]


# --- instruction --------------------------------------------------------------------------------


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
        instruction, thread_id, _working_dir = _instruction(db, fork_id)
        node = public.get_node(page, db=db)
    finally:
        db.close()
    assert thread_id == "owner"
    assert (f'Your task for this page is "{node.title}" (task {page} in plan {node.plan_id}). '
            "Here is what it holds, as it arrived:\n") in instruction
    assert instruction.startswith("You are a side run of yourself: the same agent")
    assert ("The one plan change you can make is adding a follow-up to this page's task; any other is "
            "refused.") in instruction
    assert "Check that each one fits the rest of the page, and change nothing in it." in instruction
    assert ("correct it, except the person's own edits (next paragraph).\n\nThe person's own edits are already "
            "applied.") in instruction
    assert f"- comment {root['id']} on " in instruction
    assert "Update the index." not in instruction and text.NOTE_LAST_LINE not in instruction
    # A run that can't read its page says so in the note its agent reads.
    assert instruction.endswith(
        "When the discussion here leaves work for later, add it as a follow-up to this page's task, with intent "
        "for what was agreed and acceptance_criteria for what done means, so your main run can do it "
        "without re-reading the page. "
        f'Add a follow-up with plan_update: plan_id "{node.plan_id}", operation "add_follow_up", and params '
        f'holding exactly node_id "{page}", expected_revision {node.revision}, title, size, intent and '
        "acceptance_criteria, with no other keys. Keep intent to at most 600 characters. If the call is refused as "
        "stale, read the task with plan_read and use its revision. "
        'End your last message with a section headed "For the agent:" that lists anything else this page leaves '
        "for your main run. Don't check your main run's other work, and don't tell it what to do next on that "
        "work. If you can't read the page, change nothing and say so there. Leave the section out if there is none.")


def test_the_follow_up_call_names_exactly_the_keys_add_follow_up_accepts_and_the_intent_limit():
    """The call's keys and length limit are the validator's own, so the text can't drift from what it accepts."""
    import re

    from plans.boundary_fields import OPERATION_FIELDS
    from plans.intent_creation import MAX_INTENT_CHARS

    call = text.follow_up_call(node_id="n-1", plan_id="p-1", revision=4)
    held = call.split("params holding exactly ", 1)[1].split(", with no other keys", 1)[0]
    named = {re.match(r"\w+", part).group(0) for part in re.split(r", | and ", held)}
    assert named == OPERATION_FIELDS["add_follow_up"]
    assert f"Keep intent to at most {MAX_INTENT_CHARS} characters." in call
    assert text.FOLLOW_UP_CALL in text.INSTRUCTION
    assert call == (
        'Add a follow-up with plan_update: plan_id "p-1", operation "add_follow_up", and params holding exactly '
        'node_id "n-1", expected_revision 4, title, size, intent and acceptance_criteria, with no other keys. '
        f"Keep intent to at most {MAX_INTENT_CHARS} characters. If the call is refused as stale, read the task with "
        "plan_read and use its revision.")


def test_the_instruction_and_the_scope_refusal_name_the_page_by_the_path_its_tools_take(isolated_db, started):
    from core.comment_side_run_runtime import _instruction
    from doceditor.side_run_scope import authorize_tool
    from infra import config

    db = get_db()
    try:
        artifact_id, _root, _page, fork_id = side_run_page(db)
        inside = Path(config.WORKSPACE) / "shared" / "release-notes.md"
        db.execute("UPDATE artifact_identities SET path=? WHERE id=?", (str(inside), artifact_id))
        db.commit()
        instruction, _thread, working_dir = _instruction(db, fork_id)
    finally:
        db.close()
    doc = _doc(fork_id)
    named = 'doc_path "shared/release-notes.md"'
    assert working_dir == str(config.WORKSPACE)
    assert instruction.startswith(
        "You are a side run of yourself: the same agent, copied from where you were, to work only on "
        f"{doc} (shared/release-notes.md). Your main run carries on with what it was doing; don't continue that "
        "work here. You can use your tools to find an answer: look things up, run shell commands, ask other "
        "agents. You can change only this page and its comments. doc_comments_list names "
        f"it as {named}. {_create_call(named)} The one plan change ")
    # The path it is given is the one its page writes are checked against.
    authorize_tool(_request(fork_id, working_dir), "edit_file", {"path": "shared/release-notes.md"})
    with pytest.raises(PermissionError) as refused:
        authorize_tool(_request(fork_id, working_dir), "edit_file", {"path": "shared/other.md"})
    assert str(refused.value) == (f"This side run can change only {doc} (shared/release-notes.md) and its comments. "
                                  "It can still look things up.")
    # Outside the run's working folder the path is absolute; a page with no path is named alone.
    assert _label(fork_id, "/elsewhere") == f"{doc} ({inside.resolve()})"
    from doceditor.side_run_scope import page_label

    assert page_label({"doc": doc, "path": None}, working_dir) == doc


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


# --- strings ------------------------------------------------------------------------------------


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
    # The break that unblocks the page gives it to main when anything is owed there.
    assert text.side_run_stopped(doc="Doc", task="T", at_limit=True, open_lines="- x", taken=True) == (
        "A side run of yours on Doc stopped at an account usage limit. What it wrote stays. The page is yours "
        "now. Still open on \u201cT\u201d:\n- x")
    # With nothing owed main takes nothing, and the line says the page isn't its.
    assert text.side_run_stopped(doc="Doc", task="T", at_limit=True, open_lines="", taken=False) == (
        "A side run of yours on Doc stopped at an account usage limit. What it wrote stays. "
        "The page isn't yours; carry on with your task.")
    assert text.side_run_stopped(doc="Doc", task="T", at_limit=False, open_lines="") == (
        "A side run of yours on Doc stopped before it finished. What it wrote stays.")


# --- the end ------------------------------------------------------------------------------------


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


def test_what_landed_while_the_run_held_the_page_is_routed_again_at_its_release(isolated_db, started):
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
    """Main hears a side run through its progress note when on related work."""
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
        # A stop at a limit is told by the break that unblocks the page, so it leaves no row here.
        assert news is None if at_limit else "Still open on " in news[0]
    finally:
        db.close()


def test_a_rolled_back_delivery_starts_no_side_run(isolated_db, started):
    """The run starts only once the claim that names it commits."""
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
    """Spend binds the way a review's does, under the side run's own source."""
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


def test_a_repeated_usage_report_counts_once_on_the_end_line_as_in_the_ledger(isolated_db, started, monkeypatch):
    """The end line counts only calls the ledger kept, so a report delivered twice under one call key
    counts once on both."""
    from core import comment_side_run_runtime as runtime, fork_usage

    seen = {}

    async def bind(request, *, source, freeze_binding, record_call):
        seen["record_call"] = record_call
        return request

    monkeypatch.setattr(fork_usage, "bind_usage", bind)
    request = SimpleNamespace(fork_id="fork-dup", thread_id="owner")
    asyncio.run(runtime.bind_usage(request))
    measured = {"prompt_tokens": 100, "completion_tokens": 10, "cache_read_tokens": 0,
                "cache_creation_tokens": 0, "cost_usd": 0.001}
    try:
        first = asyncio.run(seen["record_call"](request, None, "call-1", "m", measured))
        again = asyncio.run(seen["record_call"](request, None, "call-1", "m", measured))
        assert (first, again) == (True, False)
        assert runtime._spend["fork-dup"]["calls"] == 1
        assert runtime._spend["fork-dup"]["prompt_tokens"] == 100
        assert runtime._spend["fork-dup"]["cost_micro_usd"] == 1000
    finally:
        runtime._spend.pop("fork-dup", None)


# --- page writes go through the live editor -----------------------------------------------------


@pytest.mark.asyncio
async def test_a_side_run_write_merges_with_the_person_s_typing(ownership_scope, tmp_path, monkeypatch):
    """The fork's tool path hands the write, through a real registry and the thread the fork names, to the
    same edit tool a foreground write uses, which writes through the live document; the person's concurrent
    typing survives. Only the host gate is stubbed, as in the other live-document registry tests."""
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from core.fork_tools import execute_fork_tool
    from doceditor import side_run_scope
    from doceditor.live_store import BrowserMessage
    from doceditor.live_text import clone
    from tests.test_document_live_file_tools import opened
    from tools.filesystem_edit import EditFileTool
    from tools import host_access_gate
    from tools.registry import ToolRegistry

    async def ordinary(**_kwargs):
        return host_access_gate.HostActionAuthorization()

    monkeypatch.setattr(host_access_gate, "authorize_host_action", ordinary)
    scope = ownership_scope
    manager, entry, _context = await opened(scope, tmp_path, monkeypatch)
    monkeypatch.setattr(side_run_scope, "authorize_tool", lambda *_args: None)
    registry = ToolRegistry()
    registry.register(EditFileTool(workspace=scope["workspace"]))

    try:
        client = clone(entry.live.doc.get_update())
        vector = client.get_state()
        client["text"].insert(0, "USER ")
        entry.live.receive(BrowserMessage("typing", client.get_update(vector)))
        result = await execute_fork_tool(
            COMMENT_SIDE_RUN_KIND,
            SimpleNamespace(fork_id="fork-1", thread_id=scope["owner"], working_dir=str(tmp_path)),
            registry, asyncio.Event(), "edit_file",
            {"path": str(entry.live.path), "old_string": "second", "new_string": "last"})
        assert not result.startswith("Error")
        assert entry.live.text == "USER a b\nlast\n" == entry.live.path.read_text()
    finally:
        await manager.close()


# --- after a run: notes, wakes and failures -----------------------------------------------------


def test_the_note_goes_once_per_run_through_the_notes_path_and_a_stale_edit_conflicts(isolated_db, started):
    """The note advances the task's revision, so an edit from an older read can't overwrite it."""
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
    """One wake carries every batch that landed while the run held the page."""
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
    """A failed run never starts another run by itself, even with something owed."""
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


def test_a_failed_run_hands_a_free_main_the_page_with_its_edit_in_a_wake_and_starts_no_run(isolated_db, started):
    from plan_execution_helpers import finish_turn

    db = get_db()
    try:
        artifact_id, _root, page, _first = side_run_page(db)
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
        db.commit()
        edit = _person_edit(db, artifact_id)
        fork_id = started[-1]
        finish_turn(db, "turn-1")
        assert page_claims.main_state(db, "owner", page) == page_claims.FREE
        with write_transaction(db, scope="test_fail") as connection:
            assert page_claims.fail_side_run(connection, fork_id, at_limit=False)
        claim = page_claims.holder(db, page)
        assert (claim["holder"], claim["fork_id"]) == ("main", None)
        row = db.execute("SELECT given_run, given_message_id FROM doc_feedback_batches WHERE id=?", (edit,)).fetchone()
        assert row["given_run"] is None and row["given_message_id"] is not None
        assert started[-1] == fork_id
    finally:
        db.close()


def test_a_failed_run_s_edit_stays_unchecked_and_goes_to_the_next_holder(isolated_db, started):
    """The next run that has the page is given the edit the failed run left."""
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


def _archive_owner(db) -> None:
    from core.thread_lifecycle import set_user_archive_state

    with write_transaction(db, scope="test_archive_owner") as connection:
        assert set_user_archive_state(connection, "owner", archived=True)


def _owner_rows(db) -> tuple[list, list, int]:
    """The archived owner's claims, its news rows, and its plan wakes."""
    return (
        [tuple(row) for row in db.execute("SELECT node_id, holder FROM doc_page_claims WHERE thread_id='owner'")],
        [tuple(row) for row in db.execute("SELECT node_id, kind FROM doc_page_news WHERE thread_id='owner'")],
        db.execute("SELECT COUNT(*) FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%'").fetchone()[0],
    )


def test_a_side_run_ending_cleanly_after_its_thread_is_archived_leaves_no_claim_or_news(isolated_db, started):
    """What landed during the run stays owed for the break that starts the task once the thread is back."""
    from plan_execution_helpers import finish_turn
    from plans import public

    db = get_db()
    try:
        artifact_id, root, page, fork_id = side_run_page(db)
        person_reply(db, artifact_id, root["id"])
        landed = [str(row[0]) for row in db.execute(
            "SELECT id FROM doc_feedback_batches WHERE delivered_node_id=? AND given_run IS NULL", (page,))]
        assert len(landed) == 1
        _archive_owner(db)
        finish_turn(db, "turn-1")
        wakes = _owner_rows(db)[2]

        with write_transaction(db, scope="test_release") as connection:
            assert page_claims.release_side_run(connection, fork_id, note="Update INDEX.md", writes=0) is None

        assert _owner_rows(db) == ([], [], wakes)
        doc = public.artifact_name(db, artifact_id)
        assert public.get_node(page, db=db).description.endswith(text.note_block(doc, "Update INDEX.md"))
        assert landed[0] in feedback_answered.owed_batches(db, page)
        assert started == [fork_id]
    finally:
        db.close()


@pytest.mark.parametrize("at_limit", [False, True], ids=["failed", "at_limit"])
def test_a_side_run_failing_after_its_thread_is_archived_leaves_no_claim_or_news(isolated_db, started, at_limit):
    """Short of a limit main is free and something is owed, so before the archive main would take the page."""
    from plan_execution_helpers import finish_turn

    db = get_db()
    try:
        artifact_id, _root, page, fork_id = side_run_page(db)
        edit = _person_edit(db, artifact_id)
        _archive_owner(db)
        finish_turn(db, "turn-1")
        assert feedback_answered.owed_batches(db, page)
        wakes = _owner_rows(db)[2]

        with write_transaction(db, scope="test_fail") as connection:
            assert page_claims.fail_side_run(connection, fork_id, at_limit=at_limit)

        assert _owner_rows(db) == ([], [], wakes)
        row = db.execute("SELECT given_run, edit_checked_at FROM doc_feedback_batches WHERE id=?", (edit,)).fetchone()
        assert tuple(row) == (None, None)
        assert started == [fork_id]
    finally:
        db.close()


def test_a_blocked_page_survives_a_restart(isolated_db, started):
    """Startup's reconcile lets go of running side runs only, never a blocked row."""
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


def _release_to_free_main(db, fork_id: str, note: str | None) -> tuple[str | None, set[str]]:
    """Main's turn ends, then the run releases; returns the new holder and the wakes it wrote."""
    from plan_execution_helpers import finish_turn

    finish_turn(db, "turn-1")
    wakes = "SELECT id FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%' " \
        "AND id NOT LIKE 'plan-wake:work_selected:%'"
    before = {row[0] for row in db.execute(wakes)}
    with write_transaction(db, scope="test_release") as connection:
        holder = page_claims.release_side_run(connection, fork_id, note=note, writes=0)
    return holder, {row[0] for row in db.execute(wakes)} - before


def _content(db, message_id: str) -> str:
    return str(db.execute("SELECT content FROM messages WHERE id=?", (message_id,)).fetchone()[0])


def test_an_edit_only_batch_that_landed_during_the_run_is_routed_at_release_and_the_note_survives(
        isolated_db, started):
    """The edit's own row is gone once delivered; the re-read still carries it, and main's wake names it."""
    from plans import public

    db = get_db()
    try:
        artifact_id, _root, page, fork_id = side_run_page(db)
        edit = _person_edit(db, artifact_id)
        assert db.execute("SELECT given_run FROM doc_feedback_batches WHERE id=?", (edit,)).fetchone()[0] is None

        holder, wakes = _release_to_free_main(db, fork_id, "Update INDEX.md")

        assert holder == "main"
        doc = public.artifact_name(db, artifact_id)
        description = public.get_node(page, db=db).description
        assert description.endswith(text.note_block(doc, "Update INDEX.md"))
        assert "Edit by Sam (1 save" in description and "+new" in description
        (wake,) = wakes
        assert f"Edit by the user on {doc}, already applied; its diff is in this task's description." \
            in _content(db, wake)
        given = db.execute("SELECT given_message_id FROM doc_feedback_batches WHERE id=?", (edit,)).fetchone()[0]
        assert given == wake
    finally:
        db.close()


def test_a_mixed_batch_that_landed_during_the_run_names_its_edit_in_main_s_wake(isolated_db, started):
    """A comment and an edit in one batch: main is given both, and its wake shows both."""
    from plans import public

    db = get_db()
    try:
        artifact_id, root, page, fork_id = side_run_page(db)
        with write_transaction(db, scope="test_side_run_mixed") as connection:
            edit = feedback_batch_edits.record_edit(
                connection, artifact_id=artifact_id, recipient_id="owner", author_kind="user",
                author_id=feedback_batches.USER_AUTHOR_ID, actor_display="Sam",
                path=Path("/workspace/shared/Design.md"), before=b"old\n", after=b"new\n",
            )
        reply, feedback = add_comment(db, artifact_id, author_kind="user", author_id=None, author="Sam",
                                      parent_id=root["id"], body="And this line too.")
        assert feedback["batch_ids"] == [edit]
        feedback_batches.deliver_person_comment(db, [edit], artifact_id)

        holder, wakes = _release_to_free_main(db, fork_id, None)

        assert holder == "main"
        (wake,) = wakes
        content = _content(db, wake)
        doc = public.artifact_name(db, artifact_id)
        assert "And this line too." in content
        assert f"Edit by the user on {doc}, already applied; its diff is in this task's description." in content
    finally:
        db.close()


@pytest.mark.parametrize(("costs", "shown"), [
    ((0.001, 0.0005), "0.001500"),  # a metered model
    ((None, None), "-"),  # a subscription seat records no cost
    ((0.0, 0.0), "0.000000"),  # a local model's intentional zero
    ((None, 0.001), "0.001000"),  # any recorded cost is shown
])
def test_each_side_run_end_logs_one_info_line_with_its_outcome_trigger_items_and_spend(
        isolated_db, started, caplog, costs, shown):
    import logging

    from core import comment_side_run_runtime as runtime

    db = get_db()
    try:
        _artifact, _root, page, fork_id = side_run_page(db)
        runtime.add_spend(fork_id, {"prompt_tokens": 500, "completion_tokens": 25, "cache_read_tokens": 0,
                                    "cache_creation_tokens": 3000, "cost_usd": costs[0]})
        runtime.add_spend(fork_id, {"prompt_tokens": 400, "completion_tokens": 15, "cache_read_tokens": 800,
                                    "cache_creation_tokens": None, "cost_usd": costs[1]})
        with caplog.at_level(logging.INFO, logger=runtime.__name__):
            asyncio.run(runtime.failed(fork_id, RuntimeError("boom")))
        (line,) = [record.getMessage() for record in caplog.records if "comment side run end" in record.getMessage()]
        assert line == (f"comment side run end fork_id={fork_id} outcome=failed trigger=person start=- start_case=- "
                        f"seconds=- items=2 tokens_in=900 tokens_out=40 tokens_cached=800 tokens_cache_write=3000 calls=2 "
                        f"cost_usd={shown} page={page} after=-")
        assert fork_id not in runtime._spend
    finally:
        db.close()


def test_the_side_run_wall_is_the_review_wall():
    from core.artifact_review_runtime import REVIEW_WALL_SECONDS
    from core.comment_side_run_runtime import SIDE_RUN_WALL_SECONDS

    assert SIDE_RUN_WALL_SECONDS == REVIEW_WALL_SECONDS
