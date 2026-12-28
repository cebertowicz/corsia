"""A place taken before a comment was moved never replaces the move, whichever of the two arrives first."""
import asyncio
import threading

import pytest

from doceditor import comment_state_updates, comments, live_comments, live_publisher, live_runtime
from doceditor.live_lane import Operation
from doceditor.live_publication_record import Publication, WriteActor
from doceditor.live_runtime import LiveDocuments
from doceditor.live_store import LiveStore, StoreRefused
from infra import app_loop
from infra.database import get_db, write_transaction
from tests.test_document_live_damaged_fallback import _corrupt_page
from tests.test_document_live_file_tools import opened
from tests.test_document_live_lane import insert
from tests.test_document_live_suggestions import typing
from tests.test_live_comment_anchor_move import commented, listed, move, place
from tests.test_shared_document_ownership import ownership_scope as ownership_scope
from tools.documents import DocCommentUpdateTool


class Page:
    """A document open on the app's loop, with a comment on "second" and its saves held back until asked."""

    def __init__(self, scope, manager, entry):
        self.scope, self.manager, self.entry = scope, manager, entry
        self.publish = entry.lane.published
        entry.lane.published = self.owe

    def owe(self):
        self.entry.publisher.drained = False  # as when a save is told of, without starting to work it off

    async def save(self):
        """Save the document; what it tells the comments stays owed."""
        await self.entry.lane.submit(Operation("flush", actor=WriteActor(self.scope["owner"], "project-alpha")))

    async def tell_comments(self):
        self.publish()
        await self.published()

    async def published(self):
        async def drained():
            while await asyncio.to_thread(self.entry.publisher.store.next_publication):
                await asyncio.sleep(0.01)
        await asyncio.wait_for(drained(), 5)

    def stored(self):
        return tuple(self.scope["db"].execute(
            "SELECT anchor_text, from_off, to_off FROM doc_comments WHERE id='moved'").fetchone())


@pytest.fixture
async def page(ownership_scope, tmp_path, monkeypatch):
    manager, entry, _ = await opened(ownership_scope, tmp_path, monkeypatch)
    app_loop.capture(asyncio.get_running_loop())
    opened_page = Page(ownership_scope, manager, entry)
    try:
        await commented(ownership_scope, entry)
        yield opened_page
    finally:
        await opened_page.manager.close()
        app_loop.clear()


@pytest.fixture
def held_back(monkeypatch):
    """Moves committed but not yet followed on the open document, in the order they were made."""
    waiting, submit = [], app_loop.submit
    def hold(coroutine):
        if coroutine.__name__ == "follow_move":
            waiting.append(coroutine)
        else:
            submit(coroutine)
    monkeypatch.setattr(app_loop, "submit", hold)
    yield waiting
    for coroutine in waiting:
        coroutine.close()


@pytest.fixture
def untold(monkeypatch):
    """Moves committed whose effect has not run at all yet."""
    waiting = []
    monkeypatch.setattr(comment_state_updates, "_follow_on_page", lambda *move: waiting.append(move))
    return waiting


@pytest.mark.asyncio
async def test_a_save_captured_before_the_move_does_not_undo_it(page):
    await page.save()
    typing(page.entry, 0, insert="NEW ")
    await page.save()
    await move(page.scope, "eco", 9, 12)
    await page.tell_comments()
    assert page.stored() == ("eco", 9, 12)
    assert place(await listed(page.scope, page.entry)) == ("eco", 9, 12)


@pytest.mark.asyncio
async def test_a_save_told_in_the_instant_after_the_commit_does_not_undo_the_move(page, untold):
    typing(page.entry, 0, insert="NEW ")
    await page.save()
    typing(page.entry, 0, insert="MORE ")
    await page.save()
    await move(page.scope, "eco", 14, 17)
    await page.tell_comments()
    assert len(untold) == 1
    assert page.stored() == ("eco", 14, 17)


@pytest.mark.asyncio
async def test_a_save_captured_before_the_move_is_followed_leaves_it_and_the_next_save_places_it(page, held_back):
    await move(page.scope, "eco", 5, 8)
    typing(page.entry, 0, insert="NEW ")
    await page.save()
    await page.tell_comments()
    assert page.stored() == ("eco", 5, 8)
    await held_back.pop()
    typing(page.entry, 0, insert="MORE ")
    await page.save()
    await page.tell_comments()
    assert page.stored() == ("eco", 14, 17)


class MovedWhileCopied(dict):
    """Ranges whose first copy lets a waiting move arrive as soon as the loop is free: during a copy on another thread."""

    def __init__(self, ranges, arriving):
        super().__init__(ranges)
        self.arriving, self.loop, self.on_loop = arriving, asyncio.get_running_loop(), threading.get_ident()

    def __iter__(self):  # makes dict(self) read each range through __getitem__
        return iter(list(super().keys()))

    def keys(self):
        return list(super().keys())

    def __getitem__(self, identifier):
        span = super().__getitem__(identifier)
        if self.arriving:
            followed = asyncio.run_coroutine_threadsafe(self.arriving.pop(), self.loop)
            if threading.get_ident() != self.on_loop:
                followed.result(5)
        return span


@pytest.mark.asyncio
async def test_the_one_save_of_a_damaged_store_does_not_undo_a_move_that_arrives_during_it(page, held_back):
    live = page.entry.live
    live.viewer_actor = lambda: WriteActor(page.scope["owner"], "project-alpha")
    await move(page.scope, "eco", 5, 8)
    insert(live, "received", "RECEIVED ")
    _corrupt_page("live")(live.store.path)
    live.ranges = MovedWhileCopied(live.ranges, held_back)
    with pytest.raises(StoreRefused):
        await live.commit_received()
    await asyncio.sleep(0)
    await page.entry.lane._worker
    assert live.path.read_text() == live.text and live.text.startswith("RECEIVED ")
    assert not held_back and live.moves == {"moved": 1}  # the move did arrive
    assert page.stored() == ("eco", 5, 8)


@pytest.mark.asyncio
async def test_a_list_before_the_move_is_followed_returns_the_new_place(page, held_back):
    await move(page.scope, "eco", 5, 8)
    assert place(await listed(page.scope, page.entry)) == ("eco", 5, 8)


@pytest.mark.asyncio
async def test_a_list_in_the_instant_after_the_commit_returns_the_new_place(page, untold):
    await move(page.scope, "eco", 5, 8)
    assert place(await listed(page.scope, page.entry)) == ("eco", 5, 8)


def moved_while_rows_are_read(monkeypatch, scope, *to):
    """The rows a reader gets are the ones stored before the move; the move is followed before it uses them."""
    read = live_comments.run_in_db
    async def run(function, *args):
        monkeypatch.setattr(live_comments, "run_in_db", read)
        rows = await read(function, *args)
        await move(scope, *to)
        await asyncio.sleep(0.05)
        return rows
    monkeypatch.setattr(live_comments, "run_in_db", run)


@pytest.mark.asyncio
@pytest.mark.parametrize("reload", [True, False])
async def test_rows_read_before_the_move_do_not_track_the_old_place(page, monkeypatch, reload):
    moved_while_rows_are_read(monkeypatch, page.scope, "eco", 5, 8)
    answer = await live_comments.positions(page.entry, page.entry.artifact_id, reload=reload)
    assert answer["ranges"] == [{"id": "moved", "from_off": 5, "to_off": 8}]
    assert page.entry.live.ranges["moved"] == (5, 8)


@pytest.mark.asyncio
async def test_an_outside_write_judged_on_rows_from_before_the_move_does_not_replace_it(page, monkeypatch):
    moved_while_rows_are_read(monkeypatch, page.scope, "a b", 0, 3)
    page.entry.live.path.write_text("a b\nthird\n", encoding="utf-8")
    await page.entry.lane.take_outside_change()
    assert page.entry.live.text == "a b\nthird\n"
    assert page.entry.live.ranges["moved"] == (0, 3)


@pytest.mark.asyncio
async def test_two_moves_that_arrive_in_the_wrong_order_end_at_the_later_one(page, held_back):
    await move(page.scope, "eco", 5, 8)
    await move(page.scope, "a b", 0, 3)
    while held_back:
        await held_back.pop()
    assert page.entry.live.ranges["moved"] == (0, 3)
    assert place(await listed(page.scope, page.entry)) == ("a b", 0, 3)


def rolled_back_move(page, fields):
    db = get_db()
    try:
        with pytest.raises(RuntimeError), write_transaction(db, scope="patch_agent_comment") as connection:
            comment_state_updates.update_comment(connection, "moved", fields, actor_thread_id=page.scope["owner"])
            raise RuntimeError("the call failed after the move")
    finally:
        db.close()


@pytest.mark.asyncio
async def test_a_move_that_rolled_back_leaves_the_comment_followed_as_before(page):
    rolled_back_move(page, {"anchor_text": "eco", "from_off": 5, "to_off": 8})
    typing(page.entry, 6, insert="XX")  # only the tracked range knows "seXXcond" is the same words
    assert place(await listed(page.scope, page.entry)) == ("seXXcond", 4, 12)
    await page.save()
    await page.tell_comments()
    assert page.stored() == ("seXXcond", 4, 12)


@pytest.mark.asyncio
async def test_a_rolled_back_move_does_not_hide_the_real_one_before_it(page):
    typing(page.entry, 0, insert="NEW ")
    await page.save()
    await move(page.scope, "eco", 9, 12)
    rolled_back_move(page, {"anchor_text": "a b", "from_off": 4, "to_off": 7})
    await page.tell_comments()
    assert page.stored() == ("eco", 9, 12)


@pytest.mark.asyncio
async def test_a_save_still_owed_from_an_earlier_opening_does_not_undo_the_move(page):
    typing(page.entry, 0, insert="NEW ")
    await page.save()
    await move(page.scope, "eco", 9, 12)
    path, artifact_id = page.entry.live.path, page.entry.artifact_id
    await page.manager.evict(artifact_id, page.entry, can_evict=lambda: True)
    page.entry = await page.manager.open(artifact_id, path)
    page.publish = page.entry.publisher.notify
    await page.tell_comments()
    assert page.stored() == ("eco", 9, 12)
    assert place(await listed(page.scope, page.entry)) == ("eco", 9, 12)


async def restarted(page, monkeypatch):
    """The app stops with the last save still owed to the comments, and comes back with nothing in memory."""
    entry, manager = page.entry, page.manager
    entry.publisher.stop()
    await manager.close()
    page.manager = LiveDocuments(manager.root, workspace=page.scope["workspace"], db_path=manager.db_path)
    monkeypatch.setattr(live_runtime, "_manager", page.manager)
    return entry.artifact_id, entry.live.path, entry.live.store.path


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before", "after"])
async def test_a_move_either_side_of_a_restart_outlives_a_save_owed_from_before_it(page, monkeypatch, when):
    typing(page.entry, 0, insert="NEW ")
    await page.save()
    if when == "before":
        await move(page.scope, "eco", 9, 12)
    artifact_id, path, state = await restarted(page, monkeypatch)
    if when == "after":
        await move(page.scope, "eco", 9, 12)  # the document is closed now
    store = LiveStore(state)
    owed = store.next_publication()
    assert owed is not None and owed.publication.ranges == {"moved": [8, 14]}  # taken before the move
    live_publisher.publish_one(store, owed)
    assert page.stored() == ("eco", 9, 12)
    page.entry = await page.manager.open(artifact_id, path)
    assert place(await listed(page.scope, page.entry)) == ("eco", 9, 12)
    typing(page.entry, 0, insert="MORE ")
    await page.save()
    await page.published()
    assert page.stored() == ("eco", 14, 17)


@pytest.mark.asyncio
async def test_a_move_on_the_closed_document_outlives_a_save_still_owed(page):
    typing(page.entry, 0, insert="NEW ")
    await page.save()
    await page.manager.evict(page.entry.artifact_id, page.entry, can_evict=lambda: True)
    await move(page.scope, "eco", 9, 12)
    await page.tell_comments()
    assert page.stored() == ("eco", 9, 12)


@pytest.mark.asyncio
@pytest.mark.parametrize("reload", [True, False])
async def test_a_page_opened_before_the_move_is_followed_is_given_the_new_place(page, held_back, reload):
    await move(page.scope, "eco", 5, 8)
    answer = await live_comments.positions(page.entry, page.entry.artifact_id, reload=reload)
    assert answer["ranges"] == [{"id": "moved", "from_off": 5, "to_off": 8}]
    typing(page.entry, 0, insert="NEW ")
    await held_back.pop()  # nothing is left to follow, and the place already followed is kept
    assert page.entry.live.ranges["moved"] == (9, 12)
    await page.save()
    await page.tell_comments()
    assert page.stored() == ("eco", 9, 12)


@pytest.mark.asyncio
@pytest.mark.parametrize("moves", [False, True])
async def test_a_save_of_words_typed_over_gives_no_place_to_a_comment_moved_since(page, moves):
    typing(page.entry, 4, delete=6, insert="Handoff")
    await page.save()
    if moves:
        await move(page.scope, "a b", 0, 3)
    await page.tell_comments()
    typed = [tuple(row) for row in page.scope["db"].execute("SELECT anchor_text FROM doc_comment_typed_places")]
    assert typed == ([] if moves else [("Handoff",)])
    assert page.stored() == (("a b", 0, 3) if moves else ("second", 4, 10))
    assert place(await listed(page.scope, page.entry)) == (("a b", 0, 3) if moves else ("Handoff", 4, 11))


@pytest.mark.asyncio
async def test_only_a_move_is_counted_and_the_count_is_not_shown(page):
    def count():
        return page.scope["db"].execute("SELECT anchor_moves FROM doc_comments WHERE id='moved'").fetchone()[0]
    typing(page.entry, 0, insert="NEW ")
    await page.save()
    await page.tell_comments()
    await DocCommentUpdateTool().execute("moved", _thread_id=page.scope["owner"], body="other words")
    assert page.stored() == ("second", 8, 14) and count() == 0
    answer = await move(page.scope, "eco", 9, 12)
    assert count() == 1
    assert "anchor_moves" not in {*answer, *await listed(page.scope, page.entry)}


def test_a_saved_record_names_moves_only_when_a_range_shows_one():
    record = Publication("actor", None, None, b"mirror", {"path": "live.md", "plain": True}, ranges={"c": (0, 1)}, moves={})
    assert '"moves"' not in record.encode()
    assert Publication.decode(record.encode()).moves is None
    moved = Publication("actor", None, None, b"mirror", {"path": "live.md", "plain": True}, moves={"c": 7})
    assert Publication.decode(moved.encode()).moves == {"c": 7}


# --- A move the document has no place for ---------------------------------------------------------


@pytest.mark.asyncio
async def test_words_typed_above_make_the_offsets_stale_and_the_move_lands_on_the_words(page):
    typing(page.entry, 0, insert="NEW ")
    assert place(await move(page.scope, "eco", 5, 8)) == ("eco", 9, 12)
    assert page.stored() == ("eco", 9, 12)


@pytest.mark.asyncio
@pytest.mark.parametrize("is_open", [True, False], ids=["open", "closed"])
@pytest.mark.parametrize("fields, reason", [
    ({"anchor_text": "gone", "from_off": 5, "to_off": 9}, "doesn't hold anchor_text"),
    ({"anchor_text": "o", "from_off": 0, "to_off": 1}, "more than once (line 2, 3)"),
    ({"from_off": 5, "to_off": 8}, "Send anchor_text with the words"),
], ids=["words not there", "words there twice", "offsets alone"])
async def test_a_move_with_no_place_is_refused_and_changes_nothing(page, fields, reason, is_open):
    typing(page.entry, 11, insert="foo\n")
    await page.save()
    await page.tell_comments()
    if not is_open:
        await page.manager.evict(page.entry.artifact_id, page.entry, can_evict=lambda: True)
    before = comments.get_comment("moved", db=page.scope["db"])
    answer = await DocCommentUpdateTool().execute(
        "moved", _thread_id=page.scope["owner"], resolved=True, body="other words", **fields)
    assert answer.startswith("Error: Nothing in this call was saved") and reason in answer
    assert comments.get_comment("moved", db=page.scope["db"]) == before


@pytest.mark.asyncio
async def test_a_decided_suggestion_is_still_moved_by_its_offsets(page):
    page.scope["db"].execute("UPDATE doc_comments SET replacement='eco', decision='accepted' WHERE id='moved'")
    page.scope["db"].commit()
    assert place(await move(page.scope, "earlier words", 5, 8)) == ("earlier words", 5, 8)
