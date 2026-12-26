"""A file named in words the person is shown is kept.

Each case writes a real message naming real files, so what is under test is what
the write path leaves in ``file_keeps``: the mark, its source, and no mark where
the design puts none.
"""

from __future__ import annotations

import builtins
import json
import logging
import time
from pathlib import Path

import pytest

import registry.path_cards as path_cards
from infra.queries import insert_message
from tests.project_ref_helpers import select_workspace
from tests.test_reply_not_visible_wake import _end, _take_in, _take_nudge, _THREAD  # noqa: F401

# The Focus fallback's own drivers write to this thread, so the cases that drive a
# real flip share it with ``tests/test_reply_not_visible_wake.py``.
THREAD = _THREAD

# The bound the project owner set for the hook's cost inside the write lock: a
# message naming 20 files must stay this far under ``WRITE_TRANSACTION_SLOW_SECONDS``.
SLOW_HOLD_STOP_SECONDS = 0.2

# A busy machine can stretch any one reading, so the bound is held against the best of a
# few saves: a slower save is slow in all of them.
HOLD_SAMPLES = 3

log = logging.getLogger("infra.message_link_keep")


@pytest.fixture
def workspace(tmp_path, monkeypatch) -> Path:
    """The install's workspace root, which is what a message outside a project names."""
    root = (tmp_path / "workspace").resolve()
    root.mkdir()
    select_workspace(monkeypatch, root)
    return root


@pytest.fixture
def db(isolated_db, monkeypatch):
    from infra.database import get_db

    connection = get_db()
    connection.execute(
        "INSERT INTO threads (id,user_id,model,created_at,updated_at) VALUES (?,?,?,?,?)",
        (THREAD, "user-1", "oMLX/qwen", "t0", "t0"),
    )
    connection.commit()
    try:
        yield connection
    finally:
        connection.close()


def _post(db, text: str, **metadata) -> str:
    """Save ``text`` as an assistant row; ``for_user`` is what the person is shown."""
    return insert_message(THREAD, "assistant", text, {"turn_id": "turn-1", **metadata}, db=db)


def _best_hold(db, texts: list[str]) -> float:
    """Save each text as its own message; the shortest save, in seconds."""
    held = []
    for text in texts:
        started = time.perf_counter()
        _post(db, text, for_user=True)
        held.append(time.perf_counter() - started)
    return min(held)


def _keeps(db) -> list[tuple[str, str, str]]:
    return [tuple(row) for row in db.execute(
        "SELECT path, kept_by_kind, source FROM file_keeps ORDER BY path"
    )]


def test_a_step_focus_holds_back_keeps_nothing(db, workspace):
    """Focus on and not sent for the person: the words are held back, so nothing is kept."""
    (workspace / "plan.md").write_text("The plan.", encoding="utf-8")

    message_id = _post(db, "The plan is in plan.md.")

    assert _visibility(db, message_id) is False
    assert _keeps(db) == []


def test_an_update_the_person_is_shown_keeps_what_it_links(db, workspace):
    plan = workspace / "plan.md"
    plan.write_text("The plan.", encoding="utf-8")

    _post(db, "The plan is in plan.md.", for_user=True)

    assert _keeps(db) == [(str(plan.resolve()), "shown", "message")]


def test_a_page_read_neither_writes_nor_renews_a_keep(db, workspace):
    """Cards are attached on the read; the mark belongs to the write, not to the read."""
    from api import thread_cards

    plan = workspace / "plan.md"
    plan.write_text("The plan.", encoding="utf-8")
    message_id = _post(db, "The plan is in plan.md.", for_user=True)
    before = _keeps(db)

    row = dict(db.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone())
    thread_cards.attach_cards(db, THREAD, "user-1", {"project_id": None}, [row])

    assert [card["name"] for card in row.get("cards", [])] == ["plan.md"]
    assert _keeps(db) == before


def test_text_naming_no_file_never_reaches_the_filesystem(db, workspace, monkeypatch):
    """The fast skip: no target in the text means no resolve and no stat at all."""
    looked: list[object] = []
    monkeypatch.setattr(path_cards, "lookup_file", lambda *args, **kwargs: looked.append(args))
    monkeypatch.setattr(path_cards, "reference_cards", lambda *args, **kwargs: looked.append(args))

    message_id = _post(db, "All set. Nothing to hand over here.", for_user=True)

    assert _visibility(db, message_id) is None
    assert looked == []
    assert _keeps(db) == []


def test_a_named_path_outside_the_roots_is_never_statted(db, workspace, monkeypatch):
    """Only a path already known to sit under a root reaches a stat (the owner's bound b)."""
    plan = workspace / "plan.md"
    plan.write_text("The plan.", encoding="utf-8")
    looked: list[str] = []
    real = path_cards.lookup_file

    def record(raw_path, *args, **kwargs):
        looked.append(raw_path)
        return real(raw_path, *args, **kwargs)

    monkeypatch.setattr(path_cards, "lookup_file", record)

    _post(db, "Read plan.md, and /Volumes/archive/deep/plan.md too.", for_user=True)

    assert looked == [str(plan.resolve())]
    assert _keeps(db) == [(str(plan.resolve()), "shown", "message")]


def test_every_file_type_shown_as_a_card_is_kept(db, workspace):
    """Not only text documents: a chart, a table or a page the person is handed is kept too."""
    names = ["chart.png", "report.pdf", "rows.csv", "page.html", "plan.md"]
    for name in names:
        (workspace / name).write_bytes(b"x")

    _post(db, "Here: " + ", ".join(names) + ".", for_user=True)

    assert _keeps(db) == sorted(
        (str((workspace / name).resolve()), "shown", "message") for name in names
    )


def test_no_disk_work_runs_while_the_write_is_open(db, workspace, monkeypatch):
    """The message transaction neither imports the card module nor looks at its files."""
    plan = workspace / "plan.md"
    plan.write_text("The plan.", encoding="utf-8")
    open_during_lookup: list[bool] = []
    card_imports_during_write = []
    real = path_cards.lookup_file
    import_module = builtins.__import__

    def record_import(name, *args, **kwargs):
        if name == "registry.path_cards" and db.in_transaction:
            card_imports_during_write.append(name)
        return import_module(name, *args, **kwargs)

    def record(raw_path, *args, **kwargs):
        open_during_lookup.append(db.in_transaction)
        return real(raw_path, *args, **kwargs)

    monkeypatch.setattr(path_cards, "lookup_file", record)
    with monkeypatch.context() as patch:
        patch.setattr(builtins, "__import__", record_import)
        _post(db, "The plan is in plan.md.", for_user=True)

    assert card_imports_during_write == []
    assert open_during_lookup == [False]
    assert _keeps(db) == [(str(plan.resolve()), "shown", "message")]


def test_a_message_dense_with_dotted_words_holds_the_write_no_longer(db, workspace, monkeypatch, caplog):
    """Hundreds of '0.013'-like words: the write's hold stays small; the step after it is timed."""
    import infra.message_link_keep as hook

    (workspace / "plan.md").write_text("The plan.", encoding="utf-8")
    words = [f"0.{index:03d}" for index in range(100)]
    words += [f"2.1.{index}" for index in range(100)]
    words += ["e.g."] * 50 + [f"v{index}.x" for index in range(50)]
    text = "Timings " + " ".join(words) + " and plan.md."
    assert len(path_cards.targets(text)) >= 250
    effects: list = []
    monkeypatch.setattr(hook, "after_commit", lambda _db, effect: effects.append(effect))

    with caplog.at_level(logging.INFO, logger="infra.message_link_keep"):
        held = _best_hold(db, [text] * HOLD_SAMPLES)
        assert len(effects) == HOLD_SAMPLES and _keeps(db) == []
        started = time.perf_counter()
        effects[0]()
        after = time.perf_counter() - started

    log.info(
        "message-link keep: %d dotted targets held the write %.4fs; the after-commit step took %.4fs",
        len(path_cards.targets(text)), held, after,
    )
    assert held < SLOW_HOLD_STOP_SECONDS
    assert _keeps(db) == [(str((workspace / "plan.md").resolve()), "shown", "message")]


def test_twenty_linked_files_hold_the_write_well_under_the_slow_bound(db, workspace, caplog):
    """What writing a message naming 20 files costs, the keep step after it included."""
    texts = []
    for sample in range(HOLD_SAMPLES):  # its own files each time, so every save keeps 20 new ones
        docs = [workspace / f"doc-{sample}-{index:02d}.md" for index in range(20)]
        for doc in docs:
            doc.write_text(f"Document {doc.stem}.", encoding="utf-8")
        texts.append("Read " + ", ".join(str(doc) for doc in docs) + ".")

    with caplog.at_level(logging.INFO, logger="infra.message_link_keep"):
        held = _best_hold(db, texts)

    log.info("message-link keep: 20 linked files held the write %.4fs", held)
    assert held < SLOW_HOLD_STOP_SECONDS
    assert len(_keeps(db)) == 20 * HOLD_SAMPLES


@pytest.mark.focus_nudge
@pytest.mark.asyncio
async def test_the_focus_fallback_flip_keeps_what_it_shows(db, workspace):
    """The words a nudged Turn left behind become its reply; the files they name are kept."""
    plan = workspace / "plan.md"
    plan.write_text("The plan.", encoding="utf-8")
    _take_in(db)
    _say_hidden(db, "Thinking about plan.md")
    await _end(db)
    _take_nudge(db, "t2")
    shown = _say_hidden(db, "The plan is in plan.md.", turn="t2")

    await _end(db, turn="t2")

    assert _keeps(db) == [(str(plan.resolve()), "shown", "message")]
    assert _visibility(db, shown) is True


def _visibility(db, message_id):
    from infra.chat_comment_answers import LINK_VISIBILITY

    row = db.execute("SELECT metadata FROM messages WHERE id=?", (message_id,)).fetchone()
    return json.loads(row[0] or "{}").get(LINK_VISIBILITY)


def test_the_visibility_stamp_is_private_on_rest_and_websocket(db, workspace):
    from api.thread_message_rows import public_delivery_message
    from api.thread_paging import _parse_message_metadata
    from infra.message_link_keep import LINK_VISIBILITY_PATH
    from infra.send_broadcast import project_input_message, read_input_broadcast_row

    message_id = _post(db, "Read notes.md", for_user=True)
    assert _visibility(db, message_id) is True

    def payloads():
        row = db.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
        paging = [dict(row)]
        _parse_message_metadata(paging)
        return public_delivery_message(row), paging, project_input_message(read_input_broadcast_row(message_id, db=db))

    stamped = payloads()
    db.execute("UPDATE messages SET metadata=json_remove(metadata, ?) WHERE id=?", (LINK_VISIBILITY_PATH, message_id))
    assert stamped == payloads()


def test_a_refused_stamp_does_not_fail_the_message_or_its_keep(db, workspace, caplog):
    from infra.message_link_keep import LINK_VISIBILITY_PATH

    (workspace / "notes.md").touch()
    db.execute(f"""CREATE TEMP TRIGGER reject_visibility BEFORE UPDATE OF metadata ON messages
               WHEN json_type(NEW.metadata, '{LINK_VISIBILITY_PATH}') IS NOT NULL
               BEGIN SELECT RAISE(ABORT, 'private failure details'); END""")
    message_id = _post(db, "Read notes.md", for_user=True)
    assert _visibility(db, message_id) is None
    assert _keeps(db) == [(str(workspace / "notes.md"), "shown", "message")]
    assert "a database error" in caplog.text
    assert "private failure details" not in caplog.text


def _say_hidden(db, text: str, turn: str = "t1") -> str:
    """One assistant row of a Turn's own words, hidden while Focus is on."""
    from tests.test_reply_not_visible_wake import _say

    return _say(db, text, turn=turn)


def _refuse(plan: Path):
    """A resolve that meets a refused stat, the way an unreadable directory does."""

    def refuse(*args, **kwargs):
        raise PermissionError(13, "Permission denied", str(plan))

    return refuse


def test_a_resolve_that_refuses_still_lets_the_message_through(db, workspace, monkeypatch):
    """A refused stat costs that file's keep, never the message that named the file."""
    plan = workspace / "plan.md"
    plan.write_text("The plan.", encoding="utf-8")
    monkeypatch.setattr(path_cards, "lookup_file", _refuse(plan))

    message_id = _post(db, "The plan is in plan.md.", for_user=True)

    row = db.execute("SELECT role FROM messages WHERE id=?", (message_id,)).fetchone()
    assert row is not None and row["role"] == "assistant"
    assert _keeps(db) == []


def test_one_refused_path_does_not_cost_the_others_their_keep(db, workspace, monkeypatch):
    """An unreadable path named beside a readable one: the readable one is still kept."""
    plan = workspace / "plan.md"
    plan.write_text("The plan.", encoding="utf-8")
    locked = workspace / "locked" / "notes.md"
    real = path_cards.lookup_file

    def lookup(raw_path, *args, **kwargs):
        if raw_path == str(locked):
            raise PermissionError(13, "Permission denied", raw_path)
        return real(raw_path, *args, **kwargs)

    monkeypatch.setattr(path_cards, "lookup_file", lookup)

    _post(db, "See locked/notes.md and plan.md.", for_user=True)

    assert _keeps(db) == [(str(plan.resolve()), "shown", "message")]


def test_a_failed_keep_step_is_logged_with_the_message_id(db, workspace, monkeypatch, caplog):
    """A failure after the commit is never swallowed: it is logged and names the message."""
    (workspace / "plan.md").write_text("The plan.", encoding="utf-8")

    def broken(*args, **kwargs):
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(path_cards, "reference_cards", broken)

    with caplog.at_level(logging.ERROR, logger="infra.message_link_keep"):
        message_id = _post(db, "The plan is in plan.md.", for_user=True)

    assert db.execute("SELECT 1 FROM messages WHERE id=?", (message_id,)).fetchone()
    assert _keeps(db) == []
    assert f"Files linked in message {message_id} are not kept" in caplog.text


@pytest.mark.focus_nudge
@pytest.mark.asyncio
async def test_a_resolve_that_refuses_still_shows_the_flipped_reply(
    db, workspace, monkeypatch, caplog
):
    """A failed keep step on the Focus fallback: the reply still shows, the failure is logged."""
    plan = workspace / "plan.md"
    plan.write_text("The plan.", encoding="utf-8")
    _take_in(db)
    _say_hidden(db, "Thinking about plan.md")
    await _end(db)
    _take_nudge(db, "t2")
    shown = _say_hidden(db, "The plan is in plan.md.", turn="t2")

    def broken(*args, **kwargs):
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(path_cards, "reference_cards", broken)
    with caplog.at_level(logging.ERROR, logger="infra.message_link_keep"):
        await _end(db, turn="t2")

    row = db.execute("SELECT role,metadata FROM messages WHERE id=?", (shown,)).fetchone()
    assert row is not None and row["role"] == "assistant"
    assert json.loads(row["metadata"] or "{}").get("for_user")
    assert _keeps(db) == []
    assert f"Files linked in message {shown} are not kept" in caplog.text