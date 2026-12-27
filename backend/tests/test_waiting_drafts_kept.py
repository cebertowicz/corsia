"""Cleanup leaves a draft that still waits for the person (#4427).

Every draft here is saved by the real ``tools.reviewed_drafts.save_draft`` and settled by
the real ``tools.action_drafts`` transitions, and every removal is the real
``core.thread_lifecycle.run_retention_sweep``. A file's age comes from the sweep's own
``now``, days ahead, because a file made here cannot look older than its creation
(``tests/test_deleters_honor_keep.py`` explains why).
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from core.thread_lifecycle import run_retention_sweep
from tests.test_deleters_honor_keep import _now, _retire_purged_files, _worker
from tests.test_keep_file_tool import _file, _thread, db, workspace  # noqa: F401  (fixtures and helpers)
from tools import action_drafts, reviewed_drafts

KINDS = {"email": "email-drafts", "invite": "calendar-invites", "message": "message-drafts"}


def _sweep(db, workspace, *, days: int = 30):
    db.commit()
    return run_retention_sweep(db, now=_now() + timedelta(days=days), workspace=workspace)


async def _save(workspace: Path, thread_id: str, kind: str = "email", target: dict | None = None) -> tuple[str, Path]:
    """One draft saved the way its tool saves it: its id and its file."""
    saved = await reviewed_drafts.save_draft(
        thread_id=thread_id, kind=kind, extension=".md", prefix=KINDS[kind], account_id="account",
        target=target or {}, text="---\nto: sam@example.com\nsubject: Friday\n---\nSee you then.\n",
        draft_id=None, context={"_thread_id": thread_id}, description="A draft",
    )
    [path] = (workspace / ".threads" / thread_id / "working" / KINDS[kind]).iterdir()
    return saved["draft_id"], path


def _unconfirmed(db, draft_id: str) -> None:
    row = db.execute(
        "SELECT id, recorded_revision, target_json FROM action_drafts WHERE id=?", (draft_id,),
    ).fetchone()
    checked = {"id": row[0], "recorded_revision": row[1], "target_json": row[2]}
    action_drafts.claim_for_send(checked, b"the bytes a send would go out with", db=db)


def _done(db, draft_id: str) -> None:
    """The person's Done on an unconfirmed send, through the route's own function."""
    from api.attention_draft_ack import _acknowledge_draft

    user = db.execute(
        "SELECT t.user_id FROM action_drafts d JOIN threads t ON t.id=d.thread_id WHERE d.id=?", (draft_id,),
    ).fetchone()[0]
    db.commit()
    assert _acknowledge_draft(draft_id, user) == 204


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("days", [8, 30, 120])
async def test_an_open_draft_stays_however_long_it_waits(db, workspace, kind, days):
    owner = _thread(db, "owner")
    control = _file(workspace, owner, "working/control/notes.md")
    _draft, path = await _save(workspace, owner, kind)

    report = _sweep(db, workspace, days=days)

    assert path.read_text().endswith("See you then.\n")
    assert not control.exists(), "the sweep did run, and still takes ordinary files"
    assert report.working_trim_errors == 0


async def test_the_activity_row_still_opens_the_draft(db, workspace):
    from infra.activity_draft_rows import draft_rows

    owner = _thread(db, "owner")
    draft, _path = await _save(workspace, owner)
    user = db.execute("SELECT user_id FROM threads WHERE id=?", (owner,)).fetchone()[0]

    _sweep(db, workspace)

    [row] = [row for row in draft_rows(db, user) if row["external_id"] == draft]
    assert row["detail"]["missing"] is False
    assert row["open"] is not None


@pytest.mark.parametrize("kind", KINDS)
async def test_an_unconfirmed_send_stays(db, workspace, kind):
    owner = _thread(db, "owner")
    draft, path = await _save(workspace, owner, kind)
    _unconfirmed(db, draft)

    _sweep(db, workspace)

    assert path.exists()


async def test_done_on_an_unconfirmed_email_ends_the_hold(db, workspace):
    owner = _thread(db, "owner")
    draft, path = await _save(workspace, owner)
    _unconfirmed(db, draft)
    _done(db, draft)

    _sweep(db, workspace)

    assert not path.exists()


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("ending", ["sent", "declined", "withdrawn"])
async def test_a_settled_draft_goes_on_the_usual_schedule(db, workspace, kind, ending):
    owner = _thread(db, "owner")
    draft, path = await _save(workspace, owner, kind)
    if ending == "sent":
        _unconfirmed(db, draft)
        action_drafts.mark_sent(draft, "provider-id", db=db)
    elif ending == "declined":
        action_drafts.discard_draft(draft, db=db)
    else:
        action_drafts.withdraw_draft(draft, owner, db=db)

    _sweep(db, workspace, days=6)
    assert path.exists(), "settling does not shorten the usual 7 days"
    _sweep(db, workspace, days=8)
    assert not path.exists()


async def test_a_waiting_emails_attachment_stays_until_it_is_settled(db, workspace):
    from connections.mail import attachments

    owner = _thread(db, "owner")
    quote = _file(workspace, owner, "working/quotes/roof.pdf")
    pinned = attachments.inspect(owner, [str(quote)], None)
    draft, _path = await _save(workspace, owner, target={"attachments": pinned})

    _sweep(db, workspace)
    assert quote.exists(), "Send refuses a draft whose attachment is gone"

    action_drafts.discard_draft(draft, db=db)
    _sweep(db, workspace)
    assert not quote.exists()


@pytest.mark.parametrize("target", [{"attachments": "roof.pdf"}, {"attachments": [None, {"path": 3}, {}]}])
async def test_an_unreadable_attachment_list_still_holds_the_draft(db, workspace, target):
    owner = _thread(db, "owner")
    _draft, path = await _save(workspace, owner, target=target)

    report = _sweep(db, workspace)

    assert path.exists()
    assert report.working_trim_errors == 0


async def test_a_purged_folders_cleanup_leaves_a_waiting_draft(db, workspace):
    now = _now() + timedelta(days=30)
    worker = _worker(db, _thread(db, "owner"), now)
    loose = _file(workspace, worker, "loose.md")
    draft, path = await _save(workspace, worker)
    db.commit()
    _retire_purged_files(db)

    run_retention_sweep(db, now=now, workspace=workspace)
    assert not loose.exists(), "the cleanup did run"
    assert path.exists()

    action_drafts.withdraw_draft(draft, worker, db=db)
    _sweep(db, workspace, days=31)
    assert not path.exists()


async def test_the_files_list_shows_no_leave_date_while_the_draft_waits(db, workspace):
    from registry.keep_pane import pane_keep_fields

    owner = _thread(db, "owner")
    draft, path = await _save(workspace, owner)
    db.commit()

    def fields():
        return pane_keep_fields(db, {str(path): path.resolve()}, _now() + timedelta(days=5))[str(path)]

    kept, leaves = fields()
    assert (kept, leaves) == (True, None)
    action_drafts.discard_draft(draft, db=db)
    kept, leaves = fields()
    assert kept is not True


async def test_a_waiting_draft_whose_file_is_gone_is_recorded_once(db, workspace):
    """The health signal: a draft someone is waiting to act on lost its file, however it went."""
    owner = _thread(db, "owner")
    draft, path = await _save(workspace, owner)
    _other, _kept = await _save(workspace, _thread(db, "other"), "message")
    path.unlink()

    _sweep(db, workspace)
    _sweep(db, workspace, days=31)

    rows = db.execute(
        "SELECT attributes FROM outcome_events WHERE event_name='document.waiting_draft.file_missing'").fetchall()
    assert [json.loads(row[0]) for row in rows] == [{"draft_id": draft, "kind": "email"}]


async def test_a_lost_attachment_is_recorded_and_a_settled_draft_is_not(db, workspace):
    from connections.mail import attachments

    owner = _thread(db, "owner")
    quote = _file(workspace, owner, "working/quotes/roof.pdf")
    pinned = attachments.inspect(owner, [str(quote)], None)
    draft, _path = await _save(workspace, owner, target={"attachments": pinned})
    settled, gone = await _save(workspace, _thread(db, "other"), "message")
    action_drafts.discard_draft(settled, db=db)
    gone.unlink()
    quote.unlink()

    _sweep(db, workspace)

    rows = db.execute(
        "SELECT attributes FROM outcome_events WHERE event_name='document.waiting_draft.file_missing'").fetchall()
    assert [json.loads(row[0])["draft_id"] for row in rows] == [draft]


async def test_a_failed_draft_read_removes_nothing(db, workspace, monkeypatch):
    import sqlite3

    from registry import keep_state

    def unreadable(*_args):
        raise sqlite3.OperationalError("disk I/O error")

    owner = _thread(db, "owner")
    ordinary = _file(workspace, owner, "working/control/notes.md")
    _draft, path = await _save(workspace, owner)
    monkeypatch.setattr(keep_state, "waiting_draft_marks", unreadable)

    _sweep(db, workspace)

    assert path.exists() and ordinary.exists()
