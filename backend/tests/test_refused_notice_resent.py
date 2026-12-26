"""A notice whose first delivery failed is sent again once its agent can run (#4528).

The refused input keeps its id for good, so a retry under that id is answered
with the old refusal. These drive the real send path: only the model's readiness
and the Turn's execution stand in.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi import HTTPException

import infra.send_service as send_service
from core.turn_core import settle_turn_terminal
from events import delivery
from infra import bulletin_live, bulletins
from infra.database import get_db
from tests.cc_runtime_fixtures import cc_target
from tests.event_routing_helpers import mk_thread
from tests.test_bulletins import _clear_ledger

AGENT = "notice-agent"


@pytest.fixture
def model(isolated_db, monkeypatch):
    """The agent's model, which ``model["ready"]`` turns on; a Turn that runs is recorded and completes."""
    state = {"ready": False, "ran": []}

    async def target(*_args):
        ready = cc_target("opus")
        return ready if state["ready"] else replace(
            ready, available=False, availability_reason="connection_unavailable",
        )

    async def execute(batch, **_kwargs):
        db = get_db()
        try:
            db.execute(
                "UPDATE messages SET delivery_state='delivered',write_outcome='accepted' WHERE active_turn_id=?",
                (batch.turn_id,),
            )
            db.commit()
        finally:
            db.close()
        state["ran"].extend(item.message_id for item in batch.items)
        await settle_turn_terminal(batch.turn_id, "completed")

    monkeypatch.setattr(send_service, "_target_for", target)
    monkeypatch.setattr(send_service, "execute_claimed_batch", execute)
    monkeypatch.setattr("connections.pinned_harness.install_running", lambda *_args: False)
    mk_thread(AGENT)
    return state


def _rows(event: str, agent: str = AGENT) -> list[tuple[str, str]]:
    db = get_db()
    try:
        return [(row["id"], row["delivery_state"]) for row in db.execute(
            "SELECT id,delivery_state FROM messages WHERE thread_id=? AND content LIKE ? ORDER BY input_order",
            (agent, f"[EVENT: {event}]%"),
        )]
    finally:
        db.close()


async def _another_turn_completes(model) -> None:
    """The agent runs an unrelated Turn, as it does once its model is back."""
    model["ready"] = True
    assert await delivery.deliver_to_thread(AGENT, "test.other", "Something else.", delivery_id="other")


@pytest.mark.asyncio
async def test_a_refused_system_change_notice_arrives_once_when_the_agent_runs_again(monkeypatch, model) -> None:
    _clear_ledger()
    identity = bulletins.SystemIdentity("1", "first", (("a", "1"),))
    monkeypatch.setattr(bulletins, "system_identity", lambda: identity)
    monkeypatch.setattr("infra.corsia_agent.get_corsia_agent", lambda *_args, **_kwargs: AGENT)
    assert await bulletin_live.check_live_bulletins() is False
    identity = bulletins.SystemIdentity("2", "second", (("a", "2"),))

    assert await bulletin_live.check_live_bulletins() is False
    assert [state for _id, state in _rows("system.bulletin")] == ["failed"]

    await _another_turn_completes(model)
    assert await bulletin_live.check_live_bulletins() is True
    assert [state for _id, state in _rows("system.bulletin")] == ["failed", "delivered"]

    assert await bulletin_live.check_live_bulletins() is False
    assert len(_rows("system.bulletin")) == 2


async def _send() -> bool:
    return await delivery.deliver_to_thread(
        AGENT, "test.notice", "Read this.", delivery_id="notice", resend_failed=True,
    )


def _states() -> list[str]:
    return [state for _id, state in _rows("test.notice")]


@pytest.mark.asyncio
async def test_retries_add_no_input_until_the_agent_has_run(model) -> None:
    for _attempt in range(3):
        assert await _send() is False
    assert _states() == ["failed"]


@pytest.mark.asyncio
async def test_a_turn_from_before_the_failure_does_not_count_as_the_agent_running_again(model) -> None:
    await _another_turn_completes(model)
    model["ready"] = False
    assert await _send() is False
    model["ready"] = True
    assert await _send() is False
    assert _states() == ["failed"]


@pytest.mark.asyncio
async def test_a_second_refusal_waits_for_the_agent_again_and_then_arrives_once(model) -> None:
    assert await _send() is False
    await _another_turn_completes(model)
    model["ready"] = False
    assert await _send() is False
    assert await _send() is False
    assert _states() == ["failed", "failed"]

    model["ready"] = True
    assert await delivery.deliver_to_thread(AGENT, "test.other", "One more.", delivery_id="other-2")
    assert await _send() is True
    assert await _send() is True
    assert _states() == ["failed", "failed", "delivered"]


@pytest.mark.asyncio
async def test_a_notice_someone_cancelled_stays_cancelled(model) -> None:
    assert await _send() is False
    db = get_db()
    try:
        db.execute("UPDATE messages SET delivery_state='cancelled' WHERE id=?", (_rows("test.notice")[0][0],))
        db.commit()
    finally:
        db.close()
    await _another_turn_completes(model)
    assert await _send() is False
    assert _states() == ["cancelled"]


@pytest.mark.asyncio
async def test_a_notice_the_previous_agent_never_got_reaches_the_one_that_took_over(model) -> None:
    assert await _send() is False
    mk_thread("next-agent")

    async def send_to_next() -> bool:
        return await delivery.deliver_to_thread(
            "next-agent", "test.notice", "Read this.", delivery_id="notice", resend_failed=True,
        )

    model["ready"] = True
    assert await delivery.deliver_to_thread("next-agent", "test.other", "Something else.", delivery_id="next")
    assert await send_to_next() is True
    assert await send_to_next() is True
    assert _states() == ["failed"]
    assert [state for _id, state in _rows("test.notice", "next-agent")] == ["delivered"]


async def _press_retry(message_id: str) -> str:
    """What the chat's Retry on this failed input does; returns the copy it sent."""
    from api.thread_inbox_actions import retry_thread_delivery_now
    from infra.delivery_retry import retry_id

    db = get_db()
    try:
        owner = db.execute("SELECT user_id FROM threads WHERE id=?", (AGENT,)).fetchone()["user_id"]
    finally:
        db.close()
    try:
        await retry_thread_delivery_now(AGENT, message_id, owner)
    except HTTPException:
        pass  # The copy failed too; the caller reads its state.
    return retry_id(message_id)


@pytest.mark.asyncio
async def test_a_notice_already_retried_from_the_chat_is_not_sent_again(model) -> None:
    assert await _send() is False
    model["ready"] = True
    await _press_retry(_rows("test.notice")[0][0])
    assert _states() == ["failed", "delivered"]

    assert await delivery.deliver_to_thread(AGENT, "test.other", "Something else.", delivery_id="other")
    assert await _send() is True
    assert _states() == ["failed", "delivered"]


@pytest.mark.asyncio
async def test_a_retry_that_failed_too_leaves_the_notice_to_the_next_automatic_try(model) -> None:
    assert await _send() is False
    await _another_turn_completes(model)
    model["ready"] = False
    await _press_retry(_rows("test.notice")[0][0])
    assert _states() == ["failed", "failed"]

    # The agent last ran before the Retry failed, so nothing shows it can run now.
    assert await _send() is False
    assert _states() == ["failed", "failed"]

    model["ready"] = True
    assert await delivery.deliver_to_thread(AGENT, "test.other", "One more.", delivery_id="other-2")
    assert await _send() is True
    assert _states() == ["failed", "failed", "delivered"]


@pytest.mark.asyncio
async def test_a_retry_someone_cancelled_stays_cancelled(model) -> None:
    assert await _send() is False
    copy = await _press_retry(_rows("test.notice")[0][0])
    db = get_db()
    try:
        db.execute("UPDATE messages SET delivery_state='cancelled' WHERE id=?", (copy,))
        db.commit()
    finally:
        db.close()
    await _another_turn_completes(model)
    assert await _send() is False
    assert _states() == ["failed", "cancelled"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["failure", "load_crash"])
async def test_a_classifier_fault_reported_again_after_a_restart_arrives_once(monkeypatch, model, fault) -> None:
    from automation import update_failure_notice as notices

    monkeypatch.setattr("core.agent_roster_queries.corsia_agent_contact", lambda _owner, _db: ({"id": AGENT}, None))
    monkeypatch.setattr("jobs.corrections_recording.owner_user_ids", lambda: ["owner"])

    async def report() -> None:
        if fault == "failure":
            await notices.tell_conductor_about_corrections_classifier_failure("v1", "bad asset", "its file is damaged")
        else:
            await notices.tell_conductor_about_corrections_classifier_load_crash("v1")

    await report()
    await _another_turn_completes(model)
    for _restart in range(2):
        await report()
    event = {"failure": "failed", "load_crash": "load_crash"}[fault]
    assert [state for _id, state in _rows(f"system.corrections_classifier_{event}")] == ["failed", "delivered"]


@pytest.mark.asyncio
async def test_a_refused_local_download_notice_arrives_and_is_marked_told(monkeypatch, tmp_path, model) -> None:
    from llm import local_setup_operation as records
    from llm.local_model import LocalModel
    from onboarding import local_download_wake

    monkeypatch.setattr("infra.config.STATE_ROOT", tmp_path)
    monkeypatch.setattr("infra.corsia_agent.get_corsia_agent", lambda *_args, **_kwargs: AGENT)
    monkeypatch.setattr(local_download_wake, "_first_run_rendered", lambda _thread_id: True)
    records.write(replace(
        records.Operation.for_model(LocalModel("test/qwen", 1024, 32768), "setup", onboarding=True),
        flight_id="flight", result={"ok": False, "cause": "disk_full"},
    ))

    assert await local_download_wake.flush_pending_local_download() is False
    await _another_turn_completes(model)
    assert await local_download_wake.flush_pending_local_download() is True
    assert [state for _id, state in _rows(local_download_wake.EVENT)] == ["failed", "delivered"]
    assert records.read().notified is True


@pytest.mark.asyncio
async def test_a_refused_corrections_notice_arrives_once(monkeypatch, model) -> None:
    from jobs import corrections_activation
    from tests.test_corrections_activation import _version

    monkeypatch.setattr("core.agent_roster_queries.corsia_agent_contact", lambda _owner, _db: ({"id": AGENT}, None))
    version = _version()
    assert corrections_activation.complete_backfill(
        version, owner_user_id="owner", weeks=13, before_count=1.0, after_count=2.0,
    )

    await corrections_activation.tell_conductor_about_activation(version)
    await _another_turn_completes(model)
    for _attempt in range(2):
        await corrections_activation.tell_conductor_about_activation(version)
    assert [state for _id, state in _rows("system.corrections_classifier_activated")] == ["failed", "delivered"]
