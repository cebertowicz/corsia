"""A suggestion whose words an accept changed gets them back only from undoing that accept, or by being moved.

The same text can come back made of other words, so neither the text nor a place an open page posts decides it.
"""
import json

import pytest

from delegation_docs_fixtures import _OWNER, _registrable_roots, doc  # noqa: F401
from test_accept_follows_moved_text import _accept_all, _set_place, _step, _suggest
from test_insert_after_integration import _accept, _list_places, _suggest_after
from doceditor import comment_state_updates, snapshot_reanchor
from doceditor.comment_action_errors import CommentActionError
from infra.database import get_db, write_transaction
from tools.documents import DocCommentUpdateTool

_BOTH = "Status: Open Open\nTail one\n"
_ONE = "Status: Open\nTail one\n"


@pytest.fixture
async def taken(integration_client, doc, _registrable_roots):  # noqa: F811
    """``remove`` (the first "Open ") is accepted, which takes the words of ``done`` (the first "Open" to "Done").

    ``rebuild`` makes the "Open" that is left "Open Open", so the text is ``_BOTH`` again, made of other words.
    ``other`` ("one" to "two") touches none of them.
    """
    path, owner, _ = await _suggest_after(integration_client, doc, _BOTH, [])
    remove, done, rebuild, other = await _suggest(path, owner, [
        ("Status:", None, "", 0), ("Open Open", None, "Done", 8), ("Tail", None, "Open Open", 18), ("one", None, "two", 23)])
    _set_place(remove, 8, "Open ", _BOTH)
    _set_place(done, 8, "Open", _BOTH)
    _set_place(rebuild, 13, "Open", _BOTH)
    await _accept(remove, owner)
    assert path.read_text(encoding="utf-8") == _ONE
    return path, owner, {"remove": remove, "done": done, "rebuild": rebuild, "other": other}


async def _refused(path, owner, comment):
    before = path.read_text(encoding="utf-8")
    result = await DocCommentUpdateTool().execute(comment_id=comment["id"], decision="accept", _thread_id=owner)
    assert result.startswith("Error"), result
    assert path.read_text(encoding="utf-8") == before


def _move(comment, start, words):
    db = get_db()
    try:
        with write_transaction(db, scope="test_move_by_hand") as connection:
            comment_state_updates.update_comment(
                connection, comment["id"], {"from_off": start, "to_off": start + len(words), "anchor_text": words})
    finally:
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [False, True])
async def test_other_words_that_make_the_same_text_are_not_its_own(taken, listed):
    path, owner, made = taken
    await _accept(made["rebuild"], owner)
    assert path.read_text(encoding="utf-8") == _BOTH
    if listed:
        await _list_places(made["done"]["artifact_id"], path)
    await _refused(path, owner, made["done"])


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [False, True])
async def test_undoing_another_accept_does_not_give_the_words_back(taken, listed):
    path, owner, made = taken
    await _accept(made["rebuild"], owner)
    await _accept(made["other"], owner)
    await _step(made["other"], "undo", _BOTH.replace("one", "two"), _BOTH)
    if listed:
        await _list_places(made["done"]["artifact_id"], path)
    await _refused(path, owner, made["done"])


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [False, True])
async def test_undoing_back_through_the_accept_gives_the_words_back(taken, listed):
    path, owner, made = taken
    await _accept(made["rebuild"], owner)
    await _step(made["rebuild"], "undo", _BOTH, _ONE)
    await _step(made["remove"], "undo", _ONE, _BOTH)
    if listed:
        await _list_places(made["done"]["artifact_id"], path)
    await _accept(made["done"], owner)
    assert path.read_text(encoding="utf-8") == "Status: Done Open\nTail one\n"


@pytest.mark.asyncio
async def test_an_undo_is_refused_while_later_accepts_stand(taken):
    """Two later accepts cancel out, so the text reads as the first accept left it, made of the second one's words."""
    path, owner, made = taken
    await _accept(made["rebuild"], owner)
    with pytest.raises(CommentActionError):  # The text it would put back is already there.
        await _step(made["remove"], "undo", _ONE, _BOTH)
    again, = await _suggest(path, owner, [("Status:", None, "", 0)])
    _set_place(again, 8, "Open ", _BOTH)
    await _accept(again, owner)
    assert path.read_text(encoding="utf-8") == _ONE
    with pytest.raises(CommentActionError):
        await _step(made["remove"], "undo", _ONE, _BOTH)
    assert path.read_text(encoding="utf-8") == _ONE
    await _refused(path, owner, made["done"])
    # Newest first, each undo is the reverse of its accept, and the last gives the words back.
    await _step(again, "undo", _ONE, _BOTH)
    await _step(made["rebuild"], "undo", _BOTH, _ONE)
    await _step(made["remove"], "undo", _ONE, _BOTH)
    await _accept(made["done"], owner)
    assert path.read_text(encoding="utf-8") == "Status: Done Open\nTail one\n"


@pytest.mark.asyncio
async def test_an_undo_that_finds_the_text_already_there_gives_no_words_back(taken):
    """It can't tell whose words they are, so the undone suggestion and the one it took are both refused."""
    path, owner, made = taken
    path.write_text(_BOTH, encoding="utf-8")
    await _step(made["remove"], "undo", _ONE, _BOTH)
    assert path.read_text(encoding="utf-8") == _BOTH
    await _refused(path, owner, made["done"])
    await _refused(path, owner, made["remove"])
    with pytest.raises(CommentActionError):
        await _step(made["remove"], "redo", _BOTH, _ONE)
    assert path.read_text(encoding="utf-8") == _BOTH


@pytest.mark.asyncio
async def test_a_redo_that_would_leave_a_suggestion_out_changes_nothing(integration_client, doc, _registrable_roots):  # noqa: F811
    """Removing "A" and making "B" "AB" cancel out, so without them the text still comes out as the redo expects."""
    text, after = "AB XY\nTail one two\n", "AB ZY\nTail one two\n"
    path, owner, _ = await _suggest_after(integration_client, doc, text, [])
    made = await _suggest(path, owner, [("Tail", None, "", 6), ("one", None, "AB", 11), ("two", None, "Z", 15)])
    for comment, start, words in zip(made, (0, 1, 3), "ABX", strict=True):
        _set_place(comment, start, words, text)
    _accept_all(integration_client, made[0]["artifact_id"])
    assert path.read_text(encoding="utf-8") == after
    ids = [comment["id"] for comment in made]
    await _step(made[0], "undo", after, text, ids=ids)
    for comment in made[:2]:
        _move(comment, 3, "XY")
    with pytest.raises(CommentActionError):
        await _step(made[0], "redo", text, after, ids=ids)
    assert path.read_text(encoding="utf-8") == text
    db = get_db()
    try:
        rows = db.execute("SELECT decision FROM doc_comments WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(ids),))
        assert [row["decision"] for row in rows] == [None, None, None]
    finally:
        db.close()


@pytest.mark.asyncio
async def test_a_place_an_open_page_posts_does_not_give_the_words_back(taken):
    """The page compared the two texts and shows the suggestion on the "Open" that is left."""
    path, owner, made = taken
    db = get_db()
    try:
        assert snapshot_reanchor.persist_client_positions(
            db, made["done"]["artifact_id"], _ONE, [{"id": made["done"]["id"], "from_off": 8, "to_off": 12}],
            verify_text=lambda: None) == 0
    finally:
        db.close()
    await _refused(path, owner, made["done"])


@pytest.mark.asyncio
async def test_a_suggestion_moved_by_hand_stays_where_it_was_put(taken):
    path, owner, made = taken
    _move(made["done"], 13, "Tail")
    await _step(made["remove"], "undo", _ONE, _BOTH)
    await _accept(made["done"], owner)
    assert path.read_text(encoding="utf-8") == "Status: Open Open\nDone one\n"


@pytest.mark.asyncio
async def test_an_undo_is_refused_even_if_the_later_accept_was_typed_away(taken):
    """The text then says nothing of the later accept, but the suggestion it took is still its to give back."""
    path, owner, made = taken
    await _accept(made["rebuild"], owner)
    _move(made["done"], 23, "one")
    await _accept(made["other"], owner)
    path.write_text(_ONE, encoding="utf-8")
    with pytest.raises(CommentActionError):
        await _step(made["remove"], "undo", _ONE, _BOTH)
    assert path.read_text(encoding="utf-8") == _ONE
    await _refused(path, owner, made["done"])


@pytest.mark.asyncio
async def test_redo_names_what_it_takes_afresh(taken):
    """Moved by hand between undo and redo, onto words the redo takes too: the next undo gives those back."""
    path, owner, made = taken
    await _step(made["remove"], "undo", _ONE, _BOTH)
    _move(made["done"], 9, "pen")
    await _step(made["remove"], "redo", _BOTH, _ONE)
    await _refused(path, owner, made["done"])
    await _step(made["remove"], "undo", _ONE, _BOTH)
    await _accept(made["done"], owner)
    assert path.read_text(encoding="utf-8") == "Status: ODone Open\nTail one\n"


@pytest.mark.asyncio
async def test_a_redo_whose_suggestion_was_moved_is_refused(taken):
    """Accepting it now would change other words than the accept that was undone, so there is nothing to repeat."""
    path, _owner, made = taken
    await _step(made["remove"], "undo", _ONE, _BOTH)
    _move(made["remove"], 18, "Tail")
    with pytest.raises(CommentActionError):
        await _step(made["remove"], "redo", _BOTH, _ONE)
    assert path.read_text(encoding="utf-8") == _BOTH


@pytest.mark.asyncio
async def test_words_an_accept_partly_retyped_are_taken_even_if_they_read_the_same(
        integration_client, doc, _registrable_roots):  # noqa: F811
    path, owner, _ = await _suggest_after(integration_client, doc, _BOTH, [])
    first, second = await _suggest(path, owner, [("Status:", None, "Open", 0), ("Tail", None, "Done", 18)])
    _set_place(first, 6, ": Open", _BOTH)
    _set_place(second, 8, "Open O", _BOTH)
    await _accept(first, owner)
    assert path.read_text(encoding="utf-8") == "StatusOpen Open\nTail one\n"
    await _refused(path, owner, second)


@pytest.mark.asyncio
async def test_the_accept_records_which_suggestions_it_took(taken):
    _path, _owner, made = taken
    db = get_db()
    try:
        receipt = json.loads(db.execute(
            "SELECT decision_metadata FROM doc_suggestion_history WHERE artifact_id=?",
            (made["done"]["artifact_id"],)).fetchone()[0])
    finally:
        db.close()
    assert {accepted: fields["took"] for accepted, fields in receipt.items()} == {
        made["remove"]["id"]: {made["done"]["id"]: 0}}


_THRICE = "Status: Open Open Open\nTail one two\n"


async def _on(path, owner, spots):
    """Suggest each (offset, words, new words) in ``_THRICE``; made on words that stand once, then put in place."""
    plain = [("Status:", 0), ("Tail", 23), ("one", 28), ("two", 32)]
    made = await _suggest(path, owner, [(quote, None, new, offset) for (quote, offset), (*_spot, new) in zip(plain, spots)])
    for comment, (start, words, _new) in zip(made, spots, strict=True):
        _set_place(comment, start, words, _THRICE)
    return made


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.parametrize(("gone", "start", "after"), [
    (8, 13, "Status: Open Done Open\nTail one two\n"),
    (8, 18, "Status: Open Open Done\nTail one two\n"),
    (13, 18, "Status: Open Open Done\nTail one two\n"),
])
async def test_an_undo_puts_a_suggestion_back_on_its_own_one_of_equal_words(
        integration_client, doc, _registrable_roots, gone, start, after, listed):  # noqa: F811
    """Comparing the texts can't say which "Open " came back."""
    path, owner, _ = await _suggest_after(integration_client, doc, _THRICE, [])
    remove, done = await _on(path, owner, [(gone, "Open ", ""), (start, "Open", "Done")])
    await _accept(remove, owner)
    await _step(remove, "undo", path.read_text(encoding="utf-8"), _THRICE)
    if listed:
        await _list_places(done["artifact_id"], path)
    await _accept(done, owner)
    assert path.read_text(encoding="utf-8") == after


@pytest.mark.asyncio
async def test_undoing_accept_all_puts_a_later_suggestion_back_on_its_own_words(
        integration_client, doc, _registrable_roots):  # noqa: F811
    """Made after the accept, on the "Open" that is left: the two that come back stand before it."""
    path, owner, _ = await _suggest_after(integration_client, doc, _THRICE, [])
    first, second = await _on(path, owner, [(8, "Open ", ""), (13, "Open ", "")])
    _accept_all(integration_client, first["artifact_id"])
    after = "Status: Open\nTail one two\n"
    assert path.read_text(encoding="utf-8") == after
    done, = await _suggest(path, owner, [("Open", None, "Done", 8)])
    await _step(first, "undo", after, _THRICE, ids=[first["id"], second["id"]])
    await _accept(done, owner)
    assert path.read_text(encoding="utf-8") == "Status: Open Open Done\nTail one two\n"


@pytest.mark.asyncio
async def test_a_suggestion_on_words_an_accept_put_in_is_there_again_after_undo_and_redo(
        integration_client, doc, _registrable_roots):  # noqa: F811
    path, owner, _ = await _suggest_after(integration_client, doc, _THRICE, [])
    first, = await _on(path, owner, [(13, "Open", "New words")])
    await _accept(first, owner)
    after = "Status: Open New words Open\nTail one two\n"
    done, = await _suggest(path, owner, [("words", None, "Done", 17)])
    await _step(first, "undo", after, _THRICE)
    await _refused(path, owner, done)
    await _step(first, "redo", _THRICE, after)
    await _accept(done, owner)
    assert path.read_text(encoding="utf-8") == "Status: Open New Done Open\nTail one two\n"


@pytest.mark.asyncio
async def test_undoing_accept_all_is_refused_while_later_accepts_stand(
        integration_client, doc, _registrable_roots):  # noqa: F811
    path, owner, _ = await _suggest_after(integration_client, doc, _THRICE, [])
    after = "Status: Open\nTail one two\n"
    first, second = await _on(path, owner, [(8, "Open ", ""), (13, "Open ", "")])
    _accept_all(integration_client, first["artifact_id"])
    rebuild, = await _on(path, owner, [(8, "Open", "Open Open Open")])
    await _accept(rebuild, owner)
    assert path.read_text(encoding="utf-8") == _THRICE
    await _on(path, owner, [(8, "Open ", ""), (13, "Open ", "")])
    _accept_all(integration_client, first["artifact_id"])
    assert path.read_text(encoding="utf-8") == after
    with pytest.raises(CommentActionError):
        await _step(first, "undo", after, _THRICE, ids=[first["id"], second["id"]])
    assert path.read_text(encoding="utf-8") == after


@pytest.mark.asyncio
@pytest.mark.parametrize("together", [False, True])
async def test_a_redo_is_refused_if_a_suggestion_was_moved_to_equal_words(
        integration_client, doc, _registrable_roots, together):  # noqa: F811
    """Doubling either "Open" gives the same text, but ``done`` was made on the one the first accept put in."""
    path, owner, _ = await _suggest_after(integration_client, doc, _THRICE, [])
    made = await _on(path, owner, [(8, "Open", "Open Open"), (28, "one", "1")][:1 + together])
    if together:
        _accept_all(integration_client, made[0]["artifact_id"])
    else:
        await _accept(made[0], owner)
    after = path.read_text(encoding="utf-8")
    done, = await _suggest(path, owner, [("two", None, "Done", after.index("two"))])
    _set_place(done, 13, "Open", after)
    ids = [comment["id"] for comment in made]
    await _step(made[0], "undo", after, _THRICE, ids=ids)
    _move(made[0], 13, "Open")
    with pytest.raises(CommentActionError):
        await _step(made[0], "redo", _THRICE, after, ids=ids)
    assert path.read_text(encoding="utf-8") == _THRICE
    await _refused(path, owner, done)


@pytest.mark.asyncio
@pytest.mark.parametrize("found_by", [None, "listing", "open page"])
async def test_words_an_undo_took_out_are_not_found_again_on_equal_words(
        integration_client, doc, _registrable_roots, found_by):  # noqa: F811
    """The accept made one "Open" two; ``done`` was made on the first of them. Only the redo brings that one back."""
    path, owner, _ = await _suggest_after(integration_client, doc, _THRICE, [])
    first, = await _on(path, owner, [(13, "Open", "Open Open")])
    await _accept(first, owner)
    after = "Status: Open Open Open Open\nTail one two\n"
    done, = await _suggest(path, owner, [("one", None, "Done", 33)])
    _set_place(done, 13, "Open", after)
    await _step(first, "undo", after, _THRICE)
    if found_by == "listing":
        await _list_places(done["artifact_id"], path)
    elif found_by == "open page":
        db = get_db()
        try:
            snapshot_reanchor.persist_client_positions(
                db, done["artifact_id"], _THRICE, [{"id": done["id"], "from_off": 13, "to_off": 17}],
                verify_text=lambda: None)
        finally:
            db.close()
    await _refused(path, owner, done)
    await _step(first, "redo", _THRICE, after)
    await _accept(done, owner)
    assert path.read_text(encoding="utf-8") == "Status: Open Done Open Open\nTail one two\n"


@pytest.mark.asyncio
async def test_an_undone_suggestion_returns_to_its_own_place_not_on_equal_words(
        integration_client, doc, _registrable_roots):  # noqa: F811
    """While it is accepted, a listing can put its own row on the same words elsewhere; the receipt still knows."""
    path, owner, _ = await _suggest_after(integration_client, doc, _THRICE, [])
    remove, = await _on(path, owner, [(13, "Open", "")])
    await _accept(remove, owner)
    after = "Status: Open  Open\nTail one two\n"
    _set_place(remove, 8, "Open", after)
    await _step(remove, "undo", after, _THRICE)
    await _accept(remove, owner)
    assert path.read_text(encoding="utf-8") == after


@pytest.mark.asyncio
async def test_an_undo_that_finds_the_text_there_refuses_its_own_suggestion_even_if_its_place_was_lost(taken):
    path, owner, made = taken
    path.write_text(_BOTH, encoding="utf-8")
    db = get_db()
    try:
        with write_transaction(db, scope="test_lose_version") as connection:
            connection.execute("UPDATE doc_comments SET snapshot_id=NULL WHERE id=?", (made["remove"]["id"],))
    finally:
        db.close()
    await _step(made["remove"], "undo", _ONE, _BOTH)
    await _list_places(made["remove"]["artifact_id"], path)
    await _refused(path, owner, made["remove"])


@pytest.mark.asyncio
async def test_an_undone_insertion_goes_after_the_words_it_was_made_on(
        integration_client, doc, _registrable_roots):  # noqa: F811
    """An insertion replaces nothing, so its place is not the range its accept changed."""
    text = "Open Open\nTail one\n"
    path, owner, (added,) = await _suggest_after(integration_client, doc, text, [(" new", "Tail", None)])
    _set_place(added, 5, "Open", text)
    await _accept(added, owner)
    after = "Open Open new\nTail one\n"
    assert path.read_text(encoding="utf-8") == after
    _set_place(added, 0, "Open", after)
    await _step(added, "undo", after, text)
    await _accept(added, owner)
    assert path.read_text(encoding="utf-8") == after
