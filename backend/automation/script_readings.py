"""What a finished script run means: its readings, its signals, and where each goes.

A script prints one JSON object per line, ``{"series": "<key>", "value": <number>}``,
for series it registered. The runner reads that stdout as data, never as
instructions, and owns every write. The script runs in the owner's own shell
sandbox envelope, the one its ``bash`` gets, and receives nothing beyond it.

Routing is deliberately small:

- a reading inside its bounds becomes a passive note for its owner, collapsed
  per series, at most once an hour per schedule;
- a breach, a failed run, a timeout, a run with no reading for a series, or a
  script that changed on disk wakes the owner, once per series per local day;
  later ones the same day go to the passive digest instead.
"""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from loguru import logger

from automation import script_schedules as store
from automation.schedules import Schedule, _parse
from automation.script_lines import LineRefusal, Reading, parse_output
from automation.script_measures import settle_measures
from automation.script_rule_binding import rules_left_behind
from automation.script_sandbox import STDOUT_CAP_BYTES, ScriptRun
from host_access.credential_sanitizer import sanitize_credential_text

NOTE_INTERVAL = timedelta(hours=1)
MAX_PROBLEMS = 3
WORKSPACE_SCOPE = "__workspace__"
_WAKE_NEXT = (
    "Run automation_list to see this schedule's last_status and last_error, fix "
    "the script, and read the next run's status there. A script that changed "
    "on disk stays stopped: cancel it with automation_cancel and register the "
    "new file with automation_schedule."
)
_RULES_NEXT = (
    " Event rules that start this script by its id: {}. If you register the script "
    "again it gets a new id, so they won't start it. Right after you register, create "
    "each rule again with event_rules, giving the new id as script_id (its list shows "
    "each rule's fields), then disable the old one."
)


@dataclass(frozen=True)
class Signal:
    """One condition that wakes the owner."""

    kind: str  # breach | error | timeout | no_data | hash_mismatch
    series: str | None
    summary: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RunReport:
    status: str
    readings: list[Reading]
    signals: list[Signal]
    error: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    measures: list[dict[str, Any]] = field(default_factory=list)
    measure_refusals: list[LineRefusal] = field(default_factory=list)
    measures_over_cap: int = 0
    run_id: str | None = None
    # (workflow_ref, workflow_version) the runner resolved before settling; None when the
    # schedule names no workflow or its owner no longer owns it.
    workflow_stamp: tuple[str, str | None] | None = None
    # (owner, workflow_ref, workflow_version) of the workflow a step's script is kept in: its measure
    # lines are that owner's, not the registrant's. None for any other run, and when no owner in the
    # schedule's scope was found: the lines are then the registrant's.
    step_workflow: tuple[str, str, str | None] | None = None
    # Why the run had no GitHub login (``ScriptRun.github_locked``); a rule run's explain shows it.
    github_locked: str | None = None
    # Why the run got none of the saved items its approval names; a rule run's explain shows it.
    withheld: str | None = None
    verdict: dict[str, str] | None = None
    step_cause: str | None = None
    # Why the step's one verdict line said nothing (``findings_empty``); the run's cause when
    # it is set, so the step's author hears the real reason instead of ``no_verdict``.
    verdict_problem: str = ""


#: A rule run whose rule the approval doesn't name, or whose rule changed since, runs without saved items.
ITEMS_WITHHELD = ("Saved items were withheld from this run: the rule that started it isn't one the person "
                  "approved, or it changed since.")


def classify(series: store.Series, value: float) -> str:
    """``ok``, ``low`` or ``high`` against the registration's own bounds."""
    if series.min is not None and value < series.min:
        return "low"
    if series.max is not None and value > series.max:
        return "high"
    return "ok"


#: How much of a failed script's stderr its error keeps. A display length, unchanged by #4212: with
#: the ``exited with code N: `` prefix the error fits the stored error (``MAX_ERROR_CHARS``) and,
#: beside ``ITEMS_WITHHELD``, a rule run's recorded reason, so that note cannot push out stderr's end.
ERROR_TAIL_CHARS = 300


def _stderr_tail(text: str) -> str:
    """The end of a failed script's sanitized stderr.

    ``text`` is sanitized whole before this cut, so a credential that spans lines (a private
    key) is redacted however the cut falls.
    """
    text = text.strip()
    return text[-ERROR_TAIL_CHARS:] if text else "no error output"


def _crash_cause(text: str) -> str:
    """``crashed``, followed by the script's own last error line when it printed one.

    A step's author reads this in its no-result notice, so a script that refuses on purpose
    (exit 1 with its reason on stderr) is told apart from one that broke. The caller sanitizes
    the whole stream before a line or a tail is taken from it, so a credential that spans lines
    (a private key, one cut short by the stream's cap) is redacted as a whole. The line needs no
    cut of its own: the sandbox already keeps at most ``STDERR_CAP_BYTES`` of stderr.
    """
    last = next((line.strip() for line in reversed(text.splitlines()) if line.strip()), "")
    return f"crashed: {last}" if last else "crashed"


def _failure(schedule: Schedule, kind: str, message: str, *, step_cause: str | None = None) -> RunReport:
    name = _script_name(schedule)
    return RunReport(
        kind, [],
        [Signal(kind, None, f'Script "{name}": {message}', {"message": message})],
        error=message, step_cause=step_cause,
    )


def _script_name(schedule: Schedule) -> str:
    return (schedule.script_path or "script").rsplit("/", 1)[-1]


def build_report(schedule: Schedule, run: ScriptRun, *, run_id: str, step_run: bool = False) -> RunReport:
    """Turn one finished run into a status, its readings and its signals. Pure."""
    if run.timed_out:
        return _failure(
            schedule, "timeout",
            f"did not finish within {schedule.timeout_seconds} s and was stopped",
        )
    if run.over_cap:
        return _failure(
            schedule, "error",
            f"printed more than {STDOUT_CAP_BYTES // 1024} KB; print only readings",
        )
    if run.returncode != 0:
        # Sanitized whole, once: the owner gets its tail; the step's author, its last line.
        text = sanitize_credential_text(run.stderr.decode("utf-8", errors="replace"))
        return _failure(
            schedule, "error",
            f"exited with code {run.returncode}: {_stderr_tail(text)}", step_cause=_crash_cause(text),
        )
    registered = {s.key: s for s in store.series_of(schedule)}
    parsed = parse_output(run.stdout, registered, step_run=step_run)
    readings, problems = parsed.readings, parsed.problems
    signals = _signals(schedule, registered, readings)
    status = store.worst_status([s.kind for s in signals] or ["ok"])
    error: str | None = None
    step_cause: str | None = None
    if problems:
        message = "; ".join(problems[:MAX_PROBLEMS])
        signals.append(Signal(
            "error", None,
            f'Script "{_script_name(schedule)}" printed output the runner could '
            f"not read: {message}",
            {"message": message},
        ))
        status, error, step_cause = "error", message, f"unreadable output: {message}"
    return RunReport(
        status, readings, signals, error=error, events=parsed.events, measures=parsed.measures,
        measure_refusals=parsed.refused, measures_over_cap=parsed.over_cap, run_id=run_id,
        verdict=parsed.verdict,
        verdict_problem=parsed.verdict_problem, step_cause=step_cause,
    )


def _signals(
    schedule: Schedule,
    registered: dict[str, store.Series],
    readings: list[Reading],
) -> list[Signal]:
    signals: list[Signal] = []
    seen = {r.series: r for r in readings}
    name = _script_name(schedule)
    for key, series in registered.items():
        reading = seen.get(key)
        if reading is None:
            signals.append(Signal(
                "no_data", key,
                f'Script "{name}" printed no reading for series {key}.',
                {"series": key},
            ))
            continue
        verdict = classify(series, reading.value)
        if verdict != "ok":
            signals.append(_breach(name, series, reading.value, verdict))
    return signals


def _breach(name: str, series: store.Series, value: float, verdict: str) -> Signal:
    bound = series.max if verdict == "high" else series.min
    word = "above its max" if verdict == "high" else "below its min"
    unit = f" {series.unit}" if series.unit else ""
    return Signal(
        "breach", series.key,
        f'Script "{name}": {series.key} = {value:g}{unit} is {word} of {bound:g}{unit}.',
        {"series": series.key, "value": value, "min": series.min,
         "max": series.max, "unit": series.unit, "verdict": verdict},
    )


def local_day(now: str) -> str:
    """The instance's local calendar day, the unit of "one wake per day"."""
    return _parse(now).astimezone().date().isoformat()


def wake_message_id(schedule_id: str, series: str | None, day: str) -> str:
    return str(uuid.uuid5(
        uuid.NAMESPACE_URL, f"corsia-script:{schedule_id}:{series or '-'}:{day}",
    ))


# TODO(measurement seam, Self-Improvement): do not persist raw readings until
# the outcome-event allowlist and numeric series registry can retain their values.

def _wake_exists(db: sqlite3.Connection, message_id: str) -> bool:
    return db.execute(
        "SELECT 1 FROM messages WHERE id=?", (message_id,),
    ).fetchone() is not None


def _note(db: sqlite3.Connection, schedule: Schedule, key: str, summary: str) -> None:
    from infra.passive_changes import append_thread_context_note

    append_thread_context_note(
        db, thread_id=schedule.thread_id, summary=summary,
        details={"path": f"script:{schedule.id}:{key}"},
    )


def wake_owner(
    db: sqlite3.Connection, owner: str, event: str, summary: str, payload: dict[str, Any],
    *, message_id: str, chip: str, park_key: str, require_storage: bool = False,
) -> bool:
    """Wake a script's owner, or park the wake when the owner is gone. True if sent.

    The one place a script's failure reaches its owner: ``summary`` is the agent's line and
    ``chip`` the person's. The caller picks the message id, so it decides what repeats.
    A repair that requires storage must roll back if a live owner's input fails or
    an unavailable owner's notice cannot be parked.
    """
    from events import dead_letter
    from events.delivery import enqueue_event_wake

    try:
        enqueue_event_wake(owner, event, summary, payload, message_id=message_id, chip=chip, db=db)
    except ValueError:
        from infra.queries import get_thread, thread_is_available

        if require_storage and thread_is_available(get_thread(owner, db=db)):
            raise
        parked = dead_letter.park(
            event, {**payload, "summary": summary, "owner": owner},
            "owner_inactive", park_key, db=db, code_named=True,
        )
        if require_storage and not parked:
            raise RuntimeError("Could not store the script owner's notice")
        return False
    return True


def _next_step(db: sqlite3.Connection, schedule: Schedule, signal: Signal) -> str:
    """The general next step; for a whole run's signal, with the rules a new registration leaves behind.

    Every such signal says it, not only a changed file: the day's later ones are notes with no next
    step. One about a series is not: a file changed after it still sends its own wake.
    """
    rules = rules_left_behind(schedule, db) if signal.series is None else []
    return _WAKE_NEXT + (_RULES_NEXT.format(", ".join(rules)) if rules else "")


def _wake(db: sqlite3.Connection, schedule: Schedule, signal: Signal, now: str) -> bool:
    """Wake the owner once for this series today; a repeat becomes a note. True if woken."""
    message_id = wake_message_id(schedule.id, signal.series, local_day(now))
    if _wake_exists(db, message_id):
        _note(db, schedule, signal.series or "run", signal.summary)
        return False
    # A signal whose cause is not the script carries its own next step; the general one says to fix it.
    payload = {**signal.details, "schedule_id": schedule.id,
               "next": signal.details.get("next") or _next_step(db, schedule, signal)}
    sent = wake_owner(
        db, schedule.thread_id, f"script.{signal.kind}", signal.summary, payload, message_id=message_id,
        chip=f"Script {signal.kind.replace('_', ' ')}: {_script_name(schedule)}", park_key=schedule.id,
    )
    if not sent:
        logger.warning(
            "script schedule {} owner {} unavailable; {} not delivered",
            schedule.id, schedule.thread_id, signal.kind,
        )
    return sent


def _note_due(schedule: Schedule, now: str) -> bool:
    return schedule.noted_at is None or _parse(now) - _parse(schedule.noted_at) >= NOTE_INTERVAL


def _note_readings(
    db: sqlite3.Connection,
    schedule: Schedule,
    report: RunReport,
    registered: dict[str, store.Series],
    now: str,
) -> bool:
    """Note the in-bounds readings, hourly at most; a breach is a signal, not a note."""
    if not _note_due(schedule, now):
        return False
    noted = False
    for reading in report.readings:
        series = registered[reading.series]
        if series.min is None and series.max is None:
            continue  # Raw readings are not persisted yet (see TODOs); a series with no bounds never wakes.
        if classify(series, reading.value) != "ok":
            continue
        unit = f" {series.unit}" if series.unit else ""
        _note(
            db, schedule, reading.series,
            f"Script {_script_name(schedule)}: {reading.series} = "
            f"{reading.value:g}{unit}",
        )
        noted = True
    return noted


def hash_mismatch_report(schedule: Schedule, *, folder: str | None = None) -> RunReport:
    """The report for a script, or an approved script's folder, that is no longer the one registered.

    ``folder`` says what is wrong with the folder, with its own fix where it has one.
    """
    if folder is not None:
        return _failure(
            schedule, "hash_mismatch",
            f"its folder no longer matches its approval: {folder}. Its runs are stopped; "
            "schedule it again with authenticated=true to have the folder reviewed",
        )
    return _failure(
        schedule, "hash_mismatch",
        "changed on disk since it was registered, so its runs are stopped",
    )


def items_unavailable_report(schedule: Schedule) -> RunReport:
    """The report for an approved script whose saved item is gone; it stops runs as a changed script does."""
    return _failure(
        schedule, "hash_mismatch",
        "a saved item it uses was removed, its value was cleared, or it is no longer one this agent may use; "
        "register the script again to ask the person",
    )


def emit_report(
    db: sqlite3.Connection, schedule: Schedule, report: RunReport, *, now: str,
    rule_run: bool = False, suppress_wakes: bool = False,
) -> bool:
    """Write a run's events, notes and wakes and settle it; True if the owner was woken.

    A run an event rule started may print nothing, so it never reports ``no_data``.
    """
    registered = {s.key: s for s in store.series_of(schedule)}
    # Measure refusals are intake data, counted for measure_status: never run errors or wakes.
    measures = settle_measures(db, schedule, report)
    signals, status = list(report.signals), report.status
    if (not rule_run and status == "ok" and not report.readings and not report.events
            and measures.accepted == 0):
        signals.append(_no_data(schedule))  # a silently broken measure script still surfaces
        status = "no_data"
    woken = False
    for signal in signals:
        if not suppress_wakes:
            woken = _wake(db, schedule, signal, now) or woken
    noted = _note_readings(db, schedule, report, registered, now)
    store.finish_run(
        schedule.id, ran_at=now, status=status, error=report.error,
        noted=noted, last_measures=measures.line if (measures.accepted or measures.refused) else None,
        db=db,
    )
    return woken


def _no_data(schedule: Schedule) -> Signal:
    """No reading and no accepted measure line; it shares the day's run-level wake key with run errors."""
    return Signal(
        "no_data", None,
        f'Script "{_script_name(schedule)}" printed no reading and no measure line that was accepted.',
        {"series": None},
    )
