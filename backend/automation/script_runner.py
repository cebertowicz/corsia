"""The model-free phase that runs due script schedules.

It is a System phase of the continuation sweep, not a trigger source: a script
run never becomes a ``TriggerRequest`` and never reaches ``deliver_to_thread``,
because admission is shaped around a model Turn and a script run has none.

Each sweep this phase (1) marks any run the row says is in flight but this
process no longer holds as interrupted, and (2) claims due runs up to the
concurrency cap. A claim moves the row to its next slot before the run starts,
so a restart or a slow run never replays and a missed period never piles up.
The runs themselves are tasks, so a 5-minute script never holds the sweep.
A run that ends wakes the sweep, so the slot it frees is filled then, not at the
next interval. Runs ``run_script`` event rules queued share the same cap, after due ones,
take the same per-script claim, so one run of a script is in flight at a time,
and settle the same way (``automation.script_rule_runs``).
"""

from __future__ import annotations

import asyncio
import dataclasses
import sqlite3
import uuid
from functools import partial
from pathlib import Path

from loguru import logger

from automation import script_blanking, script_event_lines, script_items, script_rule_runs, script_tree, step_script_runs
from automation import script_schedules as store
from automation.schedules import Schedule, get
from automation.script_readings import (
    ITEMS_WITHHELD,
    RunReport,
    Signal,
    build_report,
    emit_report,
    hash_mismatch_report,
    items_unavailable_report,
)
from automation.script_sandbox import (
    STDERR_CAP_BYTES, STDOUT_CAP_BYTES, ScriptRun, ScriptSandboxError, run_script,
)
from host_access.processes import ProcessOwnerError
from infra import sweep_wake
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db_unless_owned, run_off_db
from infra.measure_registry import REGISTRY
from infra.queries import get_thread, thread_gone_for_good, thread_unavailable_reason

#: Runs in flight at once. Set from the sandbox-startup probe on the owner's Mac.
SCRIPT_RUN_CAP = 2
WORKSPACE_SCOPE = "__workspace__"
#: The kind a run whose owning agent is gone is reported and set aside under.
OWNER_GONE_EVENT = "script.owner_gone"


class _StoppedByShutdown(Exception):
    """CORSIA's own shutdown stopped the script: the run has no result and is not settled."""


_in_flight: dict[str, asyncio.Task] = {}
#: The script schedule each in-flight rule run holds the claim of, by its key.
_holds: dict[str, str] = {}


def _forget(key: str, _task: asyncio.Task) -> None:
    _in_flight.pop(key, None)
    _holds.pop(key, None)


def _start(key: str, run, holds: str | None = None) -> None:
    task = asyncio.create_task(run)
    _in_flight[key] = task
    if holds is not None:
        _holds[key] = holds
    task.add_done_callback(partial(_forget, key))
    # The slot is free once the run is forgotten: wake the sweep, the one caller that fills it.
    task.add_done_callback(lambda _task: sweep_wake.sweep_soon())


def _live() -> set[str]:
    """The keys of the runs this process holds, and every script schedule whose claim they hold."""
    return {*_in_flight, *(_holds[key] for key in _in_flight if key in _holds)}


async def drive(now: str, *, db=None) -> int:
    """Recover interrupted runs and start due ones, then queued rule runs; return how many started."""
    for key, task in tuple(_in_flight.items()):
        if task.done():
            _forget(key, task)
    capacity = SCRIPT_RUN_CAP - len(_in_flight)
    claims = await run_in_db_unless_owned(
        db, claim_due, now, capacity, _live(), db,
    )
    for schedule in claims:
        _start(schedule.id, run_claimed(schedule, now))
    rule_claims = await run_in_db_unless_owned(
        db, script_rule_runs.claim, now, SCRIPT_RUN_CAP - len(_in_flight), _live(), db,
    )
    for schedule, rule_run in rule_claims:
        _start(rule_run.key, run_claimed(schedule, now, rule_run=rule_run), holds=schedule.id)
    step_claims = await run_in_db_unless_owned(
        db, step_script_runs.claim, now, SCRIPT_RUN_CAP - len(_in_flight), _live(), db,
    )
    for schedule, step_run in step_claims:
        _start(step_run.key, run_claimed(schedule, now, step_run=step_run), holds=schedule.id)
    return len(claims) + len(rule_claims) + len(step_claims)


def claim_due(now: str, capacity: int, live_ids: set[str], db) -> list[Schedule]:
    """Claim up to ``capacity`` due runs whose owner can take them."""
    from plans.public import thread_paused_since

    claimed: list[Schedule] = []
    with write_transaction(db, scope="script_runner_claim") as connection:
        _recover_interrupted(connection, live_ids, now)
        if capacity <= 0:
            return claimed
        for schedule in store.due_scripts(now, db=connection):
            if len(claimed) >= capacity:
                break
            if not _owner_available(connection, schedule, now):
                continue
            if thread_paused_since(connection, schedule.thread_id) is not None:
                continue  # held: it runs on the first sweep after the pause lifts
            if store.claim(schedule, now, db=connection):
                claimed.append(schedule)
    return claimed


def _recover_interrupted(connection, live_ids: set[str], now: str) -> None:
    for schedule_id in store.in_flight_ids(db=connection):
        if schedule_id not in live_ids:
            store.finish_run(
                schedule_id, ran_at=now, status="interrupted",
                error="the backend restarted during this run; it is not replayed",
                db=connection,
            )


def _owner_available(connection, schedule: Schedule, now: str) -> bool:
    """Hold unavailable owners; cancel and report only when they are gone for good."""
    row = get_thread(schedule.thread_id, db=connection)
    if thread_unavailable_reason(row) is None:
        return True
    if thread_gone_for_good(row):
        store.cancel_for_missing_owner(schedule.id, now=now, db=connection)
        _report_owner_gone(connection, schedule, row)
    return False


def _report_owner_gone(connection, schedule: Schedule, row) -> None:
    """Tell the nearest live parent; with none, park it for the workspace health sink."""
    from events import dead_letter
    from events.delivery import enqueue_event_wake
    from events.health_sink import is_health_sink, resolve_live_health_owner

    chain = [row["parent_thread_id"], row["spawned_by"]] if row is not None else []
    sink = resolve_live_health_owner(chain, db=connection)
    summary = (
        f"Script schedule {schedule.id} was cancelled because its owner "
        f"{schedule.thread_id} is no longer available."
    )
    details = {"schedule_id": schedule.id, "owner": schedule.thread_id}
    if not is_health_sink(sink):
        try:
            enqueue_event_wake(
                sink, OWNER_GONE_EVENT, summary, details,
                message_id=str(uuid.uuid5(
                    uuid.NAMESPACE_URL, f"corsia-script-owner-gone:{schedule.id}",
                )),
                db=connection,
            )
            return
        except ValueError:
            pass
    dead_letter.park(
        OWNER_GONE_EVENT, {**details, "summary": summary},
        "owner_inactive", schedule.id, db=connection, code_named=True,
    )


def finished_at() -> str:
    """The time a run is recorded as having finished: when it settled, not when it began."""
    return store.utc_now()


async def run_claimed(
    schedule: Schedule, started_at: str, *, db=None,
    rule_run: script_rule_runs.RuleRun | None = None,
    step_run: step_script_runs.StepRun | None = None,
) -> None:
    """Run one claimed schedule, or one rule run of it, to a settled report. Never raises into the loop.

    ``started_at`` is the sweep time that claimed the slot; the row records the
    finish time, so ``last_run_at`` and the hourly note gate are real clocks.
    """
    try:
        report = (await _execute(schedule, rule_run, step_run=step_run) if step_run is not None
                  else await _execute(schedule, rule_run))
    except asyncio.CancelledError:
        raise
    except _StoppedByShutdown:
        # A stopped script is not a failed one. Its rows stay as they are, and the next sweep
        # ends them as it ends any run the backend lost: a rule's owner is told which item.
        logger.warning("script schedule {} was stopped by shutdown; its run is left for recovery", schedule.id)
        return
    except Exception as exc:  # noqa: BLE001 - a run's failure is its report
        # The log gets the type only; the report keeps the text with every saved value hidden.
        logger.error("script schedule {} failed unexpectedly: {}", schedule.id, type(exc).__name__)
        approved = ((schedule.payload or {}).get("authentication") or {}).get("state") == "approved"
        report = await _blanked_error(schedule, f"the runner failed: {exc}", approved)
    report = await _stamped(schedule, report)
    report = await script_event_lines.admit_events(
        schedule, report, rule_run.trace if rule_run else (), rule_run.decision_id if rule_run else None,
        started_by=rule_run.started_by if rule_run else None,
    )
    try:
        woken = await run_in_db_unless_owned(
            db, settle, schedule, report, finished_at(), db, rule_run=rule_run, step_run=step_run,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("script schedule {} could not record its run", schedule.id)
        await run_in_db_unless_owned(
            db, _record_settle_failure, schedule.id, str(exc), finished_at(), db,
            rule_run=rule_run,
        )
        return
    if woken:
        await _drive_owner(schedule.thread_id)


async def _stamped(schedule: Schedule, report: RunReport) -> RunReport:
    """Resolve the workflow stamp before settling, off the database pool (it reads Git).

    The owner rule is read live; a failure to resolve records the rows unversioned.
    """
    workflow = (schedule.payload or {}).get("workflow")
    if not workflow or not (report.measures or report.events):
        return report

    def resolve():
        from tools.workflow_owners import workflow_stamp

        db = get_db()
        try:
            return workflow_stamp(schedule.thread_id, str(workflow), db)
        finally:
            db.close()

    try:
        stamp = await run_off_db(resolve)
    except (OSError, RuntimeError, ValueError, sqlite3.Error):  # unresolved: unversioned, never a failed run
        logger.exception("script schedule {} could not resolve workflow {}", schedule.id, workflow)
        stamp = None
    return dataclasses.replace(report, workflow_stamp=stamp)


def _record_settle_failure(
    schedule_id: str, cause: str, now: str, db, *, rule_run: script_rule_runs.RuleRun | None = None,
) -> None:
    """Clear a failed settlement claim without misreporting a restart."""
    from events import rule_runs

    with write_transaction(db, scope="script_runner_settle_failure") as connection:
        store.finish_run(
            schedule_id,
            ran_at=now,
            status="error",
            error=f"could not record script run: {cause}",
            db=connection,
        )
        if rule_run is not None:
            rule_runs.finish(connection, rule_run.decision_id, failed=f"could not record the run: {cause}")


def _error_report(schedule: Schedule, message: str) -> RunReport:
    name = (schedule.script_path or "script").rsplit("/", 1)[-1]
    return RunReport(
        "error", [],
        [Signal("error", None, f'Script "{name}": {message}', {"message": message})],
        error=message,
    )


async def _execute(schedule: Schedule, rule_run: script_rule_runs.RuleRun | None = None, *,
                   step_run: step_script_runs.StepRun | None = None) -> RunReport:
    path = Path(schedule.script_path or "")
    try:
        current = await asyncio.to_thread(store.file_sha256, path)
    except OSError:
        return hash_mismatch_report(schedule)
    if current != schedule.script_sha256:
        return hash_mismatch_report(schedule)
    authentication = (schedule.payload or {}).get("authentication") or {}
    approved = authentication.get("state") == "approved"
    items: script_items.RunItems | None = None
    if approved:
        if not authentication.get("tree_sha256"):
            return hash_mismatch_report(schedule, folder=(
                "its approval covers only the script file, not the other files in its folder"))
        try:
            tree = await asyncio.to_thread(script_tree.read_tree, path)
        except ValueError as exc:
            return hash_mismatch_report(schedule, folder=str(exc))
        if script_tree.tree_sha256(tree) != authentication.get("tree_sha256"):
            return hash_mismatch_report(schedule, folder=(
                "a file in it changed, appeared or went away; a script that writes into its own "
                "folder does this too, so keep what it writes elsewhere"))
        try:
            items = await run_off_db(script_items.for_run, schedule.thread_id, schedule.id, authentication,
                                     rule_run.rule_id if rule_run else None)
        except script_items.ItemsUnavailable:
            return items_unavailable_report(schedule)
    project = None if schedule.scope_id == WORKSPACE_SCOPE else schedule.scope_id
    run_id = step_run.run_id if step_run is not None else uuid.uuid4().hex
    try:
        stdin, repository = (await run_off_db(script_rule_runs.execution_input, schedule, rule_run)
                             if rule_run else (None, None))
        run = await run_script(
            schedule.thread_id, project, path,
            run_id=run_id, timeout_seconds=int(schedule.timeout_seconds or 0),
            **({"authenticated": True, "saved_items": items} if approved else {}),
            **({"stdin": stdin, "trace": rule_run.trace, "rule_id": rule_run.rule_id,
                "github_repo": repository} if rule_run is not None else {}),
            **({"stdin": step_run.stdin} if step_run is not None else {}),
        )
    except (ScriptSandboxError, ProcessOwnerError) as exc:
        return dataclasses.replace(await _blanked_error(schedule, f"could not start: {exc}", approved),
                                   step_cause=f"script_refused:{schedule.id}")
    if run.stopped_by_shutdown:
        raise _StoppedByShutdown
    if approved:
        try:
            values = await run_off_db(script_blanking.saved_values)
        except script_blanking.Unchecked:
            return _error_report(schedule, "its output was withheld: CORSIA couldn't check it for saved values")
        run = await asyncio.to_thread(_hidden, run, values)
    return dataclasses.replace(build_report(schedule, run, run_id=run_id, step_run=step_run is not None),
                               github_locked=run.github_locked,
                               withheld=ITEMS_WITHHELD if items is not None and items.withheld else None)


def _hidden(run: ScriptRun, values: frozenset[str]) -> ScriptRun:
    """An approved run's output with every saved value hidden; a stream its cap cut short first loses any
    part of a value at its end. Whether stdout ran past its cap is read before hiding shrinks it."""
    over = len(run.stdout) > STDOUT_CAP_BYTES
    stdout = script_blanking.cut(run.stdout, values) if over else run.stdout
    stderr = script_blanking.cut(run.stderr, values) if len(run.stderr) >= STDERR_CAP_BYTES else run.stderr
    return dataclasses.replace(run, over_cap_raw=over, stdout=script_blanking.data(stdout, values),
                               stderr=script_blanking.data(stderr, values))


async def _blanked_error(schedule: Schedule, message: str, approved: bool) -> RunReport:
    """An approved run's failure, with every saved value hidden from its text."""
    if approved:
        try:
            message = script_blanking.text(message, await run_off_db(script_blanking.saved_values))
        except script_blanking.Unchecked:
            message = message.split(":", 1)[0] + ", and CORSIA couldn't check why for saved values"
    return _error_report(schedule, message)


def settle(
    schedule: Schedule, report: RunReport, now: str, db, *,
    rule_run: script_rule_runs.RuleRun | None = None,
    step_run: step_script_runs.StepRun | None = None,
) -> bool:
    """Record one finished run on its row, and a rule run on its decision; True if it woke the owner."""
    from events import rule_runs

    REGISTRY.ensure_loaded(db if db is not None else get_db())  # the first load reads outside the transaction
    with write_transaction(db, scope="script_runner_settle") as connection:
        if step_run is not None and connection.execute(
            "SELECT 1 FROM step_script_runs WHERE run_id = ?", (step_run.run_id,),
        ).fetchone() is None:
            return False
        if rule_run is not None:
            # A breach is a reading the script ran and reported, not a failed run.
            failed = None if report.status in ("ok", "breach") else (report.error or report.status)
            # The missing login can explain a failure; on a run that worked it is noise.
            note = "; ".join(part for part in (report.github_locked, report.withheld) if part)
            rule_runs.finish(connection, rule_run.decision_id, failed=failed,
                             note=note if failed and note else None)
        try:
            current = get(schedule.id, db=connection)
        except KeyError:
            current = None
        woken = False
        cause = report.step_cause
        if cause is None and report.status == "hash_mismatch":
            cause = f"script_changed:{schedule.id}"
        elif cause is None and report.status == "timeout":
            cause = "timed_out"
        elif cause is None and report.status == "error":
            cause = report.error or "crashed"  # the run's own reason; only a non-zero exit is a crash
        elif cause is None and report.verdict is None:
            cause = report.verdict_problem or "no_verdict"
        package_wide = bool(cause and cause.startswith(("script_changed:", "script_refused:")))
        if current is not None and current.state == "cancelled":
            store.finish_run(schedule.id, ran_at=now, status="cancelled", db=connection)
        elif current is not None:
            if report.status == "hash_mismatch":
                store.stop_runs(
                    schedule.id, status="hash_mismatch",
                    error=report.error or "changed on disk", now=now, db=connection,
                )
            woken = emit_report(connection, current, report, now=now,
                                rule_run=rule_run is not None or step_run is not None,
                                suppress_wakes=step_run is not None and not package_wide)
        if step_run is not None:
            step_script_runs.end(
                connection, step_run.run_id, verdict=report.verdict if cause is None else None, cause=cause,
                package_wide=package_wide)
        return woken


async def _drive_owner(thread_id: str) -> None:
    from infra.admission_fence import is_fenced
    from infra.thread_execution import drive_thread

    if not is_fenced(thread_id):
        await drive_thread(thread_id)
