"""One startup recovery pass for Turns, FIFO inputs, and restart ingress."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import replace
from functools import partial

from infra.db_async import run_in_db
from infra.time import utc_now_iso


def close_out_prior_self_restart() -> None:
    """Adopt the durable restart operation being completed by this process."""
    from automation.self_restart import adopt_for_resume, clear_stale_in_flight
    from infra.restart_authorization import serving_head_sha
    from loguru import logger

    cleared = clear_stale_in_flight(serving_head_sha() or None)
    if cleared:
        logger.info("self-restart: superseded {} stale request(s)", cleared)
    operation_id = adopt_for_resume()
    if operation_id:
        logger.info("self-restart: adopted operation {}", operation_id)


async def _replay_held_webhooks() -> None:
    from automation.restart_webhooks import replay_held_webhooks

    outcome = await replay_held_webhooks()
    retryable = outcome.get("retryable") or []
    if retryable:
        raise RuntimeError(
            f"restart retained {len(retryable)} retryable webhook(s)"
        )


def _complete_restart_operation() -> tuple[tuple[str, ...], str | None]:
    """Release after recovery claims FIFO heads, retaining confirmation without a hold.

    Returns the idle threads whose input waited out the hold, then the Update that failed, if one did.
    """
    from automation import restart, self_restart
    from automation.update_verification import version_failure
    from infra import platform_paths

    operation = self_restart.in_flight_request()
    if operation is None:
        return (), None
    operation_id = str(operation["id"])
    target, code, detail = "complete", None, None
    if operation.get("kind") == "update" and platform_paths.app_bundle_root() is not None:
        if operation.get("phase") == "verifying":
            # A new process inherited confirmation the prior shell never finished.
            code, evidence = version_failure(operation)
            code = code or "version_unverified"
            evidence.setdefault("reason", "confirmation_interrupted")
            target, detail = "failed", json.dumps(evidence)
        else:
            # Even a broken stamp cannot strand ingress or claim success. The
            # shell receives the terminal verdict before it attempts rollback.
            target = "verifying"
    waited = restart._release_restart_control(
        operation_id, "The Update's final check did not finish." if code else "",
        False, code, detail, target=target if target != "failed" else None,
    )
    if waited is None:
        raise RuntimeError("restart operation could not release ingress")
    return waited, operation_id if code else None


async def run_startup_reconcile(logger) -> tuple[object, tuple[str, ...], str | None]:
    """Time and report the pre-bind reconcile phase."""
    phase_started = time.monotonic()
    logger.info("startup phase: restart continuity reconcile started")
    reconciled = await reconcile_startup_continuity(logger)
    logger.info(
        "startup phase: restart continuity reconcile complete in {:.1f}s",
        time.monotonic() - phase_started,
    )
    return reconciled


def _remove_terminal_lifecycle_results(logger) -> None:
    """Remove prior lifecycle results only after their operations are terminal."""
    import re
    from automation.self_restart import TERMINAL_STATUSES, operation_by_id
    from infra.config import STATE_LOGS_DIR

    for path in STATE_LOGS_DIR.glob("lifecycle-*.result"):
        match = re.fullmatch(r"lifecycle-([0-9a-f]{32})\.result", path.name)
        if not match:
            continue
        operation = operation_by_id(match.group(1))
        if operation and operation["status"] in TERMINAL_STATUSES:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.exception("could not remove terminal lifecycle result {}", path.name)


async def _join_person_comment_recovery(recovery, logger, cancelled: bool) -> None:
    """Join the recovery pass without letting it delay, fail or outlive the drive.

    A cancellation arriving here while the drive waits reaches ``recovery``
    directly, because awaiting a task forwards its owner's cancellation to it.
    A cancellation that arrived earlier, while the drive's own work was still
    running, is forwarded here instead: the drive never waits out a stalled pass
    it has already been told to stop, and never reports a cancelled drive as
    finished. Recovery's own failure is reported, never raised: it belongs to no
    other startup work.
    """
    if cancelled:
        recovery.cancel()
    try:
        await recovery
    except asyncio.CancelledError:
        recovery.cancel()
        await asyncio.gather(recovery, return_exceptions=True)
        raise
    except Exception:
        logger.exception("startup phase: person comment recovery failed")


async def run_startup_drive(harness_task, recovered, wakes, rolled_back_operation, logger) -> None:
    """Time and report the lifecycle-owned post-bind drive phase.

    An Update this startup left ``verifying`` is settled here too, when its
    shell never confirms; the drive failing does not stop that settlement.

    The marker-gated person-comment recovery pass starts here as well, since it
    is post-bind work that must not gate readiness. It is joined only after this
    phase has reported its own outcome, so neither a failure nor a hang of
    recovery touches the work above; the drive stays alive as its owner so
    shutdown still cancels and joins it.
    """
    from automation.update_verification import settle_unconfirmed_update
    from plans import public as plans

    async def drive() -> None:
        await harness_task
        if rolled_back_operation is not None:
            from automation.update_failure_notice import tell_conductor_detached

            tell_conductor_detached(rolled_back_operation)
        await drive_startup_continuity(recovered, wakes, logger)

    phase_started = time.monotonic()
    logger.info("startup phase: restart continuity drive started")
    recovery = asyncio.create_task(plans.recover_person_comments())
    cancelled = False
    try:
        outcomes = await asyncio.gather(drive(), settle_unconfirmed_update(logger), return_exceptions=True)
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                raise outcome
        # After the outcomes, so a cleanup failure cannot hide a recovery failure.
        await run_in_db(_remove_terminal_lifecycle_results, logger)
    except asyncio.CancelledError:
        logger.warning("startup phase: restart continuity drive cancelled")
        cancelled = True
        raise
    except (Exception, BaseExceptionGroup) as exc:
        logger.error(
            "startup phase: restart continuity drive failed after {:.1f}s: {}",
            time.monotonic() - phase_started,
            exc,
        )
        raise
    else:
        logger.info(
            "startup phase: restart continuity drive complete in {:.1f}s",
            time.monotonic() - phase_started,
        )
    finally:
        await _join_person_comment_recovery(recovery, logger, cancelled)


async def reconcile_startup_continuity(logger) -> tuple[object, tuple[str, ...], str | None]:
    """Terminalize stale owners durably, before any serving work begins.

    Only database-bound work belongs here. It runs in front of the port bind
    because checkpoint reconciliation and the rest of startup must observe
    crash-orphaned Turns already terminal. Anything that can call a provider,
    reach the network, or fold a large history belongs in
    ``drive_startup_continuity`` instead, where it cannot gate readiness.
    """
    from automation.managed_process_recovery import reconcile_managed_processes
    from core.turn_core import BOOT_EPOCH
    from infra.turn_usage_receipts import reconcile_pending_turn_usage
    from infra.thread_recovery import recover_threads
    from automation.restart_wakes import materialize_pending_registrations
    from doceditor.agent_comment_writes import recover_line

    await run_in_db(close_out_prior_self_restart)
    projected_usage = await run_in_db(reconcile_pending_turn_usage)
    if projected_usage:
        logger.info(
            "startup continuity: projected {} pending Turn usage receipt(s)",
            projected_usage,
        )
    wake_threads = await run_in_db(materialize_pending_registrations)
    process_threads = await run_in_db(reconcile_managed_processes)
    recovered = await run_in_db(
        recover_threads,
        boot_epoch=BOOT_EPOCH,
        recovered_at=utc_now_iso(),
        successor_id=lambda _thread_id: str(uuid.uuid4()),
    )
    # Dead Turns registered during recovery need their notice on this boot too.
    # The earlier pass still puts pre-existing hard-cap notices into the FIFO
    # before dead Turns are settled and their successor inputs are claimed.
    recovered_wake_threads = await run_in_db(materialize_pending_registrations)
    materialized_threads = set(recovered_wake_threads)
    registered_turns = set(recovered.registered_recovery_turns)
    recovered = replace(
        recovered,
        recovered_wake_threads=tuple(recovered_wake_threads),
        registered_recovery_turns=tuple(
            turn_id for thread_id, turn_id in recovered.ended_turns
            if thread_id in materialized_threads and turn_id in registered_turns
        ),
    )
    pending_switches = await run_in_db(_pending_switch_threads)
    writer_line_threads = await run_in_db(recover_line)
    waited, rolled_back_operation = await run_in_db(_complete_restart_operation)
    recovered = await run_in_db(_ask_held_again, recovered, waited, logger)
    return recovered, tuple(dict.fromkeys((
        *wake_threads, *recovered_wake_threads, *process_threads, *pending_switches, *writer_line_threads, *waited,
    ))), rolled_back_operation


def _ask_held_again(recovered, waited: tuple[str, ...], logger):
    """Put recovery's question once more to the agents it held for a usage limit.

    The limit may have lifted while the restart still refused their start, and nothing else would
    start them. It is asked before the sweep that probes a reset limit exists: once that probe has
    started, this rule no longer holds the others back for it.
    """
    from core.turn_core import BOOT_EPOCH
    from infra.thread_input_types import HeldAdmission
    from infra.thread_inputs import start_idle_turn

    def ask(admission):
        if not isinstance(admission, HeldAdmission) or admission.thread_id not in waited:
            return admission
        try:
            return start_idle_turn(
                admission.thread_id, turn_id=str(uuid.uuid4()), boot_epoch=BOOT_EPOCH,
                started_at=utc_now_iso(), hold_expired_limit_at_startup=True,
            ) or admission
        except Exception:  # one agent's failure must not stop the app from starting
            logger.exception("startup continuity: could not ask again for held thread {}", admission.thread_id)
            return admission

    return replace(recovered, batches=tuple(ask(item) for item in recovered.batches))


def _pending_switch_threads() -> tuple[str, ...]:
    """Pending selections without FIFO claims also need the existing startup wake."""
    from infra.database import get_db

    db = get_db()
    try:
        return tuple(str(row[0]) for row in db.execute(
            "SELECT id FROM threads WHERE switch_status IN ('preparing','ready') "
            "AND switch_operation_id IS NOT NULL ORDER BY id",
        ))
    finally:
        db.close()


async def _drive_recovered_item(label, action, logger):
    """Call a recovered item's action, reporting its failure without cancelling its siblings.

    The action is called here rather than built by the caller: a drive cancelled before
    its gather's children start would otherwise leave a coroutine behind unawaited.
    """
    from infra.send_types import SendRejected

    try:
        await action()
    except SendRejected as exc:
        logger.warning("startup continuity: {} was not delivered: {}", label, exc.detail)
    except Exception:
        logger.exception("startup continuity: {} failed", label)
        raise


async def _drive_recovered_settlement(
    item, ended_turn_id: str | None, registered_recovery_turns: tuple[str, ...],
) -> None:
    """Record a recovery-ended Turn's end, then drive its settlement.

    Recovery committed the terminal before the bind, so it bypassed the turn-end
    hook every live terminal runs; this records it exactly once. The hook runs
    first, as the live error path records before its terminal drives, so the
    owner's wake never waits on a successor Turn's admission.
    """
    from core.plan_turn_end import record_turn_end_logged
    from infra.thread_execution import drive_terminal_settlement
    from infra.thread_recovery import RESTART_TURN_ERROR

    if ended_turn_id is not None:
        await record_turn_end_logged(
            item.thread_id, "plan-liveness after a restart-ended Turn failed",
            "parent drive after a restart-ended Turn failed", level="ERROR",
            outcome="error", error=RESTART_TURN_ERROR, turn_id=ended_turn_id,
            registered_recovery_turns=registered_recovery_turns,
        )
    await drive_terminal_settlement(item)


async def drive_startup_continuity(recovered, wake_threads, logger) -> None:
    """Drive independent conversations; their durable claims preserve FIFO order."""
    from infra.thread_execution import drive_thread
    from infra.thread_input_types import FailedInputBatch, HeldAdmission
    from infra.carry_in_drain import request_drain
    from infra.turn_admission_driver import drive_turn_admission
    from infra.turn_usage_receipts import finish_pending_turn_usage

    # Recovery has settled prior-boot Turns, so an open C1 claim is now interrupted work.
    request_drain()
    # Recovery starts these, or holds them for a usage limit.
    # A claim that failed started nothing, so input saved since still needs its start.
    claimed_threads = {
        item.thread_id for item in recovered.batches if not isinstance(item, FailedInputBatch)
    }
    claimed_threads.update(
        item.thread_id for item in recovered.settlements if item.switch_request is not None
        or (item.successor is not None and not isinstance(item.successor, FailedInputBatch))
    )
    # An ordinary start would run a held agent past a reset limit's single probe.
    held_threads = {item.thread_id for item in recovered.batches if isinstance(item, HeldAdmission)}
    own_item = {item.thread_id for item in (*recovered.settlements, *recovered.batches)}
    ended = dict(recovered.ended_turns)  # idx_active_turns_one_active: one per thread
    async def drive_then_wake(thread_id, action):
        # A wake materialized after recovery was absent from the claimed batch.
        # Drive the existing admission first, then deliver the remaining FIFO head.
        await action()
        if thread_id not in held_threads and (thread_id in recovered.recovered_wake_threads or (
            thread_id in wake_threads and thread_id not in claimed_threads
        )):
            await drive_thread(thread_id)

    # Each action is a zero-argument callable, not a coroutine built here: the gather's
    # children cancel before they start when this drive is stopped, and a coroutine
    # nothing ever awaits leaves one "was never awaited" line in the log per action.
    actions = [
        *((f"settlement for {item.thread_id}",
           partial(drive_then_wake, item.thread_id, partial(
               _drive_recovered_settlement, item, ended.get(item.thread_id),
               recovered.registered_recovery_turns)))
          for item in recovered.settlements),
        *((f"Turn admission for {item.thread_id}",
           partial(drive_then_wake, item.thread_id, partial(drive_turn_admission, item)))
          for item in recovered.batches),
        *((f"wake for {thread_id}", partial(drive_thread, thread_id))
          for thread_id in wake_threads if thread_id not in own_item),
        ("held webhooks", _replay_held_webhooks),
        ("pending usage receipts", finish_pending_turn_usage),
    ]
    results = await asyncio.gather(
        *(_drive_recovered_item(label, action, logger) for label, action in actions),
        return_exceptions=True,
    )
    errors = [result for result in results if isinstance(result, BaseException)]
    if errors:
        raise BaseExceptionGroup("startup continuity failures", errors)
    logger.info(
        "startup continuity: settlements={} admissions={} held={}",
        len(recovered.settlements),
        sum(not isinstance(item, HeldAdmission) for item in recovered.batches),
        sum(isinstance(item, HeldAdmission) for item in recovered.batches),
    )
