"""Accepting a suggestion again after its first try stopped, case by case."""
import asyncio
import hashlib
import json
import shutil
import sqlite3
from contextlib import contextmanager, nullcontext, suppress
from pathlib import Path

import pytest

from delegation_docs_fixtures import _OWNER, _mk_thread, _registrable_roots, doc  # noqa: F401
from doceditor import comment_actions, comment_batch_actions, comments as store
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


class Stopped(BaseException):
    """Nothing after it runs, as when the process ends."""


def left(*suggestions: str) -> int:
    """How many of these suggestions still have a mark; earlier tests in the same database leave their own."""
    from infra.database import get_db

    db = get_db()
    try:
        return sum(db.execute("SELECT COUNT(*) FROM doc_suggestion_history WHERE event_id=?", (f"started:{suggestion}",)).fetchone()[0]
                   for suggestion in suggestions)
    finally:
        db.close()


def said(call) -> str:
    """What the person is told: 'accepted', or the refusal's sentence."""
    if call.status_code != 200:
        try:
            return f"{call.status_code} {call.json().get('detail')}"
        except ValueError:
            return f"{call.status_code} {call.text[:80]}"
    body = call.json()
    if "accepted" in body:
        return "accepted" if body["accepted"] else "skipped: " + "; ".join(row["reason"] for row in body["skipped"])
    return "accepted"


def lenient(page):
    """The page as a browser sees it: a server error is an answer, not an exception in the test."""
    page.client._transport.raise_server_exceptions = False
    return page


def owner_id(page) -> str:
    from infra.database import get_db

    db = get_db()
    try:
        return db.execute("SELECT user_id FROM threads WHERE id=?", (page.owner,)).fetchone()[0]
    finally:
        db.close()


async def stop(page, suggestion, landed, batch):
    async def write(path, text, *_rest):
        if landed:
            Path(path).write_text(text, encoding="utf-8")
        raise Stopped

    common = {"user_id": owner_id(page), "decided_by": "user", "actor_thread_id": None, "write": write}
    with pytest.raises(Stopped):
        if batch:
            await comment_batch_actions.accept_all_open(page.artifact, **common)
        else:
            await comment_actions.decide_suggestion(suggestion, "accept", **common)


ONE = BEFORE.replace("Heading", "Heading one")
TRY_AGAIN = "500 Something went wrong in CORSIA. Try again."
TWICE = BEFORE.replace("Heading", "Heading one one")
MORE = "\nMore.\n"
# Where the first try stops, what is saved between the tries, and the document after the second.
PLAIN = {
    "before the write, unchanged": ("before", [], ONE),
    "before the write, edited elsewhere": ("before", [BEFORE + MORE], ONE + MORE),
    "before the write, the same words typed": ("before", [ONE], ONE),
    "before the write, the same words typed, then removed": ("before", [ONE, BEFORE], ONE),
    "before the write, the same words typed, another line edited": ("before", [ONE, ONE + MORE], TWICE + MORE),
    "after the write, unchanged": ("after", [], ONE),
    "after the write, edited and put back": ("after", [ONE + MORE, ONE], ONE),
    "after the write, taken out again": ("after", [BEFORE], ONE),
    "after the write, edited elsewhere": ("after", [ONE + MORE], TWICE + MORE),
    "after the write, typed between quote and text": (
        "after", [BEFORE.replace("Heading", "Heading note one")], BEFORE.replace("Heading", "Heading one note one")),
    "decision refused, unchanged": ("decision", [], ONE),
    "decision refused, edited elsewhere": ("decision", [ONE + MORE], TWICE + MORE),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("batches", [(False, False), (False, True), (True, False), (True, True)])
@pytest.mark.parametrize("case", PLAIN)
async def test_plain_insertion(page, case, batches):
    where, saves, after = PLAIN[case]
    suggestion = await page.suggest(" one", True)
    if where == "decision":
        with refusing("decision"):
            assert page.accept(suggestion, batches[0]).status_code == 409
    else:
        await stop(page, suggestion, where == "after", batches[0])
    for text in saves:
        page.path.write_text(text, encoding="utf-8")
    assert said(page.accept(suggestion, batches[1])) == "accepted"
    assert page.text == after
    assert store.get_comment(suggestion)["decision"] == "accepted"
    assert left(suggestion) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("batches", [(False, False), (True, True)])
@pytest.mark.parametrize("edited", [False, True])
@pytest.mark.parametrize("kind", ["replacement", "replacement holding its quote", "deletion"])
async def test_plain_other_kinds(page, kind, edited, batches):
    replacement, insert_after, after = KINDS[kind]
    suggestion = await page.suggest(replacement, insert_after)
    with refusing("decision"):
        assert page.accept(suggestion, batches[0]).status_code == 409
    if edited:
        page.path.write_text(after + MORE, encoding="utf-8")
    page.accept(suggestion, batches[1])
    decision = store.get_comment(suggestion)["decision"]
    if not edited:
        assert (page.text, decision) == (after, "accepted")
    elif "Heading" in after:  # The words it replaces are still there, so it goes in again.
        assert (page.text, decision) == (after.replace("Heading", "Heading one") + MORE, "accepted")
    else:
        assert (page.text, decision) == (after + MORE, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("landed", [False, True])
@pytest.mark.parametrize("what", ["read", "mark"])
async def test_database_fails_at_the_retry(page, monkeypatch, what, landed, batch):
    """The read or the write of the marks fails while the rest of the database works."""
    from doceditor import suggestion_history

    suggestion = await page.suggest(" one", True)
    await stop(page, suggestion, landed, batch)
    before = page.text

    def broken(*_args):
        raise sqlite3.OperationalError("disk I/O error")

    if what == "read":
        with monkeypatch.context() as patch:
            patch.setattr(suggestion_history, "marked_texts", broken)
            again = said(lenient(page).accept(suggestion, batch))
    else:
        with refusing("receipt"):
            again = said(lenient(page).accept(suggestion, batch))
    assert page.text == before
    if what == "mark" and landed:  # Nothing is left to mark.
        assert again == "accepted"
    else:
        assert again == TRY_AGAIN
        assert said(page.accept(suggestion, batch)) == "accepted"
    assert page.text == ONE


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
async def test_first_try_whose_mark_is_refused(page, batch):
    suggestion = await page.suggest(" one", True)
    with refusing("receipt"):
        assert said(lenient(page).accept(suggestion, batch)) == TRY_AGAIN
    assert page.text == BEFORE
    assert said(page.accept(suggestion, batch)) == "accepted"
    assert page.text == ONE


@pytest.mark.asyncio
async def test_a_refused_accept_leaves_redo_working(page):
    suggestion = await page.suggest(" one", True)
    event = page.accept(suggestion).json()["comment"]["decision_event_id"]
    route = f"/api/artifacts/{page.artifact}/suggestions/history?token={_OWNER}"
    move = {"event_id": event, "ids": [suggestion], "direction": "undo", "text": BEFORE,
            "expected_sha256": hashlib.sha256(ONE.encode()).hexdigest()}
    assert page.client.post(route, json=move).status_code == 200
    assert page.text == BEFORE

    async def refused(*_args):
        raise PermissionError("refused")

    with pytest.raises(PermissionError):
        await comment_actions.decide_suggestion(
            suggestion, "accept", user_id=owner_id(page), decided_by="user", actor_thread_id=None, write=refused)
    move.update(direction="redo", text=ONE, expected_sha256=hashlib.sha256(BEFORE.encode()).hexdigest())
    redone = page.client.post(route, json=move)
    assert redone.status_code == 200, redone.text
    assert page.text == ONE and store.get_comment(suggestion)["decision"] == "accepted"


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
async def test_another_suggestion_accepted_between(page, batch):
    """That is an edit like any other: the marked text is gone, so the first suggestion goes in again."""
    first = await page.suggest(" one", True)
    with refusing("decision"):
        page.accept(first)
    second = await page.suggest(" two", True)
    page.accept(second)
    assert page.text == BEFORE.replace("Heading", "Heading two one")
    page.accept(first, batch)
    assert page.text == BEFORE.replace("Heading", "Heading one two one")


@pytest.mark.asyncio
async def test_accept_all_finishes_the_stopped_one_and_puts_the_other_in(page):
    first = await page.suggest(" one", True)
    with refusing("decision"):
        page.accept(first)
    second = await page.suggest("Final line.", False, quote="Last line.")
    answer = page.accept(first, batch=True)
    assert sorted(answer.json()["accepted"]) == sorted([first, second])
    assert page.text == ONE.replace("Last line.", "Final line.")
    assert left(first, second) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
async def test_finishing_an_earlier_accept_is_logged(page, batch):
    from loguru import logger

    suggestion = await page.suggest(" one", True)
    lines = []
    sink = logger.add(lambda line: lines.append(str(line)), level="WARNING", format="{message}")
    try:
        with refusing("decision"):
            page.accept(suggestion, batch)
        assert not [line for line in lines if "Finishing an earlier accept" in line]
        page.accept(suggestion, batch)
    finally:
        logger.remove(sink)
    assert [line.strip() for line in lines if "Finishing an earlier accept" in line] == [
        f"Finishing an earlier accept of {suggestion}: the document already holds it"]


@pytest.mark.asyncio
async def test_windows_line_endings(page):
    page.path.write_bytes(BEFORE.replace("\n", "\r\n").encode())
    suggestion = await page.suggest(" one", True)
    with refusing("decision"):
        page.accept(suggestion)
    saved = page.path.read_bytes()
    assert page.accept(suggestion).status_code == 200
    assert page.path.read_bytes() == saved


@pytest.mark.asyncio
async def test_rejected_and_reopened_between(page):
    suggestion = await page.suggest(" one", True)
    with refusing("decision"):
        page.accept(suggestion)
    assert page.decide(suggestion, "reject").status_code == 200
    assert page.reopen(suggestion).status_code == 200
    assert said(page.accept(suggestion)) == "accepted"
    assert page.text == ONE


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


LIVE = {
    "unchanged": ([], "a b one\nsecond\n"),
    "typed elsewhere, not saved": ([(0, None)], "USER a b one one\nsecond\n"),
    "typed between quote and text": ([(3, " note")], "a b one note one\nsecond\n"),
}


def type_in(entry, at, words=None):
    from tests.test_document_live_suggestions import typing

    typing(entry, at, **({"insert": words} if words else {}))


async def outcome(call) -> str:
    try:
        done = await call
    except comment_actions.CommentActionError as exc:
        return f"{exc.kind}: {exc.message}"
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    return "accepted" if done.get("accepted", True) else f"skipped: {done['skipped']}"


@pytest.mark.asyncio
@pytest.mark.parametrize("batches", [(False, False), (False, True), (True, False), (True, True)])
@pytest.mark.parametrize("case", LIVE)
async def test_live_insertion(live, case, batches):
    typed, after = LIVE[case]
    suggestion = live.suggest(" one", True)
    with refusing("decision", live.database):
        assert (await outcome(live.accept(suggestion, batches[0]))).startswith("unrecorded")
    for at, words in typed:
        type_in(live.entry, at, words)
    assert await outcome(live.accept(suggestion, batches[1])) == "accepted"
    assert live.entry.live.text == live.entry.live.path.read_text() == after
    assert live.decision(suggestion) == "accepted"


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("kind", ["replacement", "deletion"])
async def test_live_other_kinds(live, kind, batch):
    replacement, insert_after, after = LIVE_KINDS[kind]
    suggestion = live.suggest(replacement, insert_after)
    with refusing("decision", live.database):
        assert (await outcome(live.accept(suggestion, batch))).startswith("unrecorded")
    assert await outcome(live.accept(suggestion, batch)) == "accepted"
    assert live.entry.live.text == after and live.decision(suggestion) == "accepted"


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("landed", [False, True])
@pytest.mark.parametrize("wait", ["ahead of both", "before the read", "after the read", "before the mark", "after the mark"])
async def test_live_typed_in_during_the_retry(live, monkeypatch, wait, landed, batch):
    """What the person types while the retry waits is in the document once."""
    from doceditor import live_candidate, live_lane

    suggestion = live.suggest(" one", True)
    if landed:
        with refusing("decision", live.database):
            await outcome(live.accept(suggestion, batch))
    lane, typed = live.entry.lane, []

    def once():
        if not typed:
            typed.append(1)
            type_in(live.entry, 0)

    if wait == "ahead of both":
        barrier, calls = lane._barrier, []

        async def slow_barrier():
            calls.append(1)
            await barrier()
            if len(calls) == 2:  # The first is the save of what was typed before.
                once()

        monkeypatch.setattr(lane, "_barrier", slow_barrier)
    else:
        module = live_candidate if "read" in wait else live_lane
        run = module.run_in_db

        async def slow(*args):
            if wait.startswith("before"):
                once()
            value = await run(*args)
            once()
            return value

        monkeypatch.setattr(module, "run_in_db", slow)
    assert await outcome(live.accept(suggestion, batch)) == "accepted"
    text = live.entry.live.text
    assert typed and text.count("USER ") == 1, text
    # Typing that lands before the retry settles its text is an edit: the marked text is gone, and it goes in again.
    settled = not landed or "the mark" in wait
    assert text == ("USER a b one\nsecond\n" if settled else "USER a b one one\nsecond\n")
    assert live.decision(suggestion) == "accepted"


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
async def test_live_mark_refused(live, batch):
    suggestion = live.suggest(" one", True)
    with refusing("receipt", live.database):
        assert (await outcome(live.accept(suggestion, batch))).startswith("IntegrityError")
    assert live.entry.live.text == "a b\nsecond\n"
    assert await outcome(live.accept(suggestion, batch)) == "accepted"
    assert live.entry.live.text == live.entry.live.path.read_text() == "a b one\nsecond\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("landed", [False, True])
async def test_live_reopened_after_the_server_stopped(live, monkeypatch, landed, batch):
    write, stopped = live.entry.lane.write, asyncio.Event()

    async def halt(*args):
        if landed:
            await write(*args)
        stopped.set()
        await asyncio.Event().wait()

    suggestion = live.suggest(" one", True)
    monkeypatch.setattr(live.entry.lane, "write", halt)
    accepting = asyncio.create_task(live.accept(suggestion, batch))
    await asyncio.wait_for(stopped.wait(), 10)
    for task in (live.entry.lane._worker, accepting):  # Nothing after this point runs, as when the process ends.
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    await live.restart()
    assert await outcome(live.accept(suggestion, batch)) == "accepted"
    assert live.entry.live.text == live.entry.live.path.read_text() == "a b one\nsecond\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("held", ["_save_pending_typing", "write"])
async def test_live_second_waits_behind_a_cancelled_one(live, monkeypatch, held, batch):
    """The cancelled one's write goes on in the lane; the second reads the marks after it."""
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
    assert await outcome(second) == "accepted"
    assert live.entry.live.text == live.entry.live.path.read_text() == "a b one\nsecond\n"
    assert live.decision(suggestion) == "accepted"


@contextmanager
def cannot_save(path: str | None = None):
    """Another process holds the database's write lock: every read works and no write does."""
    from infra.database import get_db

    if path is None:
        db = get_db()
        try:
            path = db.execute("PRAGMA database_list").fetchone()[2]
        finally:
            db.close()
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    try:
        yield
    finally:
        holder.execute("ROLLBACK")
        holder.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
async def test_the_database_cannot_save_at_the_first_try(page, batch):
    suggestion = await page.suggest(" one", True)
    with cannot_save():
        assert said(lenient(page).accept(suggestion, batch)) == TRY_AGAIN
        assert page.text == BEFORE
    assert said(page.accept(suggestion, batch)) == "accepted"
    assert page.text == ONE


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
async def test_live_the_database_cannot_save_at_the_first_try(live, batch):
    suggestion = live.suggest(" one", True)
    with cannot_save(live.database):
        assert (await outcome(live.accept(suggestion, batch))).startswith("OperationalError")
        assert live.entry.live.text == "a b\nsecond\n"
    assert await outcome(live.accept(suggestion, batch)) == "accepted"
    assert live.entry.live.text == "a b one\nsecond\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("landed", [False, True])
async def test_live_marks_read_fails_at_the_retry(live, monkeypatch, landed, batch):
    from doceditor import live_candidate

    suggestion = live.suggest(" one", True)
    if landed:
        with refusing("decision", live.database):
            await outcome(live.accept(suggestion, batch))
    before = live.entry.live.text

    def broken(*_args):
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(live_candidate, "marked_texts", broken)
        assert (await outcome(live.accept(suggestion, batch))).startswith("OperationalError")
    assert live.entry.live.text == before
    assert await outcome(live.accept(suggestion, batch)) == "accepted"
    assert live.entry.live.text == "a b one\nsecond\n"


# --- What the person reads when an accept on a live document is refused, through the browser's own route. ---

async def press_accept(live, suggestion, batch) -> str:
    """Accept or Accept all, asked for as the browser asks."""
    import httpx

    from main import app

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        if batch:
            return said(await client.post(f"/api/artifacts/{live.artifact}/suggestions/accept-all", params={"token": _OWNER}))
        return said(await client.post(
            f"/api/comments/{suggestion}/decision", params={"token": _OWNER}, json={"decision": "accept"}))


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("fault", ["mark not saved", "nothing saved", "marks not read"])
async def test_live_refusal_as_the_person_reads_it(live, monkeypatch, fault, batch):
    from doceditor import live_candidate

    def broken(*_args):
        raise sqlite3.OperationalError("disk I/O error")

    suggestion = live.suggest(" one", True)
    with monkeypatch.context() as patch:
        if fault == "marks not read":
            patch.setattr(live_candidate, "marked_texts", broken)
        held = {"mark not saved": lambda: refusing("receipt", live.database),
                "nothing saved": lambda: cannot_save(live.database), "marks not read": nullcontext}[fault]()
        with held:
            assert await press_accept(live, suggestion, batch) == TRY_AGAIN
            assert live.entry.live.text == "a b\nsecond\n"
    assert await press_accept(live, suggestion, batch) == "accepted"
    assert live.entry.live.text == live.entry.live.path.read_text() == "a b one\nsecond\n"
    assert live.decision(suggestion) == "accepted"
