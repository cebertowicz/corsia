"""An accept that stops partway can be tried again, and its text is never put in twice.

The faults are the database's own: a trigger refuses the write, so every path to it fails as it would in use. Nothing
the server holds in memory helps the second try: it reads the document and the stored receipt, as after a restart.
"""
import asyncio
import json
import re
import shutil
import sqlite3
from contextlib import contextmanager, suppress
from pathlib import Path

import pytest

from delegation_docs_fixtures import _OWNER, _mk_thread, _registrable_roots, doc  # noqa: F401
from doceditor import comment_actions, comment_batch_actions, comments as store
from infra.failure_reference import PATTERN
from tests.test_shared_document_ownership import ownership_scope as ownership_scope

BEFORE = "# Title\n\nHeading\n\nLast line.\n"
# One of each kind of suggestion on "Heading", and the document once it is accepted.
KINDS = {
    "insertion": (" one", True, BEFORE.replace("Heading", "Heading one")),
    "replacement": ("Name", False, BEFORE.replace("Heading", "Name")),
    "replacement holding its quote": ("Heading one", False, BEFORE.replace("Heading", "Heading one")),
    "deletion": ("", False, BEFORE.replace("Heading", "")),
}
FAULTS = {
    "decision": "BEFORE UPDATE OF decision ON doc_comments WHEN NEW.decision IS NOT NULL",
    "receipt": "BEFORE INSERT ON doc_suggestion_history",
    "note": "BEFORE UPDATE OF decision_metadata ON doc_suggestion_history",
}


@contextmanager
def refusing(what: str, path: str | None = None):
    """Make the database refuse one kind of write."""
    from infra.database import get_db

    def run(sql):
        db = sqlite3.connect(path) if path else get_db()
        try:
            db.execute(sql)
            db.commit()
        finally:
            db.close()

    run(f"CREATE TRIGGER refused {FAULTS[what]} BEGIN SELECT RAISE(ABORT, 'forced'); END")
    try:
        yield
    finally:
        run("DROP TRIGGER refused")


def receipts(artifact: str) -> list[str]:
    """The metadata of every receipt stored for the document; ``{}`` is an accept that hasn't finished."""
    from infra.database import get_db

    db = get_db()
    try:
        return [row[0] for row in db.execute(
            "SELECT decision_metadata FROM doc_suggestion_history WHERE artifact_id=?", (artifact,))]
    finally:
        db.close()


class Page:
    """A registered document with suggestions on it, used as the person's browser uses it."""

    def __init__(self, client, doc):
        self.client = client
        self.owner = _mk_thread(client, _OWNER, title="Owner")
        self.path = doc.parent / ".threads" / self.owner / doc.name
        self.path.parent.mkdir(parents=True)
        doc.rename(self.path)
        self.path.write_text(BEFORE, encoding="utf-8")
        self.artifact = ""

    async def suggest(self, replacement, insert_after, quote="Heading") -> str:
        from tools.artifacts import ArtifactRegisterTool
        from tools.documents import DocCommentCreateTool

        if not self.artifact:
            registered = json.loads(await ArtifactRegisterTool().execute(path=str(self.path), _thread_id=self.owner))
            self.artifact = registered["artifact"]["id"]
        return json.loads(await DocCommentCreateTool().execute(
            doc_path=str(self.path), quote=quote, replacement=replacement, insert_after=insert_after,
            _thread_id=self.owner))["comment"]["id"]

    def decide(self, comment_id, decision="accept"):
        return self.client.post(f"/api/comments/{comment_id}/decision?token={_OWNER}", json={"decision": decision})

    def accept(self, comment_id, batch=False):
        if not batch:
            return self.decide(comment_id)
        return self.client.post(f"/api/artifacts/{self.artifact}/suggestions/accept-all?token={_OWNER}")

    def reopen(self, comment_id):
        return self.client.patch(f"/api/comments/{comment_id}?token={_OWNER}", json={
            "resolved": False, "delivery_policy": "document-held"})

    def shown(self, comment_id) -> dict:
        """The suggestion as the page's own read returns it."""
        listed = self.client.get(f"/api/artifacts/{self.artifact}/comments?token={_OWNER}")
        assert listed.status_code == 200, listed.text
        return next(row for row in listed.json()["comments"] if row["id"] == comment_id)

    @property
    def text(self) -> str:
        return self.path.read_text(encoding="utf-8")


@pytest.fixture
def page(integration_client, doc, _registrable_roots):  # noqa: F811
    return Page(integration_client, doc)


def assert_try_again(response, kind, several=False) -> str:
    """The person is told to try again; returns the reference they are shown."""
    assert (response.status_code, response.json().get("kind")) == (409, kind), response.text
    what = "the suggestions" if several else "this suggestion"
    start = f"Couldn’t accept {what}. Try again. Reference: "
    detail = response.json()["detail"]
    reference = detail.removeprefix(start)
    assert detail.startswith(start) and re.fullmatch(PATTERN, reference), detail
    return reference


@pytest.mark.asyncio
@pytest.mark.parametrize("batches", [(False, False), (False, True), (True, False), (True, True)])
@pytest.mark.parametrize("kind", KINDS)
async def test_an_accept_whose_decision_was_not_saved_is_finished_by_the_next(page, caplog, kind, batches):
    replacement, insert_after, after = KINDS[kind]
    suggestion = await page.suggest(replacement, insert_after)

    with refusing("decision"):
        reference = assert_try_again(page.accept(suggestion, batches[0]), "unrecorded", batches[0])
    assert f"['{suggestion}'] stopped (unrecorded, reference {reference})" in caplog.text
    assert page.text == after
    shown = page.shown(suggestion)
    assert shown["decision"] is None
    assert not shown.get("orphaned") and not shown.get("text_changed"), "Accept must stay on for the second try"
    assert "_unfinished_accept" not in shown

    again = page.accept(suggestion, batches[1])
    assert again.status_code == 200, again.text
    assert page.text == after
    assert store.get_comment(suggestion)["decision"] == "accepted"
    assert receipts(page.artifact) == []  # nothing holds the text before the first try, so there is no undo


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
async def test_an_accept_whose_receipt_is_refused_leaves_the_document_alone(page, caplog, batch):
    suggestion = await page.suggest(" one", True)
    with refusing("receipt"):
        reference = assert_try_again(page.accept(suggestion, batch), "unavailable", batch)
    assert f"['{suggestion}'] stopped (unavailable, reference {reference})" in caplog.text
    assert page.text == BEFORE
    assert page.accept(suggestion, batch).status_code == 200
    assert page.text == KINDS["insertion"][2]


def _locked(*_args, **_kwargs):
    raise sqlite3.OperationalError("database is locked")


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
async def test_an_agents_accept_that_fails_right_after_the_file_is_saved_is_the_same_retry(page, monkeypatch, batch):
    from registry import service
    from tools.documents import DocCommentUpdateTool

    suggestion = await page.suggest(" one", True)

    async def accept():
        return await DocCommentUpdateTool().execute(
            comment_id=suggestion, decision="accept", **({"all_from_author": True} if batch else {}),
            _thread_id=page.owner)

    with monkeypatch.context() as broken:
        broken.setattr(service, "register_write_strict", _locked)
        answer = await accept()
    assert f"Couldn’t accept {'the suggestions' if batch else 'this suggestion'}. Try again. Reference: " in answer
    assert page.text == KINDS["insertion"][2]
    answer = await accept()
    assert not answer.startswith("Error"), answer
    assert page.text == KINDS["insertion"][2]
    assert store.get_comment(suggestion)["decision"] == "accepted"


@pytest.mark.asyncio
async def test_accept_all_that_fails_between_the_text_and_its_decisions_is_the_same_retry(page, monkeypatch):
    suggestion = await page.suggest(" one", True)
    with monkeypatch.context() as broken:
        broken.setattr(comment_batch_actions, "discard_new_edit_item", _locked)
        assert_try_again(page.accept(suggestion, batch=True), "unrecorded", several=True)
    assert page.accept(suggestion, batch=True).status_code == 200
    assert page.text == KINDS["insertion"][2]


async def _decide(page, suggestion, write, batch=False):
    from infra.database import get_db

    db = get_db()
    try:
        user = db.execute("SELECT user_id FROM threads WHERE id=?", (page.owner,)).fetchone()[0]
    finally:
        db.close()
    common = {"user_id": user, "decided_by": "user", "actor_thread_id": None, "write": write}
    if batch:
        return await comment_batch_actions.accept_all_open(page.artifact, **common)
    return await comment_actions.decide_suggestion(suggestion, "accept", **common)


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("landed", [False, True])
async def test_a_server_that_stops_during_the_save_leaves_enough_to_finish(page, landed, batch):
    class Stopped(BaseException):
        """Nothing after it runs, as when the process ends."""

    async def write(path, text, *_rest):
        if landed:
            Path(path).write_text(text, encoding="utf-8")
        raise Stopped

    suggestion = await page.suggest(" one", True)
    with pytest.raises(Stopped):
        await _decide(page, suggestion, write, batch)
    assert receipts(page.artifact) == ["{}"]
    assert page.accept(suggestion, batch).status_code == 200
    assert page.text == KINDS["insertion"][2]
    assert "{}" not in receipts(page.artifact)


@pytest.mark.asyncio
async def test_a_refused_save_takes_its_receipt_back(page):
    async def write(*_args):
        raise PermissionError("refused")

    suggestion = await page.suggest(" one", True)
    with pytest.raises(PermissionError):
        await _decide(page, suggestion, write)
    assert receipts(page.artifact) == []
    assert store.get_comment(suggestion)["decision_event_id"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("kind", ["insertion", "replacement", "replacement holding its quote"])
async def test_an_edit_elsewhere_does_not_hide_that_the_text_is_in(page, kind, batch):
    from doceditor.document_save import DocumentSave, _write_document

    replacement, insert_after, after = KINDS[kind]
    suggestion = await page.suggest(replacement, insert_after)
    with refusing("decision"):
        page.accept(suggestion)
    edited = "New first line.\n\n" + after
    # Through CORSIA's own save: a file changed outside it before any save leaves no proof that the text went in.
    save = DocumentSave(str(page.path), edited, thread_id=page.owner)
    await asyncio.to_thread(_write_document, save, page.path, direct_user=True)
    assert page.accept(suggestion, batch).status_code == 200
    assert page.text == edited
    assert store.get_comment(suggestion)["decision"] == "accepted"


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("kind", ["insertion", "replacement", "replacement holding its quote"])
async def test_text_taken_out_after_a_stopped_accept_goes_in_once(page, kind, batch):
    """As when the server stopped before the write: the document has changed and the text isn't in it."""
    replacement, insert_after, after = KINDS[kind]
    suggestion = await page.suggest(replacement, insert_after)
    with refusing("decision"):
        page.accept(suggestion)
    page.path.write_text(BEFORE.replace("Last line.", "Last line, edited."), encoding="utf-8")
    assert page.accept(suggestion, batch).status_code == 200
    assert page.text == after.replace("Last line.", "Last line, edited.")
    assert store.get_comment(suggestion)["decision"] == "accepted"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind, reason", [
    ("insertion", comment_actions.INSERT_STALE_MESSAGE), ("replacement", comment_actions.STALE_MESSAGE)])
async def test_a_stopped_accept_whose_words_are_gone_is_refused_as_any_other(page, kind, reason):
    suggestion = await page.suggest(*KINDS[kind][:2])
    with refusing("decision"):
        page.accept(suggestion)
    edited = "# Title\n\nSomething else.\n\nLast line.\n"
    page.path.write_text(edited, encoding="utf-8")
    refused = page.accept(suggestion)
    assert refused.status_code == 409 and refused.json()["detail"] == reason
    skipped = page.accept(suggestion, batch=True).json()
    assert skipped["accepted"] == [] and skipped["skipped"][0]["reason"] == reason
    assert page.text == edited
    assert page.decide(suggestion, "reject").status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("kind", ["insertion", "replacement holding its quote"])
async def test_reject_then_reopen_does_not_forget_that_the_text_is_in(page, kind, batch):
    replacement, insert_after, after = KINDS[kind]
    suggestion = await page.suggest(replacement, insert_after)
    with refusing("decision"):
        page.accept(suggestion)
    assert page.decide(suggestion, "reject").status_code == 200
    assert page.text == after
    assert page.reopen(suggestion).status_code == 200
    assert page.accept(suggestion, batch).status_code == 200
    assert page.text == after


@pytest.mark.asyncio
async def test_an_ordinary_reject_and_reopen_still_accepts(page):
    suggestion = await page.suggest(" one", True)
    assert page.decide(suggestion, "reject").status_code == 200
    assert page.reopen(suggestion).status_code == 200
    assert page.accept(suggestion).status_code == 200
    assert page.text == KINDS["insertion"][2]


@pytest.mark.asyncio
async def test_a_new_insertion_after_the_same_words_follows_the_one_that_stopped(page):
    first = await page.suggest(" one", True)
    with refusing("decision"):
        page.accept(first)
    second = await page.suggest(" two", True)
    both = BEFORE.replace("Heading", "Heading one two")
    assert page.accept(second).status_code == 200
    assert page.text == both
    assert page.accept(first).status_code == 200
    assert page.text == both


@pytest.mark.asyncio
async def test_accept_all_finishes_the_stopped_one_and_puts_the_other_in(page):
    first = await page.suggest(" one", True)
    with refusing("decision"):
        page.accept(first)
    second = await page.suggest("Final line.", False, quote="Last line.")
    answer = page.accept(first, batch=True)
    assert sorted(answer.json()["accepted"]) == sorted([first, second])
    assert "decision_event_id" not in answer.json()  # no receipt holds the text before both
    assert page.text == KINDS["insertion"][2].replace("Last line.", "Final line.")


@pytest.mark.asyncio
async def test_undoing_a_finished_accept_lets_it_be_accepted_again(page):
    suggestion = await page.suggest(" one", True)
    event = page.accept(suggestion).json()["comment"]["decision_event_id"]
    undone = page.client.post(f"/api/artifacts/{page.artifact}/suggestions/history?token={_OWNER}", json={
        "event_id": event, "ids": [suggestion], "direction": "undo", "text": BEFORE,
        "expected_sha256": comment_actions.accept_writes.text_hash(page.text)})
    assert undone.status_code == 200, undone.text
    assert page.text == BEFORE
    assert page.accept(suggestion).status_code == 200
    assert page.text == KINDS["insertion"][2]


@pytest.mark.asyncio
async def test_windows_line_endings_are_judged_as_saved(page):
    page.path.write_bytes(BEFORE.replace("\n", "\r\n").encode())
    suggestion = await page.suggest(" one", True)
    with refusing("decision"):
        page.accept(suggestion)
    saved = page.path.read_bytes()
    assert saved == KINDS["insertion"][2].replace("\n", "\r\n").encode()
    assert page.accept(suggestion).status_code == 200
    assert page.path.read_bytes() == saved


# --- A document open in the live editor. ---

LIVE_KINDS = {
    "insertion": (" one", True, "a b one\nsecond\n"),
    "replacement": ("B", False, "a B\nsecond\n"),
    "deletion": ("", False, "a \nsecond\n"),
}


@pytest.fixture
async def live(ownership_scope, tmp_path, monkeypatch):
    from doceditor import live_runtime
    from doceditor.live_runtime import LiveDocuments
    from tests.test_document_live_file_tools import opened

    manager, entry, _ = await opened(ownership_scope, tmp_path, monkeypatch)
    scope = ownership_scope
    artifact = scope["db"].execute(
        "SELECT id FROM artifact_identities WHERE path=?", (str(entry.live.path),)).fetchone()[0]

    class Live:
        def __init__(self):
            self.entry, self.artifact = entry, artifact
            self.database = scope["db"].execute("PRAGMA database_list").fetchone()[2]

        def suggest(self, replacement, insert_after) -> str:
            row, _ = store.create_with_status(
                artifact, body="", author="author", author_kind="agent", author_thread_id=scope["owner"],
                anchor_text="b", from_off=2, to_off=3, replacement=replacement, insert_after=insert_after,
                db=scope["db"])
            entry.live.track_range(row["id"], 2, 3)
            return row["id"]

        async def accept(self, comment_id, batch=False):
            from tests.test_document_live_suggestions import legacy_writer, user_id

            common = {"user_id": user_id(scope), "decided_by": "user", "actor_thread_id": None, "write": legacy_writer}
            if batch:
                return await comment_batch_actions.accept_all_open(artifact, **common)
            return await comment_actions.decide_suggestion(comment_id, "accept", **common)

        def decision(self, comment_id):
            return store.get_comment(comment_id, db=scope["db"])["decision"]

        async def restart(self):
            """Open the document in a new manager, from a copy of what the stopped one had on disk."""
            shutil.copytree(tmp_path / "live", tmp_path / "restarted")
            managers.append(LiveDocuments(
                tmp_path / "restarted", workspace=scope["workspace"], db_path=Path(self.database)))
            monkeypatch.setattr(live_runtime, "_manager", managers[-1])
            self.entry = await managers[-1].open(artifact, entry.live.path)

    managers = [manager]
    yield Live()
    await managers.pop().close()
    for stopped in managers:
        with suppress(asyncio.CancelledError):  # Its lane was cut off mid-write.
            await stopped.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("batches", [(False, False), (False, True), (True, False), (True, True)])
@pytest.mark.parametrize("kind", LIVE_KINDS)
async def test_a_live_accept_whose_decision_was_not_saved_is_finished_by_the_next(live, kind, batches):
    from doceditor import live_comments

    replacement, insert_after, after = LIVE_KINDS[kind]
    suggestion = live.suggest(replacement, insert_after)
    with refusing("decision", live.database):
        with pytest.raises(comment_actions.CommentActionError) as refused:
            await live.accept(suggestion, batches[0])
    assert refused.value.kind == "unrecorded"
    assert live.entry.live.text == live.entry.live.path.read_text() == after

    for reload in (False, True):
        frame = await live_comments.positions(live.entry, live.artifact, reload=reload)
        assert frame["states"] == [{"id": suggestion, "orphaned": False, "text_changed": False}], reload
        assert [row["id"] for row in frame["ranges"]] == [suggestion], reload

    await live.accept(suggestion, batches[1])
    assert live.entry.live.text == live.entry.live.path.read_text() == after
    assert live.decision(suggestion) == "accepted"


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
async def test_a_live_accept_whose_receipt_is_refused_leaves_the_document_alone(live, batch):
    suggestion = live.suggest(" one", True)
    with refusing("receipt", live.database):
        with pytest.raises(comment_actions.CommentActionError) as refused:
            await live.accept(suggestion, batch)
    assert refused.value.kind == "unavailable"
    assert live.entry.live.text == live.entry.live.path.read_text() == "a b\nsecond\n"
    await live.accept(suggestion, batch)
    assert live.entry.live.text == live.entry.live.path.read_text() == "a b one\nsecond\n"


@pytest.mark.asyncio
async def test_a_live_accept_is_finished_after_the_person_typed_elsewhere(live):
    from tests.test_document_live_suggestions import typing

    suggestion = live.suggest(" one", True)
    with refusing("decision", live.database):
        with pytest.raises(comment_actions.CommentActionError):
            await live.accept(suggestion)
    typing(live.entry, 0)
    await live.accept(suggestion)
    assert live.entry.live.text == "USER a b one\nsecond\n"
    assert live.decision(suggestion) == "accepted"


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("held", ["_save_pending_typing", "write"])
async def test_a_live_accept_waiting_behind_a_cancelled_one_does_not_insert_again(live, monkeypatch, held, batch):
    """The cancelled one's write goes on. It is held before its receipt is stored, then after."""
    lane, reached, let_go = live.entry.lane, asyncio.Event(), asyncio.Event()
    step = getattr(lane, held)

    async def slow(*args):
        reached.set()
        await let_go.wait()
        return await step(*args)

    suggestion = live.suggest(" one", True)
    monkeypatch.setattr(lane, held, slow)
    try:
        first = asyncio.create_task(live.accept(suggestion, batch))
        await asyncio.wait_for(reached.wait(), 10)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.create_task(live.accept(suggestion, batch))
        while not lane._queue:
            assert not second.done()
            await asyncio.sleep(0.01)
    finally:
        let_go.set()
    if held == "write":
        await second
    else:
        with pytest.raises(comment_actions.CommentActionError, match="Try again"):
            await second
        assert live.entry.live.text == "a b one\nsecond\n"
        await live.accept(suggestion, batch)
    assert live.entry.live.text == live.entry.live.path.read_text() == "a b one\nsecond\n"
    assert live.decision(suggestion) == "accepted"


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("landed", [False, True])
async def test_a_live_document_reopened_after_the_server_stopped_is_finished(live, monkeypatch, landed, batch):
    write, stopped = live.entry.lane.write, asyncio.Event()

    async def stop(*args):
        if landed:
            await write(*args)
        stopped.set()
        await asyncio.Event().wait()

    suggestion = live.suggest(" one", True)
    monkeypatch.setattr(live.entry.lane, "write", stop)
    accepting = asyncio.create_task(live.accept(suggestion, batch))
    await asyncio.wait_for(stopped.wait(), 10)
    for task in (live.entry.lane._worker, accepting):  # Nothing after this point runs, as when the process ends.
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    await live.restart()
    await live.accept(suggestion, batch)
    assert live.entry.live.text == live.entry.live.path.read_text() == "a b one\nsecond\n"
    assert live.decision(suggestion) == "accepted"
