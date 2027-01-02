"""A comment whose words a person types over in the open page is still on the new words after a reload."""
import json

import pytest

from doceditor import comments as store
from doceditor.comment_state_updates import update_comment
from doceditor.live_comments import positions
from doceditor.live_lane import Operation
from doceditor.live_operation import TextEdit
from doceditor.live_publication_record import Publication, WriteActor
from doceditor.live_text import clone, create, removed_lengths
from infra.database import write_transaction
from tests.test_comment_edit_inside_anchor import QUOTE, _comment_on, _publish, _read, _reloaded
from tests.test_document_live_comments import _edit
from tests.test_document_live_file_tools import opened
from tests.test_shared_document_ownership import ownership_scope as ownership_scope

NEW = "Handoff overview"
#: Between the edits of one case: the page saves, as it does by itself while someone is typing.
SAVE = None


def _agent_edit(scope, old, new):
    return Operation("edit", edits=(TextEdit(old, new),), actor=WriteActor(scope["owner"], "project-alpha"))


async def _type(scope, entry, begin, steps):
    for step in steps:
        if step is SAVE:
            await _publish(scope, entry)
        else:
            offset, delete, insert = step
            _edit(entry, begin + offset, delete, insert)
    await _publish(scope, entry)


ADDED = " and many more words than the highlighted sentence had in it before anybody typed inside it"


@pytest.mark.asyncio
@pytest.mark.parametrize("steps, expected", [
    pytest.param([(0, len(QUOTE), NEW)], NEW, id="one_save"),
    pytest.param([(0, len(QUOTE), "Hand"), SAVE, (4, 0, "off overview")], NEW, id="saved_part_way"),
    pytest.param([(0, len(QUOTE), "H"), SAVE, (1, 0, "andoff "), SAVE, (8, 0, "overview")], NEW, id="saved_twice"),
    pytest.param([(0, len(QUOTE), NEW), SAVE, (-1, 0, "X")], NEW, id="typing_elsewhere_after"),
    pytest.param([(0, len(QUOTE), "First part.")], "First part.", id="some_of_the_same_words"),
    pytest.param([(5, 4, "NEW"), (8, len(QUOTE) - 9, ""), (0, 5, "")], "NEW", id="typed_inside_then_the_rest_deleted"),
    pytest.param([(5, 0, ADDED)], QUOTE[:5] + ADDED + QUOTE[5:], id="only_added_to"),
    # A backspace closes the highlight's open end, so what is typed after it stays outside, here as in the open page.
    pytest.param([(0, len(QUOTE), "H"), *((at, 0, key) for at, key in enumerate("andoff ovre", 1)), SAVE,
                  (11, 1, ""), (10, 1, ""), *((at, 0, key) for at, key in enumerate("erview", 10))], "Handoff ov",
                 id="typo_at_the_end_corrected_key_by_key_after_a_save"),
    pytest.param([(0, len(QUOTE), "Hnadoff overview"), SAVE, (1, 2, ""), (1, 0, "an")], NEW, id="typo_inside_corrected_after_a_save"),
    pytest.param([(0, len(QUOTE), NEW), SAVE, (1, 14, ""), SAVE, (1, 0, "andover vie")], "Handover view",
                 id="most_of_the_new_words_retyped"),
    pytest.param([(0, len(QUOTE), NEW), SAVE, (0, len(NEW), ""), (0, 0, QUOTE)], QUOTE, id="own_words_put_back"),
    pytest.param([(0, len(QUOTE), NEW), SAVE, (0, len(NEW), ""), SAVE, (0, 0, QUOTE)], QUOTE,
                 id="own_words_put_back_after_a_save"),
    pytest.param([(0, len(QUOTE), "Hand"), (4, 0, "off overview"), SAVE, (4, 12, ""), SAVE, (0, 4, QUOTE)], QUOTE,
                 id="undone_in_two_steps"),
])
async def test_typed_words_keep_the_comment_after_a_reload(ownership_scope, tmp_path, monkeypatch, steps, expected):
    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    try:
        artifact, row = _comment_on(scope, entry)
        await _publish(scope, entry)
        await _type(scope, entry, entry.live.text.index(QUOTE), steps)
        assert _read(scope, entry, artifact)[row["id"]]["anchor_text"] == expected
        thread = _reloaded(scope, entry, artifact)[row["id"]]
        assert not thread["orphaned"] and thread["anchor_text"] == expected
    finally:
        await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("steps", [
    pytest.param([(5, len(QUOTE) - 10, " completely different words now sit in ")], id="most_replaced"),
    pytest.param([(5, len(QUOTE) - 5, "")], id="most_deleted"),
    pytest.param([(0, len(QUOTE), ""), SAVE, (0, 0, NEW)], id="deleted_then_typed_later"),
    pytest.param([(-1, len(QUOTE) + 2, f"\n{NEW}\n")], id="more_than_its_words_replaced"),
    pytest.param([(0, len(QUOTE), " ")], id="only_a_space_left"),
    pytest.param([(0, len(QUOTE), "\n")], id="only_a_line_break_left"),
])
async def test_other_typing_that_takes_the_words_away_still_reads_as_gone(
        ownership_scope, tmp_path, monkeypatch, steps):
    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    try:
        artifact, row = _comment_on(scope, entry)
        await _publish(scope, entry)
        await _type(scope, entry, entry.live.text.index(QUOTE), steps)
        thread = _reloaded(scope, entry, artifact)[row["id"]]
        assert thread["orphaned"] is True and thread["anchor_text"] == QUOTE
    finally:
        await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("typed_first", [False, True])
@pytest.mark.parametrize("writer", ["agent", "outside"])
async def test_words_replaced_by_an_agent_or_another_program_still_read_as_gone(
        ownership_scope, tmp_path, monkeypatch, writer, typed_first):
    """The person's next save must not bring the comment back onto words nobody typed over it."""
    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    try:
        artifact, row = _comment_on(scope, entry)
        await _publish(scope, entry)
        words = QUOTE
        if typed_first:
            words = NEW
            await _type(scope, entry, entry.live.text.index(QUOTE), [(0, len(QUOTE), NEW)])
        if writer == "agent":
            assert (await entry.lane.submit(_agent_edit(scope, words, "Quite different"))).server_saved
        else:
            entry.live.path.write_text(entry.live.text.replace(words, "Quite different"))
            await entry.lane.take_outside_change()
        await _type(scope, entry, 0, [(0, 0, "X")])
        assert _reloaded(scope, entry, artifact)[row["id"]]["orphaned"] is True
    finally:
        await manager.close()


def _typed_place_versions(scope):
    return [row[0] for row in scope["db"].execute("SELECT snapshot_id FROM doc_comment_typed_places")]


@pytest.mark.asyncio
@pytest.mark.parametrize("writer", ["agent", "outside"])
async def test_the_original_words_put_back_by_anyone_take_the_comment_back(ownership_scope, tmp_path, monkeypatch, writer):
    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    try:
        artifact, row = _comment_on(scope, entry)
        await _publish(scope, entry)
        await _type(scope, entry, entry.live.text.index(QUOTE), [(0, len(QUOTE), NEW)])
        assert store.get_comment(row["id"], db=scope["db"])["anchor_text"] == QUOTE
        assert len(_typed_place_versions(scope)) == 1
        if writer == "agent":
            assert (await entry.lane.submit(_agent_edit(scope, NEW, QUOTE))).server_saved
        else:
            entry.live.path.write_text(entry.live.text.replace(NEW, QUOTE))
            await entry.lane.take_outside_change()
        await _type(scope, entry, 0, [(0, 0, "X")])
        thread = _reloaded(scope, entry, artifact)[row["id"]]
        assert not thread["orphaned"] and thread["anchor_text"] == QUOTE
        assert _typed_place_versions(scope) == []
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_a_page_opened_again_shows_the_comment_on_the_typed_words(ownership_scope, tmp_path, monkeypatch):
    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    try:
        artifact, row = _comment_on(scope, entry)
        await _publish(scope, entry)
        await _type(scope, entry, entry.live.text.index(QUOTE), [(0, len(QUOTE), NEW)])
        entry.live.ranges.clear()  # as a document opened afresh, which tracks nothing yet
        frames = await positions(entry, artifact, reload=True)
        assert [state["orphaned"] for state in frames["states"] if state["id"] == row["id"]] == [False]
        start = entry.live.text.index(NEW)
        assert [(r["from_off"], r["to_off"]) for r in frames["ranges"] if r["id"] == row["id"]] == [(start, start + len(NEW))]
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_a_comment_moved_by_hand_forgets_the_typed_words_and_old_versions_are_collected(
        ownership_scope, tmp_path, monkeypatch):
    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    try:
        artifact, row = _comment_on(scope, entry)
        await _publish(scope, entry)
        await _type(scope, entry, entry.live.text.index(QUOTE), [(0, len(QUOTE), NEW), SAVE, (0, 0, "A"), SAVE, (0, 0, "B")])
        db = scope["db"]
        assert db.execute("SELECT count(*) FROM doc_comment_snapshots").fetchone()[0] == 2, "one version per place, none left over"
        end = entry.live.text.index(NEW) + len("Handoff")
        with write_transaction(db, scope="test_move_comment") as connection:
            update_comment(connection, row["id"], {"anchor_text": "Handoff", "from_off": end - len("Handoff"), "to_off": end})
        assert _typed_place_versions(scope) == []
        assert db.execute("SELECT count(*) FROM doc_comment_snapshots").fetchone()[0] == 1
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_a_suggestion_never_takes_the_typed_words_as_the_ones_it_replaces(ownership_scope, tmp_path, monkeypatch):
    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    try:
        artifact, row = _comment_on(scope, entry, replacement="Other.")
        await _publish(scope, entry)
        await _type(scope, entry, entry.live.text.index(QUOTE), [(0, len(QUOTE), NEW)])
        thread = _reloaded(scope, entry, artifact)[row["id"]]
        assert thread["orphaned"] is True and thread["anchor_text"] == QUOTE
    finally:
        await manager.close()


def test_removed_lengths_counts_what_was_deleted_in_utf16():
    doc = create("a😀b plan c")
    prior = doc.get_update()
    later = clone(prior)
    del later["text"][1:5]  # the emoji, four UTF-8 bytes and two UTF-16 units
    later["text"].insert(1, "😀")  # typed again: the old one was still deleted
    assert removed_lengths(prior, later.get_update(), [(0, 4), (1, 3), (5, 9)]) == [2, 2, 0]


def test_a_publication_waiting_from_before_this_field_reads_as_not_typed():
    data = json.loads(Publication("person", None, None, b"", {"path": "/x.md", "plain": True}, typed=True).encode())
    assert Publication.decode(json.dumps(data)).typed is True
    del data["typed"]
    assert Publication.decode(json.dumps(data)).typed is False
