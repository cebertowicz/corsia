"""The reads that decide whether a live Claude Code process must be replaced.

They run before every Turn's first message, so they run on the database pool. The
handle can change while they do: these tests hold a read open, change the handle the
way an exit or a Stop does, and check the decision is made on what the handle is then.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from connections.account_receipts import capture_receipt
from connections.vendor_accounts import get_account, set_account_state
from core.turn_core import BOOT_EPOCH, TurnIdentity, TurnNotPreadmittedError
from subagents import cc_feed_transition, cc_process_exit, cc_stop
from subagents.cc_runtime_state import _LIVE, _Live
from subagents.live_registry import StaleTransition
from vendor_account_fixtures import signed_in_default

from cc_runtime_fixtures import (  # noqa: F401
    _seed_parent,
    _wait,
    child_db,
    cc_target,
    fake_claude,
    feed_with_persisted_input,
)

_THREAD = "destination"
_HANG_GUARD_S = 30


class _HeldRead:
    """Hold the account read open on its own thread until the test lets it finish."""

    def __init__(self, monkeypatch) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.threads: list[int] = []
        read = cc_feed_transition.receipt_is_current

        def held(receipt, *, db):
            self.threads.append(threading.get_ident())
            self.entered.set()
            assert self.release.wait(_HANG_GUARD_S)
            try:
                return read(receipt, db=db)
            finally:
                self.finished.set()

        monkeypatch.setattr(cc_feed_transition, "receipt_is_current", held)

    async def wait_entered(self) -> None:
        assert await asyncio.to_thread(self.entered.wait, _HANG_GUARD_S)


@pytest.fixture
def signed_in(isolated_db):
    from infra.database import get_db

    db = get_db()
    account = signed_in_default("claude-code", db=db)
    db.commit()
    yield db, account, capture_receipt("claude-code", account_id=account["id"], db=db)
    db.close()


@pytest.fixture
def held_read(monkeypatch):
    read = _HeldRead(monkeypatch)
    yield read
    read.release.set()


@pytest.fixture(autouse=True)
def _registry():
    _LIVE.reset()
    yield
    _LIVE.reset()


def _live(receipt, *, turn: TurnIdentity | None = None, working_dir=None) -> _Live:
    session = SimpleNamespace(
        returncode=None, working_dir=working_dir,
        vendor_account_bound=True, vendor_account_receipt=receipt,
    )
    live = _Live(session=session, parent_thread_id=None, name="cc", model="sonnet")
    live.corsia_turn = turn
    _LIVE.put(_THREAD, live)
    return live


def _transition(db=None):
    return SimpleNamespace(
        thread_id=_THREAD, db=db, refreshed=False, bcast=lambda *_args: None,
        target=SimpleNamespace(transport_model="sonnet", expected_reported_model=None),
        held_lock=_LIVE.lock(_THREAD), resume=AsyncMock(return_value=object()),
        retire_rejected_session=AsyncMock(), refresh_current_context=AsyncMock(),
    )


async def _replace(transition, live):
    """Run the replacement as the feed does: inside its transition lock."""
    async with transition.held_lock:
        return await cc_feed_transition.replace_if_required(transition, live)


def _sign_in_again(db, account) -> None:
    current = get_account(account["id"], db=db)
    set_account_state(current["id"], "signed_in", expected_revision=current["revision"], db=db)
    db.commit()


async def _exit_observed(live, *, code: int = 1) -> bool:
    """The process ends and its real exit observer runs."""
    live.session.returncode = code
    return await cc_process_exit.handle_process_exit(
        _THREAD, live, code, "", lambda *_args: None,
        finalize_callback=cc_feed_transition.finalize,
    )


@pytest.mark.asyncio
async def test_both_reads_run_off_the_event_loop_thread(signed_in, monkeypatch):
    _db, _account, receipt = signed_in
    threads: dict[str, int] = {}
    current, default = cc_feed_transition.receipt_is_current, cc_feed_transition._main_working_dir

    def account_read(value, *, db):
        threads["account"] = threading.get_ident()
        return current(value, db=db)

    def directory_read(project_id, db):
        threads["directory"] = threading.get_ident()
        return default(project_id, db)

    monkeypatch.setattr(cc_feed_transition, "receipt_is_current", account_read)
    monkeypatch.setattr(cc_feed_transition, "_main_working_dir", directory_read)
    live, transition = _live(receipt, working_dir=default(None, None)), _transition()

    assert await _replace(transition, live) is live
    assert set(threads) == {"account", "directory"}
    assert threading.get_ident() not in threads.values()
    transition.resume.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_stale_login_reads_no_working_directory(signed_in, monkeypatch, tmp_path):
    db, account, receipt = signed_in
    _sign_in_again(db, account)
    monkeypatch.setattr(
        cc_feed_transition, "_main_working_dir",
        lambda *_args: pytest.fail("the login already decided"),
    )
    live, transition = _live(receipt, working_dir=str(tmp_path)), _transition()

    async with transition.held_lock:
        reason, _wd = await cc_feed_transition._replacement_reason(transition, live)
    assert reason == "stale_login"


def _reject(live):
    live.resume_rejected = True


def _switch(live):
    live.model = "opus"


def _distrust(live):
    live.provider_context_untrusted = True


def _exit(live):
    live.session.returncode = 1


_CHANGES = [
    (_reject, "rejected"), (_switch, "switching"), (_distrust, "untrusted"), (_exit, "dead"),
]


@pytest.mark.parametrize(("change", "expected"), _CHANGES)
@pytest.mark.asyncio
async def test_a_reason_the_handle_already_shows_makes_no_read(
    signed_in, monkeypatch, change, expected,
):
    _db, _account, receipt = signed_in
    monkeypatch.setattr(
        cc_feed_transition, "_read_stale_reason",
        lambda *_args: pytest.fail("no read is needed"),
    )
    live, transition = _live(receipt), _transition()
    change(live)

    async with transition.held_lock:
        reason, _wd = await cc_feed_transition._replacement_reason(transition, live)
    assert reason == expected


@pytest.mark.parametrize(("change", "expected"), _CHANGES)
@pytest.mark.asyncio
async def test_a_change_during_the_read_decides_as_it_would_on_entry(
    signed_in, held_read, change, expected,
):
    """Even over a login the read finds stale, in the order the entry check uses."""
    db, account, receipt = signed_in
    _sign_in_again(db, account)
    live, transition = _live(receipt), _transition()

    async with transition.held_lock:
        deciding = asyncio.create_task(cc_feed_transition._replacement_reason(transition, live))
        await held_read.wait_entered()
        change(live)
        held_read.release.set()
        reason, _wd = await deciding
    assert reason == expected


@pytest.mark.asyncio
async def test_a_process_that_exits_during_the_read_is_replaced_as_dead(
    signed_in, held_read, monkeypatch, caplog,
):
    _db, _account, receipt = signed_in
    monkeypatch.setattr(
        cc_feed_transition, "close_and_finalize",
        AsyncMock(side_effect=AssertionError("a dead process is finalized, not closed")),
    )
    live, transition = _live(receipt), _transition()

    with caplog.at_level(logging.ERROR, logger="subagents.cc_runtime"):
        replacing = asyncio.create_task(_replace(transition, live))
        await held_read.wait_entered()
        live.session.returncode = 1
        held_read.release.set()
        assert await replacing is transition.resume.return_value

    assert [record.getMessage() for record in caplog.records] == [
        f"cc_runtime: {_THREAD} dead-in-_LIVE (returncode=1); respawning via --resume",
    ]
    assert _LIVE.get(_THREAD) is None
    transition.resume.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_a_handle_its_exit_retired_during_the_read_is_started_again(
    signed_in, held_read, caplog,
):
    """With no Turn bound, the exit observer retires the handle without waiting for the lock."""
    _db, _account, receipt = signed_in
    live, transition = _live(receipt), _transition()

    with caplog.at_level(logging.ERROR, logger="subagents.cc_runtime"):
        replacing = asyncio.create_task(_replace(transition, live))
        await held_read.wait_entered()
        assert await _exit_observed(live) is True
        assert _LIVE.get(_THREAD) is None
        held_read.release.set()
        assert await replacing is transition.resume.return_value

    assert "refused" not in caplog.text
    transition.resume.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_an_exit_that_defers_to_this_transition_is_replaced_by_it(signed_in, held_read):
    """With an earlier Turn bound, the exit observer leaves the handle to the lock's holder."""
    _db, _account, receipt = signed_in
    live, transition = _live(receipt, turn=TurnIdentity("earlier", 1)), _transition()
    live.session.close = AsyncMock()

    replacing = asyncio.create_task(_replace(transition, live))
    await held_read.wait_entered()
    assert await _exit_observed(live) is False
    assert _LIVE.get(_THREAD) is live
    held_read.release.set()

    assert await replacing is transition.resume.return_value
    assert _LIVE.get(_THREAD) is None


@pytest.mark.asyncio
async def test_stop_over_no_bound_turn_waits_for_the_transition_then_looks_again(
    signed_in, held_read,
):
    _db, _account, receipt = signed_in
    live, transition = _live(receipt), _transition()

    replacing = asyncio.create_task(_replace(transition, live))
    await held_read.wait_entered()
    stopping = asyncio.create_task(cc_stop.stop(_THREAD, expected_turn_id="starting"))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not stopping.done()
    held_read.release.set()

    assert await replacing is live
    assert await stopping is False
    assert _LIVE.get(_THREAD) is live


@pytest.mark.asyncio
async def test_a_transition_stop_abandoned_during_the_read_touches_nothing(
    signed_in, held_read, monkeypatch,
):
    """A successor may already use this handle: the abandoned holder must not close it."""
    db, account, receipt = signed_in
    _sign_in_again(db, account)
    for name in ("close_and_finalize", "finalize"):
        monkeypatch.setattr(
            cc_feed_transition, name,
            lambda *_args, **_kwargs: pytest.fail("the abandoned holder closed a handle"),
        )
    live, transition = _live(receipt, turn=TurnIdentity("earlier", 1)), _transition()

    replacing = asyncio.create_task(_replace(transition, live))
    await held_read.wait_entered()
    assert cc_stop.abandon_stalled_stop(_THREAD, "starting") is None
    async with _LIVE.lock(_THREAD):  # the successor's own transition
        held_read.release.set()
        with pytest.raises(StaleTransition):
            await replacing
        assert _LIVE.get(_THREAD) is live
    transition.resume.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_owned_connection_is_read_on_its_own_thread(signed_in, monkeypatch):
    db, _account, receipt = signed_in
    reads = []
    current = cc_feed_transition.receipt_is_current

    def account_read(value, *, db):
        reads.append((threading.get_ident(), db))
        return current(value, db=db)

    monkeypatch.setattr(cc_feed_transition, "receipt_is_current", account_read)
    live, transition = _live(receipt), _transition(db)

    assert await _replace(transition, live) is live
    assert reads == [(threading.get_ident(), db)]
    assert db.execute("SELECT 1").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_cancellation_waits_for_the_read_and_changes_nothing(signed_in, held_read):
    db, account, receipt = signed_in
    _sign_in_again(db, account)
    live, transition = _live(receipt), _transition()

    replacing = asyncio.create_task(_replace(transition, live))
    await held_read.wait_entered()
    replacing.cancel()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not replacing.done() and transition.held_lock.locked()
    held_read.release.set()
    with pytest.raises(asyncio.CancelledError):
        await replacing

    assert held_read.finished.is_set()
    assert not transition.held_lock.locked()
    assert _LIVE.get(_THREAD) is live
    transition.resume.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_turn_stopped_during_the_read_never_reaches_the_process(
    child_db, fake_claude, monkeypatch, tmp_path,  # noqa: F811
):
    """Stop ends the Turn durably while the read runs; the feed then refuses to write it."""
    import connections.models as cm
    import subagents.cc_runtime as rt
    from infra.thread_driver import admit_input, finish_turn

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude"))
    monkeypatch.setattr(cm, "get_connection", lambda provider, db=None: {"config": {"binary": fake_claude}})
    _seed_parent(child_db)
    child_db.execute("UPDATE threads SET model='claude-code/sonnet' WHERE id='parent'")
    child_db.commit()
    assert admit_input(
        "parent", role="user", content="spawn a child", intent="apply_now",
        message_id="parent:active-input", turn_id="parent:active-turn",
        boot_epoch=BOOT_EPOCH, admitted_at="t", db=child_db,
    ).batch is not None
    child_id = await rt.spawn(
        "parent", "do it", binary=fake_claude, target=cc_target("sonnet"),
        broadcast=lambda _sid, _message: None,
    )
    assert await _wait(lambda: child_db.execute(
        "SELECT status FROM active_turns WHERE thread_id=? ORDER BY turn_order DESC LIMIT 1",
        (child_id,),
    ).fetchone()["status"] == "completed")
    assert await _wait(lambda: not _LIVE.get(child_id).turn_active)
    live = _LIVE.get(child_id)
    writes = []
    write = live.session.feed

    async def recorded(*args, **kwargs):
        writes.append(args)
        return await write(*args, **kwargs)

    monkeypatch.setattr(live.session, "feed", recorded)
    held = _HeldRead(monkeypatch)
    turn_id = "33333333-4444-4555-8666-777777777777"
    try:
        feeding = asyncio.create_task(feed_with_persisted_input(
            child_id, "again", target=cc_target("sonnet"), turn_id=turn_id,
        ))
        await held.wait_entered()
        # The handle still names the earlier Turn, so the runtime has nothing to end...
        assert await cc_stop.stop(child_id, expected_turn_id=turn_id) is False
        # ...and Stop always commits the durable cancel itself.
        finish_turn(
            turn_id, outcome="cancelled", ended_at="2026-01-01T00:00:00+00:00",
            successor_turn_id="unused-successor", boot_epoch=BOOT_EPOCH,
        )
        held.release.set()
        with pytest.raises(TurnNotPreadmittedError):
            await feeding
    finally:
        held.release.set()
    assert writes == []
    assert _LIVE.get(child_id) is live and not live.turn_active
    await rt.retire(child_id)
