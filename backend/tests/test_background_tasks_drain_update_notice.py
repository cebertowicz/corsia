"""The shutdown drain ends the update-notice family's detached work.

Each test starts the work through the entry point production uses, holds its body
open with a stand-in that takes the replaced function's parameters, and requires
the drain to find and cancel it. The two cancel-mid-work tests run the real
notifier and the real drive, cancelled inside their work, and read the stored
state afterwards.
"""

import asyncio

import pytest

from infra.background_tasks import background_tasks, drain, remaining
from tests.background_tasks_helpers import _HANG_GUARD_SECONDS, drained  # noqa: F401  (fixtures)


def _tracked(name: str) -> list[asyncio.Task]:
    """The keeper's tasks of this exact name on this test's loop."""
    loop = asyncio.get_running_loop()
    return [task for task in background_tasks.copy() if task.get_name() == name and task.get_loop() is loop]


@pytest.mark.asyncio
async def test_drain_cancels_a_classifier_failure_notice(drained, monkeypatch) -> None:
    from automation import update_failure_notice

    async def blocking(version: str, reason: str, reader: str) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(update_failure_notice, "tell_conductor_about_corrections_classifier_failure", blocking)
    update_failure_notice.tell_corrections_classifier_failure_detached("v2", "bad pin", "reader text")
    await asyncio.sleep(0)
    notices = _tracked("update_failure_notice:classifier_failure_notice")
    assert len(notices) == 1, f"classifier failure notices the keeper tracks on this loop: {notices}"
    (notice,) = notices
    await drain()
    assert notice.cancelled(), "the classifier failure notice survived the drain"
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_cancels_a_classifier_load_crash_notice(drained, monkeypatch) -> None:
    from automation import update_failure_notice

    async def blocking(version: str) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(update_failure_notice, "tell_conductor_about_corrections_classifier_load_crash", blocking)
    update_failure_notice.tell_corrections_classifier_load_crash_detached("v1")
    await asyncio.sleep(0)
    notices = _tracked("update_failure_notice:classifier_load_crash_notice")
    assert len(notices) == 1, f"classifier load-crash notices the keeper tracks on this loop: {notices}"
    (notice,) = notices
    await drain()
    assert notice.cancelled(), "the classifier load-crash notice survived the drain"
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_cancels_a_failed_update_notice(drained, monkeypatch) -> None:
    from automation import update_failure_notice

    async def blocking(operation_id: str) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(update_failure_notice, "tell_conductor_about_failed_update", blocking)
    update_failure_notice.tell_conductor_detached("op-1")
    await asyncio.sleep(0)
    notices = _tracked("update_failure_notice:failed_update_notice")
    assert len(notices) == 1, f"failed-update notices the keeper tracks on this loop: {notices}"
    (notice,) = notices
    await drain()
    assert notice.cancelled(), "the failed-update notice survived the drain"
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_cancels_a_schedule_lapse_notice(drained, monkeypatch) -> None:
    from automation import update_failure_notice

    async def blocking(owner_id, summary: str, *, delivery_id: str) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(update_failure_notice, "tell_conductor_about_scheduled_lapse", blocking)
    update_failure_notice.tell_scheduled_lapse_detached("owner-1", "Tonight did not run.", delivery_id="d-1")
    await asyncio.sleep(0)
    notices = _tracked("update_failure_notice:schedule_lapse_notice")
    assert len(notices) == 1, f"schedule-lapse notices the keeper tracks on this loop: {notices}"
    (notice,) = notices
    await drain()
    assert notice.cancelled(), "the schedule-lapse notice survived the drain"
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_cancels_a_resumed_thread_drive(drained) -> None:
    from automation.restart_resumption import resume_threads_detached

    async def blocking(thread_id: str) -> None:
        await asyncio.Event().wait()

    resume_threads_detached(["thread-1", "thread-2"], blocking)
    await asyncio.sleep(0)
    drives = _tracked("restart_resumption:resume_thread")
    assert len(drives) == 2, f"resumed drives the keeper tracks on this loop: {drives}"
    await drain()
    assert all(drive.cancelled() for drive in drives), "a resumed drive survived the drain"
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_cancel_after_delivery_leaves_the_failed_update_unmarked(isolated_db, drained, monkeypatch) -> None:
    """Cancelled after delivery and before the mark: the row stays failed and un-told."""
    from automation import self_restart
    from automation.update_failure_notice import tell_conductor_detached
    from core import agent_roster_queries
    from events import delivery
    from infra.database import get_db

    operation_id = self_restart.try_acquire(
        None, "steve", None, None, "update", kind="update", trigger="manual"
    )
    assert operation_id is not None
    assert self_restart.abort_operation(
        operation_id, error="build summary", failure_code="build_failed"
    )
    monkeypatch.setattr(
        agent_roster_queries, "corsia_agent_contact", lambda _user, _db: ({"id": "conductor"}, None)
    )
    delivered = asyncio.Event()

    async def held_delivery(
        thread_id: str, internal_event: str, summary: str,
        details: dict | None = None, *,
        delivery_id: str | None = None, chip: str | None = None, notice: str | None = None,
    ) -> bool:
        delivered.set()
        await asyncio.Event().wait()  # the drain cancels here: delivered, not yet marked
        return True

    monkeypatch.setattr(delivery, "deliver_to_thread", held_delivery)
    tell_conductor_detached(operation_id)
    await asyncio.wait_for(delivered.wait(), _HANG_GUARD_SECONDS)
    notices = _tracked("update_failure_notice:failed_update_notice")
    assert len(notices) == 1, f"failed-update notices the keeper tracks on this loop: {notices}"
    (notice,) = notices
    await drain()
    assert notice.cancelled(), "the failed-update notice survived the drain"
    assert remaining() == 0
    connection = get_db()
    try:
        row = connection.execute(
            "SELECT status, conductor_told_at FROM self_restart_requests WHERE id=?",
            (operation_id,),
        ).fetchone()
    finally:
        connection.close()
    assert tuple(row) == ("failed", None), f"the un-told row after the cut: {tuple(row)}"


@pytest.mark.asyncio
async def test_drain_cancel_inside_drive_leaves_the_held_input_queued(isolated_db, drained, monkeypatch) -> None:
    """Cancelled inside drive_thread: the input stays queued and no Turn half-started."""
    from automation.restart_resumption import idle_threads_with_held_input, resume_threads_detached
    from infra import thread_execution
    from infra.database import get_db

    thread_id = "drain-resume-thread"
    db = get_db()
    try:
        db.execute(
            "INSERT INTO threads (id,user_id,model,created_at,updated_at) VALUES (?,?,?,?,?)",
            (thread_id, "user-1", "oMLX/qwen", "t0", "t0"),
        )
        db.execute(
            "INSERT INTO messages(id,thread_id,role,content,created_at,seq,delivery_state,input_order) "
            "VALUES (?,?, 'user', 'x', 't', 1, 'queued', 1)",
            (f"{thread_id}-input", thread_id),
        )
        db.commit()
    finally:
        db.close()

    started = asyncio.Event()

    async def blocking_drive_idle_thread(thread_id: str, *, connection_limit_subject=None):
        started.set()
        await asyncio.Event().wait()  # the drain cancels inside the drive

    monkeypatch.setattr(thread_execution, "drive_idle_thread", blocking_drive_idle_thread)
    resume_threads_detached([thread_id], thread_execution.drive_thread)
    await asyncio.wait_for(started.wait(), _HANG_GUARD_SECONDS)
    drives = _tracked("restart_resumption:resume_thread")
    assert len(drives) == 1, f"resumed drives the keeper tracks on this loop: {drives}"
    (drive,) = drives
    await drain()
    assert drive.cancelled(), "the resumed drive survived the drain"
    assert remaining() == 0
    connection = get_db()
    try:
        state = tuple(connection.execute(
            "SELECT delivery_state, active_turn_id FROM messages WHERE id=?",
            (f"{thread_id}-input",),
        ).fetchone())
        turns = connection.execute(
            "SELECT COUNT(*) FROM active_turns WHERE thread_id=?", (thread_id,)
        ).fetchone()[0]
        held = idle_threads_with_held_input(connection, thread_id)
    finally:
        connection.close()
    assert state == ("queued", None), f"the input after the cut: {state}"
    assert turns == 0, f"a half-started Turn survived the cut: {turns}"
    assert held == (thread_id,), f"the finder no longer sees the held input: {held}"