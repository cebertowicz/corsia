"""A queued message joining a running Codex Turn never costs that Turn its output (#5459).

The joining message holds the Turn's later output behind a gate and fences its own
write. Output that was already on its way used to be dropped as stale, and an end
that met the fence was refused, because a Turn can't end while it owns a fenced
input. Either way the Turn stayed ``running`` and the message stayed queued.

Real here: the database, the inbox, the fence, the event handler, the Turn-end
writer and the next Turn's start. Only the Codex process is a stand-in.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from codex_runtime_fixtures import _active_live, _make_mock_app_session, _reset_runtime

pytestmark = pytest.mark.usefixtures("signed_in_defaults")  # a harness turn needs a signed-in Default: no ambient login

THREAD = "codex-output-kept"
JOINING = "joining"
HANG_GUARD_SECONDS = 30
ENDS = {
    "result": ({"kind": "result", "is_error": False, "is_current_turn": True}, "completed"),
    "turn_failed": (
        {"kind": "turn_failed", "message": "boom", "cause": "other", "is_current_turn": True}, "error",
    ),
}


@pytest.fixture(autouse=True)
def _isolated_runtime():
    _reset_runtime()
    yield
    _reset_runtime()


def _row(sql: str, *args: str) -> tuple:
    from infra.database import get_db

    db = get_db()
    try:
        return tuple(db.execute(sql, args).fetchone())
    finally:
        db.close()


def _queue_joining() -> None:
    from core.turn_core import BOOT_EPOCH
    from infra.thread_driver import admit_input
    from infra.time import utc_now_iso

    admission = admit_input(
        THREAD, role="user", content="join in", intent="apply_now", message_id=JOINING,
        turn_id=f"turn-{JOINING}", boot_epoch=BOOT_EPOCH, admitted_at=utc_now_iso(),
    )
    assert admission.batch is None  # the running Turn owns the thread, so it waits in the FIFO


class _Join:
    """One running Codex Turn, one queued message, and the points at which the Turn's output can arrive."""

    def __init__(self, monkeypatch, *, accepts: bool = False) -> None:
        from core.fork_codex_context import CodexForkContext
        from subagents import codex_inbox_batch as inbox, codex_turn_spawn

        self.inbox = inbox
        self.at: dict[str, list[dict]] = {"waiting": [], "during_fence": [], "after_fence": [], "asked": []}
        self.asked = 0
        self.waiting = asyncio.Event()
        self.saved = asyncio.Event()
        self.fresh = _make_mock_app_session("provider-writer")
        session = _make_mock_app_session("provider-writer")
        session.tool_context = CodexForkContext(None, 0)
        session.steer = self._steer
        self.accepts = accepts
        self.live = _active_live(THREAD, session, pending_tool=False)
        self.live.catalog_model_id = "codex/gpt-5-codex"
        self.live.expected_reported_model = self.live.provider_reported_model = "gpt-5-codex"
        self.turn_id = self.live.corsia_turn.turn_id
        self.on_event = codex_turn_spawn._make_on_event(self.live, THREAD, MagicMock())
        self._prepare_input, self._fence_write = inbox.prepare_live_input, inbox.fence_batch_write
        monkeypatch.setattr(inbox, "prepare_live_input", self._prepare)
        monkeypatch.setattr(inbox, "fence_batch_write", self._fence)
        _queue_joining()

    async def _arrive(self, point: str) -> None:
        for event in self.at[point]:
            await self.on_event(dict(event))

    async def _prepare(self, *args, **kwargs):
        prepared = await self._prepare_input(*args, **kwargs)
        if self.at["waiting"]:
            # An earlier event of this Turn is still being saved; these wait behind it.
            # Codex's reader waits for reply text to be saved, so it runs beside the join.
            self.live.delivery_event_tail = asyncio.create_task(self.saved.wait())
            self.reader = asyncio.create_task(self._arrive("waiting"))
            await asyncio.sleep(0)
            asyncio.get_running_loop().call_later(0.2, self.saved.set)
        self.waiting.set()
        return prepared

    async def _fence(self, *args, **kwargs) -> None:
        await self._fence_write(*args, **kwargs)
        if self.at["during_fence"]:
            # The fence is stored but its caller hasn't resumed: time for an unheld end to meet it.
            await self._arrive("during_fence")
            await asyncio.wait({self.live.delivery_event_tail}, timeout=0.2)
        await self._arrive("after_fence")

    async def _steer(self, *_args, on_write_observed, on_drain_confirmed, **_kwargs) -> bool:
        self.asked += 1
        await self._arrive("asked")
        if self.accepts:
            on_write_observed()
            on_drain_confirmed()
        return self.accepts

    async def run(self, *, cancel: bool = False, then: dict | None = None) -> asyncio.Task:
        """Join, then let the Turn's output and every drive it started finish."""
        from subagents.codex_runtime_event_delivery import (
            arm_delivery_event_barrier,
            release_delivery_event_barrier,
        )
        from subagents.codex_runtime_state import drain_detached_drives

        # The gate as the Turn's own first input left it: used once, open.
        arm_delivery_event_barrier(self.live)
        await release_delivery_event_barrier(self.live)
        conn = {"status": "available", "config": {"binary": "codex", "app_server": True}}
        with (
            patch("connections.models.get_connection", return_value=conn),
            patch("subagents.codex_app_server.CodexAppServerSession", return_value=self.fresh),
        ):
            joining = asyncio.create_task(self.inbox.deliver_live_inbox_batch(THREAD))
            if cancel:
                await self.waiting.wait()
                await asyncio.sleep(0.05)
                joining.cancel()
            done, _ = await asyncio.wait({joining}, timeout=HANG_GUARD_SECONDS)
            assert done, "the joining message waited on output that waits on it"
            if then is not None:
                await self.on_event(dict(then))
            if self.live.delivery_event_tail is not None:
                await asyncio.wait({self.live.delivery_event_tail}, timeout=HANG_GUARD_SECONDS)
            await drain_detached_drives()
        return joining

    def turn_status(self) -> str:
        return str(_row("SELECT status FROM active_turns WHERE id=?", self.turn_id)[0])

    def assert_ended_and_next_turn_took_the_message(self, status: str) -> None:
        assert self.turn_status() == status
        state, outcome, turn_id = _row(
            "SELECT delivery_state,write_outcome,active_turn_id FROM messages WHERE id=?", JOINING,
        )
        assert (state, outcome) == ("delivered", "accepted")
        assert turn_id != self.turn_id
        assert self.fresh.start_turn.await_count + self.fresh.start.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ENDS)
@pytest.mark.parametrize(
    ("arrives", "asks_codex"),
    [("waiting", 0), ("during_fence", 1), ("after_fence", 1), ("asked", 1)],
)
async def test_turn_end_survives_a_message_joining(isolated_db, monkeypatch, arrives, asks_codex, end) -> None:
    event, status = ENDS[end]
    join = _Join(monkeypatch)
    join.at[arrives].append(event)

    joined = await join.run()

    assert joined.result() is False
    assert join.asked == asks_codex  # an end already on its way settles the Turn before Codex is asked
    join.assert_ended_and_next_turn_took_the_message(status)


@pytest.mark.asyncio
async def test_turn_end_survives_a_join_cancelled_while_it_waits(isolated_db, monkeypatch) -> None:
    event, status = ENDS["result"]
    join = _Join(monkeypatch)
    join.at["waiting"].append(event)

    joined = await join.run(cancel=True)

    assert joined.cancelled()
    assert join.asked == 0
    join.assert_ended_and_next_turn_took_the_message(status)


@pytest.mark.asyncio
async def test_reply_text_waiting_when_an_accepted_message_joins_is_saved(isolated_db, monkeypatch) -> None:
    event, status = ENDS["result"]
    join = _Join(monkeypatch, accepts=True)
    join.at["waiting"].append({"kind": "assistant_text", "text": "said before the message joined"})

    joined = await join.run(then=event)

    assert joined.result() is True
    text_seq, = _row(
        "SELECT seq FROM messages WHERE thread_id=? AND role='assistant' AND content=?",
        THREAD, "said before the message joined",
    )
    state, turn_id, joined_seq = _row(
        "SELECT delivery_state,active_turn_id,seq FROM messages WHERE id=?", JOINING,
    )
    assert (state, turn_id) == ("delivered", join.turn_id)
    assert text_seq < joined_seq  # what was said first reads first
    assert join.turn_status() == status


@pytest.mark.asyncio
@pytest.mark.parametrize("arrived", ["held_by_the_gate", "after_the_failure"])
async def test_output_of_a_failed_delivery_stays_dropped_when_the_next_message_joins(monkeypatch, arrived) -> None:
    from core.turn_core import TurnIdentity
    from subagents import codex_runtime_event_delivery as delivery
    from subagents.codex_runtime_state import _LiveCodex

    delivered: list[str] = []

    async def deliver(event: dict) -> None:
        delivered.append(event["text"])

    monkeypatch.setattr(delivery.codex_runtime_events, "make_on_event", lambda *_a, **_k: deliver)
    live = _LiveCodex(
        codex_thread_id="provider", session=SimpleNamespace(), parent_thread_id=None,
        name="codex", corsia_turn=TurnIdentity("turn", 1),
    )
    on_event = delivery.runtime_event_handler(live, THREAD, lambda *_: None)
    delivery.arm_delivery_event_barrier(live)
    if arrived == "after_the_failure":
        delivery.fail_delivery_event_barrier(THREAD, live)
    earlier_saved = asyncio.Event()
    live.delivery_event_tail = asyncio.create_task(earlier_saved.wait())
    stale = asyncio.create_task(on_event({"kind": "assistant_text", "text": "stale"}))
    await asyncio.sleep(0)
    if arrived == "held_by_the_gate":
        delivery.fail_delivery_event_barrier(THREAD, live)

    delivery.arm_delivery_event_barrier(live)
    earlier_saved.set()
    await delivery.release_delivery_event_barrier(live)
    await stale
    await on_event({"kind": "assistant_text", "text": "current"})

    assert delivered == ["current"]
