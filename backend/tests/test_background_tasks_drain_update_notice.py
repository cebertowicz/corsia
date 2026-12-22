"""The shutdown drain ends the update-notice family's detached work.

Each test starts the work through the entry point production uses, holds its body
open with a stand-in that takes the replaced function's parameters, and requires
the drain to find and cancel it. The cancel-mid-work tests run the real notifier
or the real drive, cancelled inside their work, and read the stored state
afterwards; where the input was already claimed, the next startup's recovery
must claim it again.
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
    from functools import partial

    from automation import self_restart
    from automation.update_failure_notice import tell_conductor_detached
    from core import agent_roster_queries
    from events import delivery
    from infra.database import get_db
    from infra.db_async import run_in_db

    operation_id = await run_in_db(partial(
        self_restart.try_acquire, None, "steve", None, None, "update", kind="update", trigger="manual",
    ))
    assert operation_id is not None
    assert await run_in_db(partial(
        self_restart.abort_operation, operation_id, error="build summary", failure_code="build_failed",
    ))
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


# A drain cancel after the real drive has claimed its input and before any provider
# write. Since #4410 a shutdown leaves that Turn running with its input queued, and the
# next startup's recovery claims it again. Modelled on test_shutdown_keeps_claimed_input.

CLAIM_THREAD = "drain-claim-thread"


@pytest.fixture
def claim_thread(isolated_db, monkeypatch):
    """One idle thread with nothing broadcast.

    The real admission can make this worker's first ``import litellm`` (via the
    checkpoint-capacity token count), inside its write transaction. Unless the cost
    map is local, that import fetches it over the network, as ``main.py`` prevents.
    """
    from infra import state
    from infra.database import get_db

    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "true")
    for name in ("broadcast_event", "broadcast_to_user", "broadcast_to_thread"):
        monkeypatch.setattr(state, name, lambda *_args: None)
    monkeypatch.setattr(state, "owner_broadcast", lambda *_args: lambda _frame: None)
    db = get_db()
    try:
        db.execute(
            "INSERT INTO threads (id,user_id,model,created_at,updated_at) VALUES (?,?,?,?,?)",
            (CLAIM_THREAD, "user-1", "anthropic/claude-3-5-sonnet", "t0", "t0"),
        )
        db.commit()
    finally:
        db.close()


def _claim_state() -> tuple[tuple, list[str]]:
    """The one input's (delivery_state, write_outcome, owned) and every Turn's status."""
    from infra.database import get_db

    db = get_db()
    try:
        message = tuple(db.execute(
            "SELECT delivery_state,write_outcome,active_turn_id IS NOT NULL FROM messages "
            "WHERE thread_id=? AND input_order IS NOT NULL", (CLAIM_THREAD,),
        ).fetchone())
        turns = [str(row[0]) for row in db.execute(
            "SELECT status FROM active_turns WHERE thread_id=? ORDER BY turn_order", (CLAIM_THREAD,),
        )]
        return message, turns
    finally:
        db.close()


def _hold_after_claim(monkeypatch) -> asyncio.Event:
    """Hold the real drive after its claim and before any provider write."""
    reached = asyncio.Event()

    async def held(*_args, **_kwargs):
        reached.set()
        await asyncio.Event().wait()  # the drain cancels here: claimed, never written

    monkeypatch.setattr("infra.thread_execution._prepare_batch", held)
    return reached


async def _shut_down() -> None:
    """Forget the loop, stop Native owners and drain, in the order ``lifespan`` does."""
    from loguru import logger

    import infra.app_loop as app_loop
    from app_shutdown_native import shutdown_native_turns

    app_loop.capture(asyncio.get_running_loop())
    app_loop.clear()
    await shutdown_native_turns(logger)
    await drain()


async def _assert_next_startup_claims_it_again() -> None:
    from functools import partial

    from infra.db_async import run_in_db
    from infra.thread_recovery import recover_threads

    recovered = await run_in_db(partial(
        recover_threads, boot_epoch="next-boot", recovered_at="t9", successor_id=lambda _thread: "next-turn",
    ))
    assert _claim_state() == (("queued", None, True), ["error", "running"])
    assert [settled.successor.turn_id for settled in recovered.settlements] == ["next-turn"]


@pytest.mark.asyncio
async def test_drain_cancel_after_the_resume_claims_leaves_it_for_the_next_startup(
    claim_thread, drained, monkeypatch,  # noqa: F811
) -> None:
    from automation.restart_resumption import resume_threads_detached
    from infra import thread_execution
    from infra.database import get_db

    db = get_db()
    try:
        db.execute(
            "INSERT INTO messages(id,thread_id,role,content,created_at,seq,delivery_state,"
            "input_order,target_model,target_execution_epoch) "
            "SELECT ?,id,'user','x','t',1,'queued',1,model,execution_epoch FROM threads WHERE id=?",
            (f"{CLAIM_THREAD}-input", CLAIM_THREAD),
        )
        db.commit()
    finally:
        db.close()
    reached = _hold_after_claim(monkeypatch)

    resume_threads_detached([CLAIM_THREAD], thread_execution.drive_thread)
    await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
    assert _claim_state() == (("queued", None, True), ["running"])
    (drive,) = _tracked("restart_resumption:resume_thread")
    await _shut_down()

    assert drive.cancelled(), "the resumed drive survived the drain"
    assert remaining() == 0
    assert _claim_state() == (("queued", None, True), ["running"])
    await _assert_next_startup_claims_it_again()


async def _failed_update(monkeypatch) -> tuple[str, str | None]:
    from functools import partial

    from automation import self_restart
    from automation.update_failure_notice import tell_conductor_detached
    from infra.db_async import run_in_db

    operation_id = await run_in_db(partial(
        self_restart.try_acquire, None, "steve", None, None, "update", kind="update", trigger="manual",
    ))
    assert operation_id is not None
    assert await run_in_db(partial(
        self_restart.abort_operation, operation_id, error="build summary", failure_code="build_failed",
    ))
    tell_conductor_detached(operation_id)
    return "update_failure_notice:failed_update_notice", operation_id


async def _classifier_failure(monkeypatch) -> tuple[str, str | None]:
    from automation.update_failure_notice import tell_corrections_classifier_failure_detached
    from jobs import corrections_recording

    monkeypatch.setattr(corrections_recording, "owner_user_ids", lambda *_args: ["steve"])
    tell_corrections_classifier_failure_detached("v2", "bad pin", "reader text")
    return "update_failure_notice:classifier_failure_notice", None


@pytest.mark.asyncio
@pytest.mark.parametrize("notice", [_failed_update, _classifier_failure])
async def test_drain_cancel_after_a_notice_is_claimed_leaves_it_for_the_next_startup(
    claim_thread, drained, monkeypatch, notice,  # noqa: F811
) -> None:
    """The real notifier and the real ``deliver_to_thread``, cancelled after the claim.

    ``deliver_to_thread`` drives the claimed batch inline (send_thread_input awaits
    execute_claimed_batch), so the drain's cancel lands inside the notice task.
    """
    from core import agent_roster_queries
    from infra.database import get_db

    monkeypatch.setattr(
        agent_roster_queries, "corsia_agent_contact", lambda _user, _db: ({"id": CLAIM_THREAD}, None),
    )
    reached = _hold_after_claim(monkeypatch)

    name, operation_id = await notice(monkeypatch)
    await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
    assert _claim_state() == (("queued", None, True), ["running"])
    (task,) = _tracked(name)
    await _shut_down()

    assert task.cancelled(), "the notice survived the drain"
    assert remaining() == 0
    assert _claim_state() == (("queued", None, True), ["running"])
    if operation_id is not None:
        connection = get_db()
        try:
            row = tuple(connection.execute(
                "SELECT status, conductor_told_at FROM self_restart_requests WHERE id=?", (operation_id,),
            ).fetchone())
        finally:
            connection.close()
        assert row == ("failed", None), f"the failed Update after the cut: {row}"
    await _assert_next_startup_claims_it_again()