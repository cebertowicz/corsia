"""A write from outside CORSIA reaches an open page as one diff; a comment it rewrote is judged as on a closed page.

Live following alone leaves a comment on other words when the diff replaces text at the edges of its range, so
the comments an outside write rewrote are asked of the closed-page path (``snapshot_reanchor``) instead, whether
or not a stored version of the comment exists. Typing and tool edits keep following live.
"""
import pytest

from doceditor import comment_anchoring, comment_snapshots, comments
from doceditor.quote_anchor import anchor_context
from tests.test_document_live_outside_write import _manager, _open
from tests.test_document_live_suggestions import typing
from tests.test_shared_document_ownership import ownership_scope as ownership_scope, _write

QUOTE = "The lamp is yours now."
TAIL = " When the day ends, the lamp goes out."
BODY = f"# Page\n\nlead\n\nRow one stays. {QUOTE}{TAIL}\n\nlast\n"
REWRITTEN = BODY.replace(f"stays. {QUOTE}", "stays, and you now hold the lamp.")
KEPT = BODY.replace("When the day ends", "When the night ends")
HALF_QUOTE = "the first half of the sentence and the second half of it"
HALF_BODY = f"# Page\n\nlead\n\n{HALF_QUOTE}.\n\nlast\n"


async def _page(scope, tmp_path, monkeypatch, body, quote, *, versioned):
    """An open page holding ``body`` with one comment on ``quote``, tracked live; the comment has a stored version only if ``versioned``."""
    from infra.database import write_transaction
    _write(scope, "outside.md", body)
    manager = await _manager(scope, tmp_path, monkeypatch)
    socket, user, opened = await _open(scope, "outside.md")
    entry = manager.documents[opened["artifact_id"]]
    start = body.index(quote)
    prefix, suffix = anchor_context(body, start, start + len(quote), quote)
    row, _ = comments.create_with_status(
        opened["artifact_id"], body="on it", author="author", author_kind="agent", author_thread_id=scope["owner"],
        anchor_text=quote, from_off=start, to_off=start + len(quote), anchor_prefix=prefix, anchor_suffix=suffix, db=scope["db"])
    if versioned:
        with write_transaction(scope["db"], scope="test_attach_version") as connection:
            comment_snapshots.attach_on_create(connection, row["id"], body, None)
    entry.live.track_range(row["id"], start, start + len(quote))
    return manager, socket, entry, row, scope["category"] / "outside.md"


def _thread(scope, entry, row):
    threads, checked = comment_anchoring.anchored_threads(entry.artifact_id, str(entry.live.path), scope["db"])
    assert checked
    return next(thread for thread in threads if thread["id"] == row["id"])


async def _outside_write(entry, path, text):
    path.write_text(text, encoding="utf-8")
    await entry.lane.take_outside_change()
    assert entry.live.text == text


async def _close(manager, socket):
    from ws import document_control
    await document_control.disconnect(socket)
    await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("versioned", [True, False], ids=["versioned", "no stored version"])
async def test_a_sentence_reworded_by_an_outside_write_reads_as_text_gone_on_an_open_page(ownership_scope, tmp_path, monkeypatch, versioned):
    scope = ownership_scope
    manager, socket, entry, row, path = await _page(scope, tmp_path, monkeypatch, BODY, QUOTE, versioned=versioned)
    try:
        await _outside_write(entry, path, REWRITTEN)
        start, end = entry.live.ranges[row["id"]]
        assert start == end, "the live range must not stay on the new words"
        assert entry.live.text[start:end] == ""
        thread = _thread(scope, entry, row)
        assert thread["orphaned"] is True
        # The new words are never offered as the comment's text.
        assert thread["anchor_text"] == QUOTE
    finally:
        await _close(manager, socket)


@pytest.mark.asyncio
@pytest.mark.parametrize("versioned", [True, False], ids=["versioned", "no stored version"])
async def test_an_outside_write_that_keeps_the_commented_sentence_keeps_the_comment(ownership_scope, tmp_path, monkeypatch, versioned):
    scope = ownership_scope
    manager, socket, entry, row, path = await _page(scope, tmp_path, monkeypatch, BODY, QUOTE, versioned=versioned)
    try:
        await _outside_write(entry, path, KEPT)
        thread = _thread(scope, entry, row)
        assert thread["orphaned"] is False
        assert entry.live.range_text(row["id"]) == QUOTE
    finally:
        await _close(manager, socket)


@pytest.mark.asyncio
@pytest.mark.parametrize("versioned", [True, False], ids=["versioned", "no stored version"])
async def test_a_comment_an_outside_write_never_touched_is_not_asked_about(ownership_scope, tmp_path, monkeypatch, versioned):
    scope = ownership_scope
    manager, socket, entry, row, path = await _page(scope, tmp_path, monkeypatch, BODY, QUOTE, versioned=versioned)
    try:
        await _outside_write(entry, path, BODY.replace("lead", "a longer lead").replace("last", "final"))
        start, end = entry.live.ranges[row["id"]]
        assert entry.live.text[start:end] == QUOTE
        assert _thread(scope, entry, row)["orphaned"] is False
    finally:
        await _close(manager, socket)


@pytest.mark.asyncio
@pytest.mark.parametrize("versioned", [True, False], ids=["versioned", "no stored version"])
async def test_an_outside_write_that_deletes_the_first_half_of_the_commented_words_reads_as_text_gone_as_on_a_closed_page(ownership_scope, tmp_path, monkeypatch, versioned):
    """The cost of one rule for open and closed pages, pinned so it is intended: live following would have shrunk the range onto the second half."""
    scope = ownership_scope
    manager, socket, entry, row, path = await _page(scope, tmp_path, monkeypatch, HALF_BODY, HALF_QUOTE, versioned=versioned)
    try:
        await _outside_write(entry, path, HALF_BODY.replace("the first half of the sentence and ", ""))
        assert _thread(scope, entry, row)["orphaned"] is True
    finally:
        await _close(manager, socket)


@pytest.mark.asyncio
@pytest.mark.parametrize("versioned", [True, False], ids=["versioned", "no stored version"])
async def test_an_outside_write_that_deletes_the_last_half_of_the_commented_words_keeps_the_comment_on_the_first(ownership_scope, tmp_path, monkeypatch, versioned):
    scope = ownership_scope
    manager, socket, entry, row, path = await _page(scope, tmp_path, monkeypatch, HALF_BODY, HALF_QUOTE, versioned=versioned)
    try:
        await _outside_write(entry, path, HALF_BODY.replace(" and the second half of it", ""))
        assert _thread(scope, entry, row)["orphaned"] is False
        assert entry.live.range_text(row["id"]) == "the first half of the sentence"
    finally:
        await _close(manager, socket)


@pytest.mark.asyncio
async def test_deleting_half_the_commented_words_by_typing_still_shrinks_the_range(ownership_scope, tmp_path, monkeypatch):
    scope = ownership_scope
    manager, socket, entry, row, _ = await _page(scope, tmp_path, monkeypatch, HALF_BODY, HALF_QUOTE, versioned=True)
    try:
        cut = " and the second half of it"
        typing(entry, entry.live.text.index(cut), delete=len(cut), insert="")
        assert entry.live.range_text(row["id"]) == "the first half of the sentence"
        assert _thread(scope, entry, row)["orphaned"] is False
    finally:
        await _close(manager, socket)


@pytest.mark.asyncio
async def test_typing_at_the_end_edge_of_the_commented_words_lands_outside_the_range(ownership_scope, tmp_path, monkeypatch):
    scope = ownership_scope
    manager, socket, entry, row, _ = await _page(scope, tmp_path, monkeypatch, BODY, QUOTE, versioned=True)
    try:
        typing(entry, entry.live.text.index(QUOTE) + len(QUOTE), insert=" Then more.")
        assert entry.live.range_text(row["id"]) == QUOTE
        assert _thread(scope, entry, row)["orphaned"] is False
    finally:
        await _close(manager, socket)


@pytest.mark.asyncio
@pytest.mark.parametrize("window", ["database read", "before the merge is announced"])
@pytest.mark.parametrize("versioned", [True, False], ids=["versioned", "no stored version"])
async def test_typing_that_lands_while_an_outside_write_is_judged_does_not_move_the_comment(ownership_scope, tmp_path, monkeypatch, versioned, window):
    """A browser update is applied the moment it arrives, never waiting for the import, so the comment must end on its words however the typing is timed."""
    from doceditor import live_comments
    scope = ownership_scope
    manager, socket, entry, row, path = await _page(scope, tmp_path, monkeypatch, HALF_BODY, HALF_QUOTE, versioned=versioned)
    try:
        landed = []

        def type_before_the_comment():
            typing(entry, entry.live.text.index(HALF_QUOTE), insert="USER TYPED SOME WORDS ")
            landed.append(True)

        if window == "database read":
            real = live_comments.run_in_db

            async def read_then_type(function, *args, **kwargs):
                result = await real(function, *args, **kwargs)
                type_before_the_comment()
                return result
            monkeypatch.setattr(live_comments, "run_in_db", read_then_type)
        else:
            real_apply = entry.live.apply_committed

            async def type_then_apply(*args, **kwargs):
                type_before_the_comment()
                return await real_apply(*args, **kwargs)
            monkeypatch.setattr(entry.live, "apply_committed", type_then_apply)
        path.write_text(HALF_BODY.replace(" and the second half of it", ""), encoding="utf-8")
        await entry.lane.take_outside_change()
        assert landed, "the typing never reached the document"
        assert "USER TYPED SOME WORDS " in entry.live.text
        assert entry.live.range_text(row["id"]) == "the first half of the sentence"
    finally:
        await _close(manager, socket)


@pytest.mark.asyncio
@pytest.mark.parametrize("versioned", [True, False], ids=["versioned", "no stored version"])
@pytest.mark.parametrize("written, reads", [
    (BODY.replace("lead", "a longer lead").replace("last", "final"), 0),
    (KEPT, 0),
    (REWRITTEN, 1),
], ids=["comment untouched", "sentence kept, text around it changed", "commented words rewritten"])
async def test_an_outside_write_reads_the_comment_rows_only_when_a_commented_word_changed(ownership_scope, tmp_path, monkeypatch, versioned, written, reads):
    """The judgement's only database access is one ``run_in_db`` read, and it happens only when a tracked comment's own words changed."""
    from doceditor import live_comments
    scope = ownership_scope
    manager, socket, entry, row, path = await _page(scope, tmp_path, monkeypatch, BODY, QUOTE, versioned=versioned)
    try:
        calls = []
        real = live_comments.run_in_db

        async def counted(function, *args, **kwargs):
            calls.append(function.__name__)
            return await real(function, *args, **kwargs)
        monkeypatch.setattr(live_comments, "run_in_db", counted)
        await _outside_write(entry, path, written)
        assert len(calls) == reads, calls
    finally:
        await _close(manager, socket)


@pytest.mark.asyncio
@pytest.mark.parametrize("versioned", [True, False], ids=["versioned", "no stored version"])
@pytest.mark.parametrize("decision", ["rejected", "accepted"])
async def test_a_decided_suggestion_an_outside_write_rewrote_keeps_following_the_diff(ownership_scope, tmp_path, monkeypatch, versioned, decision):
    """The closed path never reads a decided suggestion as text gone; where it can't place one it keeps the stored
    offsets, which belong to an older text. So a decided suggestion is not asked: it follows the diff, as before."""
    scope = ownership_scope
    manager, socket, entry, row, path = await _page(scope, tmp_path, monkeypatch, BODY, QUOTE, versioned=versioned)
    try:
        comments.update(row["id"], {"decision": decision}, db=scope["db"])
        await _outside_write(entry, path, REWRITTEN)
        assert entry.live.range_text(row["id"]) == "and you now hold the lamp."
    finally:
        await _close(manager, socket)
