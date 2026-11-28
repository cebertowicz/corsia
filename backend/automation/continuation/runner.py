"""Single durable delivery and settlement loop for continuation triggers."""

from __future__ import annotations

from operator import attrgetter
from typing import Protocol

from loguru import logger

from automation.continuation import execution, helper, state, triggers
from automation.continuation.sources.activity_ranking import ActivityRankingSource
from automation.continuation.sources.feedback_batches import FeedbackBatchSource
from automation.continuation.sources.harvest import HarvestSource
from automation.continuation.sources.later_review import LaterReviewSource
from automation.continuation.sources.liveness import LivenessSource
from automation.continuation.sources.owed_verdict import OwedVerdictSource
from automation.continuation.sources.schedules import ScheduleSource
from automation.continuation.sources.silent_child import SilentChildSource
from automation.continuation.sources.watch_expiry import WatchExpirySource
from automation.continuation.sources.watchdog import WatchdogSource
from infra.database import TransactionOwnershipError, get_db, write_transaction
from infra.db_async import run_in_db, run_in_db_unless_owned
from plans import public


class TriggerSource(Protocol):
    """Source contract shared by every continuation trigger class.

    Three further methods are optional, so they are stated here rather than
    declared as members a source must have. Callers probe for each with
    ``getattr(source, name, None)``, and a source that omits one falls back
    to the runner's shared behavior:

    - ``prepare(now, *, db) -> list[str] | None``: own preparation before
      collection; ``db=None`` declares standalone ownership. Returns the
      threads its committed writes gave a plan wake, if any; the runner
      starts their Turns once preparation has committed.
    - ``async deliver(thread_id, event, summary, details) -> bool``:
      source-owned delivery, overriding the runner's shared deliver.
    - ``delivery_recorded(trigger, *, db) -> bool``: whether a
      crash-interrupted delivery already landed.
    """

    kind: str

    def due(self, now: str, *, db) -> list[triggers.TriggerRequest]: ...

    def settle(
        self,
        trigger: triggers.Trigger,
        outcome: str,
        reason: str,
        *,
        db,
    ) -> tuple[str, str, dict] | None: ...


def default_sources() -> list[TriggerSource]:
    """Return the one source set admitted by the continuation runner."""

    return [
        LivenessSource(),
        WatchdogSource(),
        WatchExpirySource(),
        FeedbackBatchSource(),
        ActivityRankingSource(),
        ScheduleSource(),
        HarvestSource(),
        SilentChildSource(),
        OwedVerdictSource(),
        LaterReviewSource(),
    ]


def _prepare_one(now: str, source: TriggerSource, db, apply=None) -> list[str]:
    """Run one source's prepare (or apply a helper's read of it), never failing the sweep."""
    shared_db = db if db is not None else get_db()
    was_clean = not shared_db.in_transaction
    try:
        # prepare and prepare_apply are optional source hooks, not on TriggerSource.
        if apply is not None:
            return list(getattr(source, "prepare_apply")(now, apply, db=db) or ())
        return list(getattr(source, "prepare")(now, db=db) or ())
    except Exception:
        logger.exception(
            "continuation {} source prepare failed", source.kind,
        )
        if was_clean and shared_db.in_transaction:
            shared_db.rollback()
        return []


def _prepare(now: str, sources: list[TriggerSource], db) -> list[str]:
    """Run optional source-owned writes before collection opens a transaction.

    Returns the threads those writes gave a plan wake, for the sweep to drive.
    """
    woken: list[str] = []
    for source in sources:
        if callable(getattr(source, "prepare", None)):
            woken.extend(_prepare_one(now, source, db))
    return woken


def _due_requests(now: str, sources: list[TriggerSource], db):
    """Read every source's due requests, outside any transaction."""
    read_db = db if db is not None else get_db()
    requests: list[tuple[triggers.TriggerRequest, TriggerSource]] = []
    for source in sources:
        was_clean = not read_db.in_transaction
        try:
            requests.extend(
                (request, source) for request in source.due(now, db=read_db)
            )
        except Exception:
            logger.exception("continuation {} source due failed", source.kind)
            if was_clean and read_db.in_transaction:
                read_db.rollback()
    return requests


def _enqueue(now: str, requests, db, startup_jitter_seconds: int):
    """Atomically enqueue collected requests as durable triggers."""
    rows = []
    with write_transaction(db, scope="continuation_collect") as connection:
        for request, source in requests:
            request = state.with_startup_jitter(
                request,
                now,
                startup_jitter_seconds,
            )
            trigger, _created = triggers.enqueue(request, db=connection, now=now)
            rows.append((trigger, request, source))
    return rows


def _collect(
    now: str,
    sources: list[TriggerSource],
    db,
    startup_jitter_seconds: int,
):
    """Derive source requests before atomically enqueueing their triggers."""
    return _enqueue(
        now, _due_requests(now, sources, db), db, startup_jitter_seconds,
    )


class _HelperReads:
    """Run the moved reads in a pool helper; after one failure, the server reads.

    The helper only reads, so a step it could not answer is redone in the server
    with no duplicate effect. The fallback is logged once per sweep.
    """

    def __init__(self) -> None:
        self.failed: str | None = None

    def _fall_back(self, step: str, error: helper.HelperUnavailable) -> None:
        self.failed = str(error)
        logger.warning(
            "continuation {} read ran in the server, not a helper: {}", step, error,
        )

    async def prepare(self, now: str, sources: list[TriggerSource]) -> list[str]:
        woken: list[str] = []
        for source in sources:
            if not callable(getattr(source, "prepare", None)):
                continue
            if self.failed is None and source.kind in helper.PREPARE_KINDS:
                try:
                    value, error = await helper.prepare_read(source.kind, now)
                except helper.HelperUnavailable as exc:
                    self._fall_back("prepare", exc)
                else:
                    if error is not None:
                        logger.error(
                            "continuation {} source prepare failed\n{}", source.kind, error,
                        )
                        continue
                    woken.extend(await run_in_db(_prepare_one, now, source, None, value))
                    continue
            woken.extend(await run_in_db(_prepare_one, now, source, None))
        return woken

    async def collect(self, now: str, sources: list[TriggerSource], startup_jitter_seconds: int):
        moved = [s.kind for s in sources if s.kind in helper.DUE_KINDS]
        by_kind: dict = {}
        if self.failed is None and moved:
            try:
                by_kind = await helper.due(moved, now)
            except helper.HelperUnavailable as exc:
                self._fall_back("due", exc)
        local = [s for s in sources if s.kind not in by_kind]
        local_requests = await run_in_db(_due_requests, now, local, None) if local else []
        requests: list[tuple[triggers.TriggerRequest, TriggerSource]] = []
        for source in sources:
            if source.kind not in by_kind:
                requests.extend(r for r in local_requests if r[1] is source)
            elif isinstance(by_kind[source.kind], str):
                logger.error(
                    "continuation {} source due failed\n{}", source.kind, by_kind[source.kind],
                )
            else:
                requests.extend((request, source) for request in by_kind[source.kind])
        return await run_in_db(_enqueue, now, requests, None, startup_jitter_seconds)


def _settle_terminal(rows, *, db, now: str, results) -> None:
    for trigger, request, source in rows:
        terminal = (
            request.outcome is not None
            or trigger.state in triggers.TERMINAL_STATES
        )
        if terminal:
            execution.settle_without_delivery(
                trigger,
                request,
                source,
                db=db,
                now=now,
                results=results,
            )


def _due_batch(rows, now: str):
    return [
        trigger
        for trigger, request, _source in rows
        if request.outcome is None
        and trigger.state in {"pending", "deferred"}
        and (trigger.next_attempt_at is None or trigger.next_attempt_at <= now)
    ]


async def _run_batch(batch, by_id, *, db, now_dt, deliver, results) -> None:
    """Deliver every due trigger, oldest first.

    A busy owner is not a reason to wait: ``deliver`` queues the wake in the
    owner's FIFO, which drains at the Turn's next boundary, and the claim
    re-checks the source first (``validity.is_claimable``).
    """
    for trigger in sorted(batch, key=attrgetter("created_at", "id")):
        request, source = by_id[trigger.id]
        await execution.deliver_one(
            trigger,
            request,
            source,
            deliver,
            db=db,
            now=now_dt.isoformat(),
            results=results,
        )


async def _drive_scripts(now_iso: str, db) -> None:
    """System phase: start due model-free script runs, never failing the sweep."""
    from automation import script_runner, worker_runner
    from events.worker_starts import any_open

    try:
        await script_runner.drive(now_iso, db=db)
        # Rule-started workers: new starts, and a restart's or a missed turn end's leftovers.
        if await run_in_db_unless_owned(db, any_open, db):
            worker_runner.poke()
    except Exception:  # noqa: BLE001 - liveness must outlive a script fault
        logger.exception("continuation script phase failed")


async def sweep(
    now_iso: str,
    *,
    db=None,
    sources: list[TriggerSource] | None = None,
    deliver=None,
    startup_jitter_seconds: int = 0,
) -> dict[str, list[str]]:
    """Collect and deliver due triggers without carrying a transaction across awaits."""

    if db is not None and db.in_transaction:
        raise TransactionOwnershipError("continuation sweep requires a clean caller connection")
    if deliver is None:
        from events.delivery import deliver_to_thread

        deliver = deliver_to_thread
    # Only the runner's own sweep (default sources, pooled connection) uses a
    # helper; an injected source or connection is the caller's to run here.
    reads = (
        _HelperReads()
        if sources is None and db is None and helper.available()
        else None
    )
    active_sources = sources or default_sources()
    results: dict[str, list[str]] = {
        key: []
        for key in ("woken", "stalled", "cancelled", "errored", "skipped")
    }
    from infra.connection_limit_drive import drive_limit_releases

    # System phase, not a trigger source: release every stored account limit
    # whose reset has passed. It also recovers any release across a restart.
    await drive_limit_releases(state.parse_iso(now_iso))
    await _drive_scripts(now_iso, db)
    if reads is not None:
        await public.drive_threads(await reads.prepare(now_iso, active_sources))
        rows = await reads.collect(now_iso, active_sources, startup_jitter_seconds)
    else:
        await public.drive_threads(
            await run_in_db_unless_owned(db, _prepare, now_iso, active_sources, db),
        )
        rows = await run_in_db_unless_owned(
            db, _collect, now_iso, active_sources, db, startup_jitter_seconds,
        )
    await run_in_db_unless_owned(
        db, _settle_terminal, rows, db=db, now=now_iso, results=results,
    )
    by_id = {
        trigger.id: (request, source)
        for trigger, request, source in rows
    }
    await _run_batch(
        _due_batch(rows, now_iso),
        by_id,
        db=db,
        now_dt=state.parse_iso(now_iso),
        deliver=deliver,
        results=results,
    )
    return results


# The cadence entry point lives in automation.continuation.loop.
