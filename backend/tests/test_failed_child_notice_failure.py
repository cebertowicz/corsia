"""A failure in the child notice cannot replace the outcome it reports."""
from types import SimpleNamespace

import pytest
from loguru import logger

from tests.test_restart_recovery_owner_wake import seeded  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("site", ["prepare", "resolve", "native", "plan"])
async def test_notice_error_preserves_failed_admission(seeded, monkeypatch, site):
    from infra import failed_child_admission, thread_execution, unavailable_model_recovery
    from infra.thread_driver import admit_input
    from infra.turn_admission_driver import drive_turn_admission
    from plans import service
    from ws.turn_helpers import settle_preadmitted_failure

    original = ValueError("original admission failure")
    logs = []
    sink = logger.add(logs.append, format="{message}")

    async def broken_notice(*_args, **_kwargs):
        raise RuntimeError("notice broke")

    async def refuse(*_args, **_kwargs):
        raise original

    async def nothing(*_args, **_kwargs):
        return None

    monkeypatch.setattr(failed_child_admission, "notify_failed_child", broken_notice)
    monkeypatch.setattr(thread_execution, "_prepare_batch", refuse)
    monkeypatch.setattr(unavailable_model_recovery, "resolve_or_hold", refuse)
    monkeypatch.setattr("infra.turn_admission_driver.broadcast_message_rows", nothing)
    monkeypatch.setattr("thread.model_pending.drive_pending_model_switch", nothing)
    if site == "plan":
        from plans import public

        def plan_refusal(*_args, **_kwargs):
            raise service.PlanError("original plan failure")

        monkeypatch.setattr(public, "snapshot_after_admission", plan_refusal)
    admission = admit_input("worker", role="user", content="work", intent="apply_now",
                            message_id="input", turn_id="turn", boot_epoch="boot",
                            admitted_at="t", db=seeded)
    seeded.commit()
    try:
        if site == "prepare":
            row = dict(seeded.execute("SELECT * FROM threads WHERE id='worker'").fetchone())
            with pytest.raises(ValueError) as caught:
                await thread_execution.execute_claimed_batch(admission.batch, thread_row=row, target=object())
            assert caught.value is original
        elif site == "resolve":
            with pytest.raises(ValueError) as caught:
                await thread_execution.drive_claimed_batch(admission.batch)
            assert caught.value is original
        elif site == "native":
            request = SimpleNamespace(thread_id="worker", settle_delivery_terminal=nothing,
                                      provider_acceptance=None, start_ack=None)
            assert await settle_preadmitted_failure(request, original, admission.batch.identity) is None
        else:
            assert await drive_turn_admission(admission.batch) is None
        row = seeded.execute("SELECT delivery_state FROM messages WHERE id='input'").fetchone()
        assert row[0] == "failed"
        if site != "plan":
            assert seeded.execute("SELECT status FROM active_turns WHERE id='turn'").fetchone()[0] == "error"
        else:
            assert seeded.execute("SELECT 1 FROM active_turns WHERE id='turn'").fetchone() is None
        assert any("Failed child admission notice: thread_id=worker turn_id=" in str(line) for line in logs)
    finally:
        logger.remove(sink)
