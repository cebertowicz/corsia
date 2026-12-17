"""A file named in words the person is shown is kept.

Each case writes a real message naming real files, so what is under test is what
the write path leaves in ``file_keeps``: the mark, its source, and no mark where
the design puts none.
"""

from __future__ import annotations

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


def _keeps(db) -> list[tuple[str, str, str]]:
    return [tuple(row) for row in db.execute(
        "SELECT path, kept_by_kind, source FROM file_keeps ORDER BY path"
    )]


def test_a_step_focus_holds_back_keeps_nothing(db, workspace):
    """Focus on and not sent for the person: the words are held back, so nothing is kept."""
    (workspace / "plan.md").write_text("The plan.", encoding="utf-8")

    _post(db, "The plan is in plan.md.")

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
    monkeypatch.setattr(
        "core.attention_notice._linked_documents", lambda *args, **kwargs: looked.append(args)
    )

    _post(db, "All set. Nothing to hand over here.", for_user=True)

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

    _post(db, f"Read plan.md, and /Volumes/archive/deep/plan.md too.", for_user=True)

    assert looked == [str(plan.resolve())]
    assert _keeps(db) == [(str(plan.resolve()), "shown", "message")]


def test_twenty_linked_files_hold_the_write_well_under_the_slow_bound(db, workspace, caplog):
    """What the hook costs inside the write lock at the bound the owner named."""
    for index in range(20):
        (workspace / f"doc-{index:02d}.md").write_text(f"Document {index}.", encoding="utf-8")
    text = "Read " + ", ".join(str(workspace / f"doc-{index:02d}.md") for index in range(20)) + "."

    with caplog.at_level(logging.INFO, logger="infra.message_link_keep"):
        started = time.perf_counter()
        _post(db, text, for_user=True)
        held = time.perf_counter() - started

    log.info("message-link keep: 20 linked files held the write %.4fs", held)
    assert held < SLOW_HOLD_STOP_SECONDS
    assert len(_keeps(db)) == 20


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
    assert shown  # the row the flip turned into the reply


def _say_hidden(db, text: str, turn: str = "t1") -> str:
    """One assistant row of a Turn's own words, hidden while Focus is on."""
    from tests.test_reply_not_visible_wake import _say

    return _say(db, text, turn=turn)


def _refuse(plan: Path):
    """A resolve that meets a refused stat, the way an unreadable directory does."""

    def refuse(*args, **kwargs):
        raise PermissionError(13, "Permission denied", str(plan))

    return refuse


def test_a_resolve_that_refuses_still_lets_the_message_through(db, workspace, monkeypatch, caplog):
    """A refused stat costs the keep, never the message that named the file."""
    plan = workspace / "plan.md"
    plan.write_text("The plan.", encoding="utf-8")
    monkeypatch.setattr(path_cards, "lookup_file", _refuse(plan))

    with caplog.at_level(logging.ERROR, logger="infra.message_link_keep"):
        message_id = _post(db, "The plan is in plan.md.", for_user=True)

    row = db.execute("SELECT role FROM messages WHERE id=?", (message_id,)).fetchone()
    assert row is not None and row["role"] == "assistant"
    assert _keeps(db) == []
    assert "are not kept" in caplog.text


@pytest.mark.focus_nudge
@pytest.mark.asyncio
async def test_a_resolve_that_refuses_still_shows_the_flipped_reply(
    db, workspace, monkeypatch, caplog
):
    """The same refusal on the Focus fallback: the reply still shows, the keep is lost."""
    plan = workspace / "plan.md"
    plan.write_text("The plan.", encoding="utf-8")
    _take_in(db)
    _say_hidden(db, "Thinking about plan.md")
    await _end(db)
    _take_nudge(db, "t2")
    shown = _say_hidden(db, "The plan is in plan.md.", turn="t2")

    monkeypatch.setattr(path_cards, "lookup_file", _refuse(plan))
    with caplog.at_level(logging.ERROR, logger="infra.message_link_keep"):
        await _end(db, turn="t2")

    row = db.execute("SELECT role,metadata FROM messages WHERE id=?", (shown,)).fetchone()
    assert row is not None and row["role"] == "assistant"
    assert json.loads(row["metadata"] or "{}").get("for_user")
    assert _keeps(db) == []
    assert "are not kept" in caplog.text