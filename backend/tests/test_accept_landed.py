"""A stopped accept is judged by the save that follows it, so no later edit can hide whether its text went in."""
import asyncio
import sqlite3
from pathlib import Path

import pytest

from delegation_docs_fixtures import _registrable_roots, doc  # noqa: F401
from doceditor import comment_actions, comments as store
from doceditor.live_lane import Operation
from doceditor.live_publication_record import WriteActor
from tests.test_accept_receipt import (  # noqa: F401
    BEFORE, KINDS, _decide, live, ownership_scope, page, receipts, refusing)
from tests.test_document_live_suggestions import typing

AFTER = KINDS["insertion"][2]
EDITED = AFTER.replace("Heading one", "Heading note one")


def by_editor(page, text):
    from doceditor.document_save import DocumentSave, _write_document

    _write_document(DocumentSave(str(page.path), text, thread_id=page.owner), page.path, direct_user=True)


def by_guidance(page, text):
    from infra.guidance_history_paths import write_bytes

    write_bytes(page.path, text.encode())


SAVES = {"editor": by_editor, "guidance": by_guidance}


async def save(page, how, text):
    await asyncio.to_thread(SAVES[how], page, text)
    assert page.text == text


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("how", SAVES)
async def test_words_typed_between_the_quote_and_the_landed_text(page, how, batch):  # noqa: F811
    suggestion = await page.suggest(" one", True)
    with refusing("decision"):
        page.accept(suggestion)
    edited = AFTER.replace("Heading one", "Heading note one")
    await save(page, how, edited)
    await save(page, how, edited + "\nMore.\n")
    assert page.accept(suggestion, batch).status_code == 200
    assert page.text == edited + "\nMore.\n"
    assert store.get_comment(suggestion)["decision"] == "accepted"
    assert receipts(page.artifact) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("how", SAVES)
async def test_a_replacement_reworded_after_it_landed(page, how, batch):  # noqa: F811
    suggestion = await page.suggest("Heading one", False)
    with refusing("decision"):
        page.accept(suggestion)
    edited = AFTER.replace("Heading one", "Heading, then one")
    await save(page, how, edited)
    assert page.accept(suggestion, batch).status_code == 200
    assert page.text == edited


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("how", SAVES)
async def test_text_that_never_landed_is_not_mistaken_for_the_same_words(page, how, batch):  # noqa: F811
    class Stopped(BaseException):
        pass

    async def write(*_args):
        raise Stopped

    page.path.write_text(AFTER, encoding="utf-8")  # " one" already follows the quote
    suggestion = await page.suggest(" one", True)
    with pytest.raises(Stopped):
        await _decide(page, suggestion, write)
    await save(page, how, AFTER.replace("Last line.", "Last line, edited."))
    assert page.accept(suggestion, batch).status_code == 200
    assert page.text == AFTER.replace("Heading one", "Heading one one").replace("Last line.", "Last line, edited.")


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
async def test_another_accept_between_the_two_tries(page, batch):  # noqa: F811
    first = await page.suggest(" one", True)
    with refusing("decision"):
        page.accept(first)
    second = await page.suggest("Final line.", False, quote="Last line.")
    assert page.accept(second).status_code == 200
    both = AFTER.replace("Last line.", "Final line.")
    await save(page, "editor", both.replace("Heading one", "Heading note one"))
    assert page.accept(first, batch).status_code == 200
    assert page.text == both.replace("Heading one", "Heading note one")


@pytest.mark.asyncio
async def test_text_put_back_exactly_as_it_was_is_applied(page):  # noqa: F811
    suggestion = await page.suggest(" one", True)
    with refusing("decision"):
        page.accept(suggestion)
    await save(page, "editor", BEFORE)
    assert page.accept(suggestion).status_code == 200
    assert page.text == AFTER


@pytest.mark.asyncio
async def test_a_write_that_failed_after_landing_keeps_its_receipt_through_a_later_save(page):  # noqa: F811
    async def write(path, text, *_rest):
        Path(path).write_text(text, encoding="utf-8")
        raise PermissionError("refused after the rename")

    suggestion = await page.suggest(" one", True)
    with pytest.raises(PermissionError):
        await _decide(page, suggestion, write)
    edited = AFTER.replace("Heading one", "Heading note one")
    await save(page, "editor", edited)
    assert page.accept(suggestion).status_code == 200
    assert page.text == edited


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("flushed", [False, True])
async def test_a_live_document_typed_in_between(live, flushed, batch):  # noqa: F811
    suggestion = live.suggest(" one", True)
    with refusing("decision", live.database):
        with pytest.raises(comment_actions.CommentActionError):
            await live.accept(suggestion)
    typing(live.entry, 3, insert=" note")
    if flushed:
        owner = store.get_comment(suggestion)["author_thread_id"]
        await live.entry.lane.submit(Operation("flush", actor=WriteActor(owner, "project-alpha")))
    await live.accept(suggestion, batch)
    assert live.entry.live.text == live.entry.live.path.read_text() == "a b note one\nsecond\n"
    assert live.decision(suggestion) == "accepted"


@pytest.mark.asyncio
@pytest.mark.parametrize("put_in", [True, False])
async def test_a_save_in_the_gap_after_a_write_error(page, put_in):  # noqa: F811
    async def write(path, text, *_rest):
        if put_in:
            Path(path).write_text(text, encoding="utf-8")
        await asyncio.to_thread(SAVES["editor"], page, EDITED if put_in else page.text + "More.\n")
        raise PermissionError("refused after the rename")

    suggestion = await page.suggest(" one", True)
    with pytest.raises(PermissionError):
        await _decide(page, suggestion, write)
    assert page.accept(suggestion).status_code == 200
    assert page.text == (EDITED if put_in else AFTER + "More.\n")


@pytest.mark.asyncio
@pytest.mark.parametrize("how", SAVES)
async def test_only_the_note_is_refused_at_the_next_save(page, how):  # noqa: F811
    suggestion = await page.suggest(" one", True)
    with refusing("decision"):
        page.accept(suggestion)
    with refusing("note"):
        await asyncio.to_thread(SAVES[how], page, EDITED)
    await asyncio.to_thread(SAVES[how], page, EDITED + "More.\n")
    assert page.accept(suggestion).status_code == 200
    assert page.text == EDITED + "More.\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("how", SAVES)
async def test_every_write_is_refused_at_the_next_save(page, how):  # noqa: F811
    """The database locked by another writer, as it would be in use."""
    from infra.database import DB_PATH

    suggestion = await page.suggest(" one", True)
    with refusing("decision"):
        page.accept(suggestion)
    lock = sqlite3.connect(DB_PATH, isolation_level=None, check_same_thread=False)
    lock.execute("BEGIN IMMEDIATE")
    try:
        await asyncio.to_thread(SAVES[how], page, EDITED)
    except sqlite3.OperationalError:
        pass  # A save that is itself refused leaves the file as it was.
    finally:
        lock.execute("ROLLBACK")
        lock.close()
    if page.text != EDITED:
        await asyncio.to_thread(SAVES[how], page, EDITED)
    assert page.accept(suggestion).status_code == 200
    assert page.text == EDITED


@pytest.mark.asyncio
async def test_a_live_save_while_the_note_is_refused(live):  # noqa: F811
    suggestion = live.suggest(" one", True)
    with refusing("decision", live.database):
        with pytest.raises(comment_actions.CommentActionError):
            await live.accept(suggestion)
    typing(live.entry, 3, insert=" note")
    owner = store.get_comment(suggestion)["author_thread_id"]
    with refusing("note", live.database):
        await live.entry.lane.submit(Operation("flush", actor=WriteActor(owner, "project-alpha")))
    await live.accept(suggestion)
    assert live.entry.live.text == "a b note one\nsecond\n"
