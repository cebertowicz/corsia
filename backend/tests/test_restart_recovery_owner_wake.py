"""A restart that ends a worker's Turn tells the worker's owner in that restart.

Recovery commits the dead Turn's terminal before the port binds, so it never
reached the turn-end hook every live terminal runs. The drive phase records that
hook for each Turn recovery ended, through the same delegation links the live
hook reads, so the owner's wake and the worker's liveness follow.
"""

from __future__ import annotations

import asyncio

import pytest
from loguru import logger

from infra.thread_recovery import RESTART_TURN_ERROR, recover_threads
from tests.child_parent_notice_helpers import begin_worker_turn, delegated, wakes


def _run_turn_on(db, thread_id: str, *, boot_epoch: str | None = None) -> None:
    """Give ``thread_id`` a running Turn from a dead boot, or from ``boot_epoch``."""
    begin_worker_turn(db, "turn-1")
    db.execute(
        "UPDATE active_turns SET thread_id=?, boot_epoch=COALESCE(?,boot_epoch) "
        "WHERE id='turn-1'",
        (thread_id, boot_epoch),
    )
    db.commit()


@pytest.fixture
def seeded(isolated_db):
    from infra.database import get_db

    db = get_db()
    try:
        db.execute(
            "INSERT INTO projects (id,name,created_at,updated_at) "
            "VALUES ('project-1','Project','t','t')"
        )
        for thread_id, spawned_by in (("parent", None), ("worker", "parent"), ("solo", None)):
            db.execute(
                "INSERT INTO threads "
                "(id,user_id,project_id,spawned_by,model,created_at,updated_at) "
                "VALUES (?,'user-1','project-1',?,'native/model','t','t')",
                (thread_id, spawned_by),
            )
        db.commit()
        yield db
    finally:
        db.close()


@pytest.fixture
def delegation(seeded):
    """A parent whose delegated worker has a running Turn from a dead boot."""
    delegated(seeded)
    _run_turn_on(seeded, "worker")
    return seeded


@pytest.fixture
def solo(seeded):
    """An undelegated thread with open plan work and a running Turn from a dead boot."""
    from plans import service

    plan = service.ensure_plan("thread", "solo", db=seeded)
    service.add_node(
        plan.id, kind="task", title="Open work", acceptance_criteria="Done", db=seeded,
    )
    seeded.commit()
    _run_turn_on(seeded, "solo")
    return seeded


@pytest.fixture
def current_epoch(seeded):
    """A delegated worker whose running Turn belongs to this process."""
    from core.turn_core import BOOT_EPOCH

    delegated(seeded)
    _run_turn_on(seeded, "worker", boot_epoch=BOOT_EPOCH)
    return seeded


@pytest.fixture
def driven(monkeypatch):
    """Capture the threads the turn-end hook drives and silence unrelated drives."""
    from automation import restart_startup
    from plans import public

    threads: list[str] = []

    async def drive_threads(thread_ids):
        threads.extend(thread_ids)

    async def replay():
        return None

    monkeypatch.setattr(public, "drive_threads", drive_threads)
    monkeypatch.setattr("infra.thread_execution.drive_thread", lambda thread_id: replay())
    monkeypatch.setattr(restart_startup, "_replay_held_webhooks", replay)
    return threads


async def _restart():
    from automation import restart_startup

    recovered, wake_threads, _rolled_back = await restart_startup.reconcile_startup_continuity(logger)
    await restart_startup.drive_startup_continuity(recovered, wake_threads, logger)
    return recovered


def _turn(db, turn_id: str) -> tuple[str, str | None]:
    row = db.execute("SELECT status,error FROM active_turns WHERE id=?", (turn_id,)).fetchone()
    return str(row["status"]), row["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("guard_skipped", [False, True])
async def test_restart_ended_worker_notifies_parent_only_when_recovery_skipped(delegation, driven, guard_skipped):
    if guard_skipped:
        delegation.execute(
            "INSERT INTO messages (id,thread_id,role,content,created_at,active_turn_id,metadata,delivery_state) "
            "VALUES ('previous-recovery','worker','system','input','t','turn-1',?,'delivered')",
            ('{"kind":"restart_recovery"}',),
        )
        delegation.commit()
    recovered = await _restart()

    assert recovered.ended_turns == (("worker", "turn-1"),)
    assert _turn(delegation, "turn-1") == ("error", RESTART_TURN_ERROR)
    appended = wakes(delegation)
    assert [str(row["id"]).split(":")[1] for row in appended] == (
        ["child_turn_errored"] if guard_skipped else []
    )
    if guard_skipped:
        assert RESTART_TURN_ERROR in str(appended[0]["content"])
    assert ("parent" in driven) is guard_skipped

    # The Turn is terminal, so no later pass ends or records it again.
    again = await asyncio.to_thread(
        recover_threads, boot_epoch="boot-3", recovered_at="t9",
        successor_id=lambda thread_id: f"next-{thread_id}",
    )
    assert again.ended_turns == ()
    assert len(wakes(delegation)) == int(guard_skipped)


@pytest.mark.asyncio
async def test_failed_recovery_admission_tells_parent_once(delegation, monkeypatch):
    from automation import restart_startup
    from infra import thread_execution, unavailable_model_recovery
    from infra.send_types import SendRejected
    from plans import public

    driven = []

    async def drive_threads(thread_ids):
        driven.extend(thread_ids)

    async def resolve(_model, _batch):
        return object()

    async def refuse(*_args, **_kwargs):
        raise SendRejected(409, "confinement refused")

    async def replay():
        return None

    monkeypatch.setattr(public, "drive_threads", drive_threads)
    monkeypatch.setattr(unavailable_model_recovery, "resolve_or_hold", resolve)
    monkeypatch.setattr(thread_execution, "_prepare_batch", refuse)
    monkeypatch.setattr(restart_startup, "_replay_held_webhooks", replay)
    monkeypatch.setattr("infra.carry_in_drain.request_drain", lambda: None)

    from infra import failed_wake_surface
    original_drive = failed_wake_surface.drive_failed_wake_owners
    committed_reports = []

    async def observe_commit(ids):
        reports = delegation.execute(
            "SELECT id,delivery_state FROM messages WHERE thread_id='parent' AND id LIKE 'wake-failed:%'"
        ).fetchall()
        if reports and not committed_reports:
            committed_reports.extend((row['id'], row['delivery_state']) for row in reports)
            assert wakes(delegation) == []
        await original_drive(ids)

    monkeypatch.setattr('infra.thread_execution.drive_failed_wake_owners', observe_commit)
    recovered = await _restart()

    assert recovered.registered_recovery_turns == ("turn-1",)
    assert len(committed_reports) == 1 and committed_reports[0][1] == 'queued'
    report_id = committed_reports[0][0]
    assert delegation.execute('SELECT delivery_state FROM messages WHERE id=?', (report_id,)).fetchone()[0] == 'failed'
    assert wakes(delegation) == []
    parked = delegation.execute(
        "SELECT external_id FROM dead_letter_events WHERE reason='wake_failed_after_accept'"
    ).fetchall()
    assert any(report_id in str(row[0]) for row in parked)


@pytest.mark.asyncio
async def test_failed_recovery_wake_is_admitted_by_parent_once(delegation, monkeypatch):
    from automation import restart_startup
    from infra import thread_execution, unavailable_model_recovery
    from infra.send_types import SendRejected

    accepted = []
    original_driver = thread_execution.drive_turn_admission

    async def capture_parent(admission):
        if admission.thread_id == 'parent':
            accepted.extend(item.message_id for item in admission.items)
            return None
        return await original_driver(admission)

    async def resolve(*_args):
        return object()

    async def refuse(*_args, **_kwargs):
        raise SendRejected(409, 'confinement refused')

    async def nothing(*_args, **_kwargs):
        return None

    monkeypatch.setattr(unavailable_model_recovery, 'resolve_or_hold', resolve)
    monkeypatch.setattr(thread_execution, '_prepare_batch', refuse)
    monkeypatch.setattr(thread_execution, 'drive_turn_admission', capture_parent)
    monkeypatch.setattr(restart_startup, '_replay_held_webhooks', nothing)
    monkeypatch.setattr('infra.carry_in_drain.request_drain', lambda: None)
    await _restart()
    reports = [item for item in accepted if item.startswith('wake-failed:')]
    assert len(reports) == 1
    assert wakes(delegation) == []


@pytest.mark.asyncio
async def test_nonwake_failure_records_notice_in_terminal_transaction(seeded, monkeypatch):
    from infra import thread_execution, unavailable_model_recovery
    from infra.thread_driver import admit_input
    from plans import public

    delegated(seeded)
    admission = admit_input('worker', role='user', content='work', intent='apply_now',
                            message_id='ordinary-input', turn_id='ordinary-turn', boot_epoch='boot',
                            admitted_at='t', db=seeded)
    seeded.commit()
    driven = []
    original_notify = public.notify_turn_error
    recorded = []

    def check_transaction(db, *args, **kwargs):
        assert db.in_transaction
        assert db.execute("SELECT status FROM active_turns WHERE id='ordinary-turn'").fetchone()[0] == 'error'
        original_notify(db, *args, **kwargs)
        assert len(wakes(db)) == 1
        recorded.append(True)

    monkeypatch.setattr(public, 'notify_turn_error', check_transaction)

    async def drive(threads):
        assert seeded.execute("SELECT status FROM active_turns WHERE id='ordinary-turn'").fetchone()[0] == 'error'
        assert len(wakes(seeded)) == 1
        driven.extend(threads)

    async def resolve(*_args):
        return object()

    async def refuse(*_args, **_kwargs):
        raise ValueError('ordinary admission failed')

    monkeypatch.setattr(public, 'drive_threads', drive)
    monkeypatch.setattr(unavailable_model_recovery, 'resolve_or_hold', resolve)
    monkeypatch.setattr(thread_execution, '_prepare_batch', refuse)
    with pytest.raises(ValueError, match='ordinary admission failed'):
        await thread_execution.drive_claimed_batch(admission.batch)
    assert recorded == [True] and driven == ['parent']
    assert 'ordinary admission failed' in wakes(seeded)[0]['content']


@pytest.mark.asyncio
async def test_plan_admission_failure_without_turn_tells_parent(seeded, monkeypatch):
    from infra.thread_driver import admit_input
    from infra.turn_admission_driver import drive_turn_admission
    from plans import public, service

    delegated(seeded)
    driven = []

    def refuse(*_args, **_kwargs):
        raise service.PlanError("plan refusal")

    async def drive(threads):
        driven.extend(threads)

    async def nothing(*_args, **_kwargs):
        return None

    monkeypatch.setattr(public, "snapshot_after_admission", refuse)
    monkeypatch.setattr(public, "drive_threads", drive)
    monkeypatch.setattr("infra.turn_admission_driver.broadcast_message_rows", nothing)
    monkeypatch.setattr("thread.model_pending.drive_pending_model_switch", nothing)
    admission = admit_input("worker", role="user", content="work", intent="apply_now",
                            message_id="new-input", turn_id="no-turn", boot_epoch="boot",
                            admitted_at="t", db=seeded)
    seeded.commit()
    await drive_turn_admission(admission.batch)
    notices = wakes(seeded)
    assert len(notices) == 1 and "child_turn_errored" in notices[0]["id"]
    assert "Pause the active plan" in notices[0]["content"]
    assert driven == ["parent"]
    assert seeded.execute("SELECT 1 FROM active_turns WHERE id='no-turn'").fetchone() is None


@pytest.mark.asyncio
async def test_native_preacceptance_failure_tells_parent_after_terminal(seeded, monkeypatch):
    from types import SimpleNamespace
    from infra.thread_driver import admit_input
    from plans import public
    from ws.turn_helpers import settle_preadmitted_failure

    delegated(seeded)
    admitted = admit_input('worker', role='user', content='work', intent='apply_now',
                           message_id='native-input', turn_id='native-turn', boot_epoch='boot',
                           admitted_at='t', db=seeded)
    seeded.commit()
    driven = []

    async def drive(threads):
        assert seeded.execute("SELECT status FROM active_turns WHERE id='native-turn'").fetchone()[0] == 'error'
        driven.extend(threads)

    async def receipt(*_args):
        return None

    monkeypatch.setattr(public, 'drive_threads', drive)
    request = SimpleNamespace(thread_id='worker', settle_delivery_terminal=receipt,
                              provider_acceptance=None, start_ack=None)
    await settle_preadmitted_failure(request, ValueError('native refused'), admitted.batch.identity)
    assert len(wakes(seeded)) == 1 and 'native refused' in wakes(seeded)[0]['content']
    assert driven == ['parent']


@pytest.mark.asyncio
async def test_failed_wake_report_to_parent_prevents_child_error_duplicate(seeded, monkeypatch):
    from events.delivery import enqueue_event_wake
    from infra.failed_child_admission import drive_failed_child, record_failed_child
    from infra.input_sequencing import sequence_attempt
    from plans import public

    delegated(seeded)
    seeded.execute("UPDATE threads SET parent_thread_id='parent' WHERE id='worker'")
    seeded.commit()
    enqueue_event_wake('worker', 'system.restart.recovery', 'recover', message_id='failure-input')
    rows = seeded.execute("SELECT * FROM messages WHERE id='failure-input'").fetchall()
    sequence_attempt(seeded, rows, state='failed', outcome='proved_no_write', error='refused')
    seeded.commit()
    driven = []

    async def drive(threads):
        driven.extend(threads)

    monkeypatch.setattr(public, 'drive_threads', drive)
    notice = record_failed_child(seeded, 'worker', 'refused', message_ids=('failure-input',))
    seeded.commit()
    await drive_failed_child(notice)
    public.notify_turn_error(seeded, 'worker', error='refused', message_ids=('failure-input',))
    assert wakes(seeded) == [] and driven == []
    reports = seeded.execute("SELECT content FROM messages WHERE thread_id='parent' AND id LIKE 'wake-failed:failure-input:%'").fetchall()
    assert len(reports) == 1 and 'refused' in reports[0][0]


@pytest.mark.parametrize('kind', ['provider', 'account'])
def test_generic_wake_report_does_not_hide_specific_refusal(seeded, monkeypatch, kind):
    import json
    from events.delivery import enqueue_event_wake
    from infra.input_sequencing import sequence_attempt
    from plans import delegation_child_lifecycle, wait_causes

    delegated(seeded)
    seeded.execute("UPDATE threads SET parent_thread_id='parent' WHERE id='worker'")
    seeded.commit()
    enqueue_event_wake('worker', 'system.restart.recovery', 'recover', message_id='specific-input')
    rows = seeded.execute("SELECT * FROM messages WHERE id='specific-input'").fetchall()
    sequence_attempt(seeded, rows, state='failed', outcome='proved_no_write', error='refused')
    assert seeded.execute("SELECT 1 FROM messages WHERE thread_id='parent' AND id LIKE 'wake-failed:specific-input:%'").fetchone()
    if kind == 'account':
        monkeypatch.setattr(wait_causes, 'stalled_why', lambda *_args: 'account')
        monkeypatch.setattr('connections.read_account_readiness', lambda *_args, **_kwargs: {
            'worker': {'ready': False, 'cause': 'account_signed_out'},
        })
    delegation_child_lifecycle.notify_turn_error(
        seeded, 'worker', error="You've hit your session limit.",
        resumes_at='2099-01-01T12:00:00+00:00', message_ids=('specific-input',),
    )
    [notice] = wakes(seeded)
    assert 'child_provider_refused' in notice['id']
    if kind == 'account':
        assert json.loads(notice['metadata'])['account_hold_state'] == 'unready'
    else:
        assert 'resumes on its own at 2099-01-01 12:00 UTC' in notice['content']


@pytest.mark.asyncio
async def test_unavailable_worker_with_unresolved_recovery_notifies_parent(delegation, driven):
    delegation.execute(
        "UPDATE threads SET lifecycle_state='archived', archived_reason='user' WHERE id='worker'"
    )
    delegation.commit()

    recovered = await _restart()

    registration = delegation.execute(
        "SELECT status FROM restart_wake_registrations WHERE turn_id='turn-1'"
    ).fetchone()
    assert registration[0] == 'unresolved'
    assert recovered.registered_recovery_turns == ()
    assert [str(row['id']).split(':')[1] for row in wakes(delegation)] == ['child_turn_errored']
    assert 'parent' in driven


@pytest.mark.asyncio
async def test_restart_ended_turn_without_delegation_updates_liveness_only(solo, driven):
    from automation import plan_liveness

    assert plan_liveness.wake_for("solo", solo) is None

    recovered = await _restart()

    assert recovered.ended_turns == (("solo", "turn-1"),)
    assert plan_liveness.wake_for("solo", solo) is not None
    assert wakes(solo, "parent") == []
    assert "parent" not in driven


@pytest.mark.asyncio
async def test_current_epoch_turn_is_not_recorded(current_epoch, driven):
    recovered = await _restart()

    assert recovered.ended_turns == ()
    assert _turn(current_epoch, "turn-1")[0] == "running"
    assert wakes(current_epoch) == []
    assert driven == []
