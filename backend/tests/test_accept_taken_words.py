"""A suggestion whose words an accept changed gets them back only from undoing that accept, or by being moved.

The same text can come back made of other words, so neither the text nor a place an open page posts decides it.
"""
import json

import pytest

from delegation_docs_fixtures import _OWNER, _registrable_roots, doc  # noqa: F401
from test_accept_follows_moved_text import _set_place, _step, _suggest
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
async def test_an_undo_that_wrote_the_file_and_stopped_gives_the_words_back_when_it_is_repeated(taken):
    path, owner, made = taken
    path.write_text(_BOTH, encoding="utf-8")
    await _step(made["remove"], "undo", _ONE, _BOTH)
    await _accept(made["done"], owner)
    assert path.read_text(encoding="utf-8") == "Status: Done Open\nTail one\n"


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
async def test_an_undo_does_not_give_back_words_a_later_accept_took(taken):
    """Moved by hand since the first accept took it, then taken by a second one that still stands."""
    path, owner, made = taken
    await _accept(made["rebuild"], owner)
    _move(made["done"], 23, "one")
    await _accept(made["other"], owner)
    path.write_text(_ONE, encoding="utf-8")
    await _step(made["remove"], "undo", _ONE, _BOTH)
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
