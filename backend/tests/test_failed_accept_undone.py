"""A failed accept whose text reached the document puts that text back, so trying again just works.

The main case: the acceptance could not be saved, the text from just before the accept goes back
(disk and live), the suggestion stays open, and the caller gets the ordinary "try again" error.
The leftover case: the text changed in between or the put-back failed, so the text stays, a second
Accept is refused with the words that say so, and a reference ties the message to its log line.
"""
import asyncio
import json
import re
import sqlite3
import threading
from pathlib import Path

import pytest

from delegation_docs_fixtures import _OWNER, _mk_thread, _registrable_roots, doc  # noqa: F401
from doceditor import comments as store
from infra.failure_reference import PATTERN
from tests.test_shared_document_ownership import ownership_scope as ownership_scope

UNDONE = "Couldn’t accept this suggestion. Try again."
UNDONE_BATCH = "Couldn’t accept the suggestions. Try again."
KEPT = ("This change is already in the document, but the suggestion couldn’t be marked as accepted. "
        "Press Reject to close the suggestion. The document won’t change, but the suggestion’s author "
        "will see it as rejected.")


@pytest.fixture(autouse=True)
def clean_landed():
    from doceditor import comment_actions

    comment_actions.landed_accepts.clear()
    yield
    comment_actions.landed_accepts.clear()


def _locked(*_args, **_kwargs):
    raise sqlite3.OperationalError("database is locked")


def _thread_user(client, thread_id):
    from infra.database import get_db

    db = get_db()
    try:
        return db.execute("SELECT user_id FROM threads WHERE id=?", (thread_id,)).fetchone()[0]
    finally:
        db.close()


@pytest.fixture
def placed(integration_client, doc, _registrable_roots):
    """A registered "Heading" document under a new owner; the test writes its own suggestions."""
    from tools.artifacts import ArtifactRegisterTool

    async def make(text="Heading\n"):
        owner = _mk_thread(integration_client, _OWNER, title="Owner")
        moved = doc.parent / ".threads" / owner / doc.name
        moved.parent.mkdir(parents=True)
        doc.rename(moved)
        moved.write_text(text, encoding="utf-8")
        artifact = json.loads(await ArtifactRegisterTool().execute(path=str(moved), _thread_id=owner))["artifact"]["id"]
        return owner, moved, artifact

    async def suggest(moved, owner, quote, replacement, insert_after):
        from tools.documents import DocCommentCreateTool

        return json.loads(await DocCommentCreateTool().execute(
            doc_path=str(moved), quote=quote, replacement=replacement,
            insert_after=insert_after, _thread_id=owner))["comment"]

    return make, suggest


def _accept(integration_client, comment_id):
    return integration_client.post(
        f"/api/comments/{comment_id}/decision?token={_OWNER}", json={"decision": "accept"})


def _accept_all(integration_client, artifact_id):
    return integration_client.post(
        f"/api/artifacts/{artifact_id}/suggestions/accept-all", params={"token": _OWNER})


# --- The main case: the text goes back and accepting again just works. ---

@pytest.mark.asyncio
@pytest.mark.parametrize("replacement, insert_after", [
    (" one", True),                    # an insertion after its quote
    ("Heading one", False),            # a replacement that contains its quote
])
async def test_a_failed_single_accept_puts_its_text_back_on_disk(
        integration_client, doc, _registrable_roots, monkeypatch, placed, replacement, insert_after):
    from doceditor import comment_actions

    make, suggest = placed
    owner, moved, _artifact = await make()
    created = await suggest(moved, owner, "Heading", replacement, insert_after)

    with monkeypatch.context() as broken:
        broken.setattr(comment_actions, "record_decision", _locked)
        refused = _accept(integration_client, created["id"])
    assert (refused.status_code, refused.json()["kind"]) == (409, "unrecorded")
    assert refused.json()["detail"] == UNDONE
    assert moved.read_text(encoding="utf-8") == "Heading\n"
    assert store.get_comment(created["id"])["decision"] is None
    assert created["id"] not in comment_actions.landed_accepts

    # Accepting again with the landed set cleared, as after a server restart, puts the text in once.
    comment_actions.landed_accepts.clear()
    accepted = _accept(integration_client, created["id"])
    assert accepted.status_code == 200, accepted.text
    assert moved.read_text(encoding="utf-8") == "Heading one\n"


@pytest.mark.asyncio
async def test_a_failed_accept_all_puts_its_text_back_on_disk(
        integration_client, doc, _registrable_roots, monkeypatch, placed):
    from doceditor import comment_actions, comment_batch_actions

    make, suggest = placed
    owner, moved, artifact = await make()
    first = await suggest(moved, owner, "Heading", " one", True)
    second = await suggest(moved, owner, "Heading", " two", True)

    with monkeypatch.context() as broken:
        broken.setattr(comment_batch_actions, "_record_batch", _locked)
        refused = _accept_all(integration_client, artifact)
    assert (refused.status_code, refused.json()["kind"]) == (409, "unrecorded")
    assert refused.json()["detail"] == UNDONE_BATCH
    assert moved.read_text(encoding="utf-8") == "Heading\n"
    assert all(store.get_comment(row["id"])["decision"] is None for row in (first, second))
    assert not comment_actions.landed_accepts.intersection({first["id"], second["id"]})

    comment_actions.landed_accepts.clear()
    again = _accept_all(integration_client, artifact)
    assert again.status_code == 200, again.text
    assert sorted(again.json()["accepted"]) == sorted([first["id"], second["id"]])
    assert moved.read_text(encoding="utf-8") == "Heading one two\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
async def test_a_failed_accept_puts_back_a_file_with_windows_line_endings(
        integration_client, doc, _registrable_roots, monkeypatch, placed, batch):
    from doceditor import comment_actions, comment_batch_actions

    make, suggest = placed
    owner, moved, artifact = await make()
    before = b"Heading\r\nMore\r\n"
    moved.write_bytes(before)
    created = await suggest(moved, owner, "Heading", " one", True)

    with monkeypatch.context() as broken:
        if batch:
            broken.setattr(comment_batch_actions, "_record_batch", _locked)
            refused = _accept_all(integration_client, artifact)
        else:
            broken.setattr(comment_actions, "record_decision", _locked)
            refused = _accept(integration_client, created["id"])
    assert (refused.status_code, refused.json()["kind"]) == (409, "unrecorded")
    assert moved.read_bytes() == before


@pytest.mark.asyncio
async def test_a_failed_live_accept_puts_its_text_back(ownership_scope, tmp_path, monkeypatch):
    from doceditor import comment_actions
    from tests.test_document_live_file_tools import opened
    from tests.test_document_live_suggestions import legacy_writer, user_id

    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    artifact = scope["db"].execute(
        "SELECT id FROM artifact_identities WHERE path=?", (str(entry.live.path),)).fetchone()[0]
    row, _ = store.create_with_status(artifact, body="", author="author", author_kind="agent",
        author_thread_id=scope["owner"], anchor_text="b", from_off=2, to_off=3,
        replacement=" one", insert_after=True, db=scope["db"])
    entry.live.track_range(row["id"], 2, 3)

    async def accept():
        return await comment_actions.decide_suggestion(row["id"], "accept", user_id=user_id(scope),
            decided_by="user", actor_thread_id=None, write=legacy_writer)

    with monkeypatch.context() as broken:
        broken.setattr(comment_actions, "record_decision", _locked)
        with pytest.raises(comment_actions.CommentActionError) as refused:
            await accept()
    assert refused.value.kind == "unrecorded"
    assert refused.value.message == UNDONE
    assert entry.live.text == "a b\nsecond\n"
    assert entry.live.path.read_text() == "a b\nsecond\n"
    assert store.get_comment(row["id"], db=scope["db"])["decision"] is None
    assert row["id"] not in comment_actions.landed_accepts

    # Accepting again with the landed set cleared, as after a server restart, puts the text in once.
    comment_actions.landed_accepts.clear()
    await accept()
    assert entry.live.text == "a b one\nsecond\n"
    assert entry.live.path.read_text() == "a b one\nsecond\n"
    assert store.get_comment(row["id"], db=scope["db"])["decision"] == "accepted"
    await manager.close()


@pytest.mark.asyncio
async def test_a_failed_live_accept_all_puts_its_text_back(ownership_scope, tmp_path, monkeypatch):
    from doceditor import comment_actions, comment_batch_actions
    from tests.test_document_live_file_tools import opened
    from tests.test_document_live_suggestions import legacy_writer, user_id

    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    artifact = scope["db"].execute(
        "SELECT id FROM artifact_identities WHERE path=?", (str(entry.live.path),)).fetchone()[0]
    first, _ = store.create_with_status(artifact, body="", author="author", author_kind="agent",
        author_thread_id=scope["owner"], anchor_text="b", from_off=2, to_off=3,
        replacement=" one", insert_after=True, db=scope["db"])
    entry.live.track_range(first["id"], 2, 3)
    second, _ = store.create_with_status(artifact, body="", author="author", author_kind="agent",
        author_thread_id=scope["owner"], anchor_text="second", from_off=4, to_off=10,
        replacement="Second day", db=scope["db"])
    entry.live.track_range(second["id"], 4, 10)

    async def accept_all():
        return await comment_batch_actions.accept_all_open(
            artifact, user_id=user_id(scope), decided_by="user", actor_thread_id=None, write=legacy_writer)

    with monkeypatch.context() as broken:
        broken.setattr(comment_batch_actions, "_record_batch", _locked)
        with pytest.raises(comment_actions.CommentActionError) as refused:
            await accept_all()
    assert refused.value.kind == "unrecorded"
    assert refused.value.message == UNDONE_BATCH
    assert entry.live.text == "a b\nsecond\n"
    assert entry.live.path.read_text() == "a b\nsecond\n"
    assert not comment_actions.landed_accepts.intersection({first["id"], second["id"]})

    comment_actions.landed_accepts.clear()
    result = await accept_all()
    assert sorted(result["accepted"]) == sorted([first["id"], second["id"]])
    assert entry.live.text == "a b one\nSecond day\n"
    await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", ["B!", "b two"])  # without its quote, and with it
async def test_a_comment_on_the_replaced_words_is_back_on_them(ownership_scope, tmp_path, monkeypatch, replacement):
    from doceditor import comment_actions
    from doceditor.comment_anchoring import anchored_threads
    from tests.test_document_live_file_tools import opened
    from tests.test_document_live_suggestions import legacy_writer, user_id

    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    artifact = scope["db"].execute(
        "SELECT id FROM artifact_identities WHERE path=?", (str(entry.live.path),)).fetchone()[0]
    ids = [store.create_with_status(artifact, author_thread_id=scope["owner"], anchor_text="b", from_off=2, to_off=3,
                                    db=scope["db"], **fields)[0]["id"]
           for fields in ({"body": "", "author": "author", "author_kind": "agent", "replacement": replacement},
                          {"body": "why b?", "author": "person", "author_kind": "user"})]
    for identifier in ids:
        entry.live.track_range(identifier, 2, 3)
    with monkeypatch.context() as broken:
        broken.setattr(comment_actions, "record_decision", _locked)
        with pytest.raises(comment_actions.CommentActionError):
            await comment_actions.decide_suggestion(ids[0], "accept", user_id=user_id(scope),
                decided_by="user", actor_thread_id=None, write=legacy_writer)
    threads, _ = anchored_threads(artifact, str(entry.live.path), scope["db"])
    assert {row["id"]: (row["from_off"], row["to_off"], row["orphaned"]) for row in threads} == dict.fromkeys(ids, (2, 3, False))
    await manager.close()


# --- The leftover case: the text stays, a second Accept is refused, and the words say so. ---

@pytest.mark.asyncio
@pytest.mark.parametrize("replacement, insert_after, left", [
    (" one", True, "USER a b one\nsecond\n"),
    ("B!", False, "USER a B!\nsecond\n"),  # the quote itself is gone once this lands
])
async def test_a_live_accept_whose_text_changed_in_between_is_left_and_refused(
        ownership_scope, tmp_path, monkeypatch, replacement, insert_after, left):
    from doceditor import comment_actions
    from doceditor.comment_action_errors import UnrecordedKept
    from tests.test_document_live_file_tools import opened
    from tests.test_document_live_suggestions import legacy_writer, typing, user_id

    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    artifact = scope["db"].execute(
        "SELECT id FROM artifact_identities WHERE path=?", (str(entry.live.path),)).fetchone()[0]
    row, _ = store.create_with_status(artifact, body="", author="author", author_kind="agent",
        author_thread_id=scope["owner"], anchor_text="b", from_off=2, to_off=3,
        replacement=replacement, insert_after=insert_after, db=scope["db"])
    entry.live.track_range(row["id"], 2, 3)

    written, let_go = threading.Event(), threading.Event()

    def fail(*_args, **_kwargs):
        written.set()
        assert let_go.wait(10)
        raise sqlite3.OperationalError("database is locked")

    async def accept():
        return await comment_actions.decide_suggestion(row["id"], "accept", user_id=user_id(scope),
            decided_by="user", actor_thread_id=None, write=legacy_writer)

    try:
        with monkeypatch.context() as broken:
            broken.setattr(comment_actions, "record_decision", fail)
            pending = asyncio.create_task(accept())
            assert await asyncio.to_thread(written.wait, 10)
            typing(entry, 0)  # the person types while the decision write is failing
            await entry.live.commit_received()
            let_go.set()
            with pytest.raises(UnrecordedKept) as kept:
                await pending
        assert kept.value.kind == "unrecorded_kept"
        assert kept.value.message == KEPT
        assert re.fullmatch(PATTERN, kept.value.reference)
        assert kept.value.landed == (row["id"],)
        # The typing and the accepted text both stay.
        assert entry.live.text == left
        assert row["id"] in comment_actions.landed_accepts

        with pytest.raises(comment_actions.CommentActionError) as refused:
            await accept()
        assert refused.value.kind == "unrecorded_kept"
        assert refused.value.message == KEPT
        assert refused.value.reference == kept.value.reference
        assert entry.live.text == left
    finally:
        let_go.set()
        await manager.close()


@pytest.mark.asyncio
async def test_a_disk_accept_whose_document_changed_in_between_is_left_and_refused(
        integration_client, doc, _registrable_roots, monkeypatch, placed):
    from doceditor import comment_actions

    make, suggest = placed
    owner, moved, _artifact = await make()
    created = await suggest(moved, owner, "Heading", " one", True)

    def fail_and_write_over(*_args, **_kwargs):
        moved.write_text("Written over from outside\n", encoding="utf-8")
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as broken:
        broken.setattr(comment_actions, "record_decision", fail_and_write_over)
        refused = _accept(integration_client, created["id"])
    assert (refused.status_code, refused.json()["kind"]) == (409, "unrecorded_kept")
    assert refused.json()["detail"] == KEPT
    assert re.fullmatch(PATTERN, refused.json()["reference"])
    assert refused.json()["landed"] == [created["id"]]
    assert moved.read_text(encoding="utf-8") == "Written over from outside\n"
    assert created["id"] in comment_actions.landed_accepts

    again = _accept(integration_client, created["id"])
    assert (again.status_code, again.json()["kind"]) == (409, "unrecorded_kept")
    assert again.json()["detail"] == KEPT
    assert again.json()["reference"] == refused.json()["reference"]
    assert moved.read_text(encoding="utf-8") == "Written over from outside\n"

    # Reject closes the suggestion in this state, as the card's words say.
    closed = integration_client.post(
        f"/api/comments/{created['id']}/decision?token={_OWNER}", json={"decision": "reject"})
    assert closed.status_code == 200, closed.text
    assert store.get_comment(created["id"])["decision"] == "rejected"


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", [sqlite3.OperationalError("database is locked"), RuntimeError("not a database")])
async def test_a_put_back_that_fails_is_left_and_refused(
        integration_client, doc, _registrable_roots, monkeypatch, placed, cause):
    from doceditor import comment_actions
    from doceditor.comment_action_errors import UnrecordedKept

    make, suggest = placed
    owner, moved, _artifact = await make()
    created = await suggest(moved, owner, "Heading", " one", True)
    user_id = _thread_user(integration_client, owner)
    writes = []

    async def write(path, text, project, reason, expected_sha256=None, suggestion_author=None, accepted=(),
                    *, suppress_feedback=False):
        writes.append((text, suppress_feedback))
        if suppress_feedback:
            raise sqlite3.OperationalError("database is locked")  # the put-back write itself fails
        Path(path).write_text(text, encoding="utf-8")
        comment_actions.landed_accepts.update(accepted)
        return {"revision": "r1"}

    def fail(*_args, **_kwargs):
        raise cause

    with monkeypatch.context() as broken:
        broken.setattr(comment_actions, "record_decision", fail)
        with pytest.raises(UnrecordedKept) as kept:
            await comment_actions.decide_suggestion(
                created["id"], "accept", user_id=user_id, decided_by="Owner",
                actor_thread_id=None, write=write)
    assert kept.value.kind == "unrecorded_kept"
    assert kept.value.message == KEPT
    assert re.fullmatch(PATTERN, kept.value.reference)
    assert writes == [("Heading one\n", False), ("Heading\n", True)]
    assert moved.read_text(encoding="utf-8") == "Heading one\n"  # the accepted text stays
    assert created["id"] in comment_actions.landed_accepts

    again = _accept(integration_client, created["id"])
    assert (again.status_code, again.json()["kind"]) == (409, "unrecorded_kept")
    assert again.json()["detail"] == KEPT
    assert again.json()["reference"] == kept.value.reference
    assert again.json()["landed"] == [created["id"]]


@pytest.mark.asyncio
async def test_an_accept_all_whose_document_changed_in_between_names_what_stayed(
        integration_client, doc, _registrable_roots, monkeypatch, placed):
    from doceditor import comment_batch_actions

    make, suggest = placed
    owner, moved, artifact = await make()
    first = await suggest(moved, owner, "Heading", " one", True)
    second = await suggest(moved, owner, "Heading", " two", True)

    def fail_and_write_over(*_args, **_kwargs):
        moved.write_text("Written over from outside\n", encoding="utf-8")
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as broken:
        broken.setattr(comment_batch_actions, "_record_batch", fail_and_write_over)
        refused = _accept_all(integration_client, artifact)
    assert (refused.status_code, refused.json()["kind"]) == (409, "unrecorded_kept")
    assert refused.json()["detail"] == KEPT
    assert re.fullmatch(PATTERN, refused.json()["reference"])
    assert sorted(refused.json()["landed"]) == sorted([first["id"], second["id"]])
    assert moved.read_text(encoding="utf-8") == "Written over from outside\n"