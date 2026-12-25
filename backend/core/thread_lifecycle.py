"""Phase 3b — thread lifecycle transitions + retention.

State machine (thresholds are tunable operating config; see ``LifecycleConfig``)::

    active --14d idle--> dormant --30d dormant--> archived

Transitions are **NOT one-way**: fresh activity on a thread the engine aged into
dormant / dormancy-archived reactivates it to ``active`` (see ``_evaluate_thread``).

Age never deletes a thread's history: an archived thread keeps its messages for good,
and only the person's Delete (``core.thread_family``) removes them.

Physical effects are idempotent: completed cleanup is a no-op on the next sweep.
- **archive** — preserve working files, artifacts, ``context/`` and ``skills/``.
- **purged leftovers** — ``purged`` is a state earlier releases wrote when they deleted an
  archived thread for its age. Nothing writes it now. The sweep still removes what is left
  of such a thread's ``.threads/{id}/``, sparing what Keep holds, and tombstones its
  missing owned temporary files.
- **tool-I/O trim** — after 30d, replace verbose ``role='tool'`` payloads only
  when the current installed checkpoint covers them. This applies across ALL
  threads (agent/roster included); user/assistant text is untouched.
- **working/ tmp trim** — remove stale ``.threads/{id}/working/`` entries whole,
  tombstone owned temp identities. Settled temporary workers use the normal
  TTL; other archived threads retain their files.
The retention *state machine* excludes agent-enabled threads (the roster: conductor,
design agents, …) — an idle agent must not be archived out of the live roster.
The tool-I/O + working/ trims are global, but tool payloads
become disposable only once an installed checkpoint covers them.

Runs on the nightly schedule; because every transition is guarded by the row's
own state + timestamp and every effect is idempotent, re-running is safe.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from loguru import logger

from infra.database import TransactionOwnershipError, write_transaction
from infra.constants import (
    LIFECYCLE_ARCHIVE_AFTER_DAYS,
    LIFECYCLE_DORMANT_AFTER_DAYS,
    LIFECYCLE_TOOL_TRIM_AFTER_DAYS,
    LIFECYCLE_WORKING_TTL_DAYS,
)
from infra.thread_inputs import invalidate_markers_for_archive
from core.thread_lifecycle_workers import (  # noqa: F401 - this module is the one import path
    RETIRED_WORKER_REASONS, SETTLED_WORKER_REASON,
    archive_settled_worker, archive_stopped_worker, reactivate_retired_worker,
)
from core.thread_lifecycle_paths import remove_worker_start_dirs, thread_dir as _thread_dir
from core.thread_lifecycle_plans import (
    announce_lifecycle as _announce_lifecycle, on_archived as _on_archived,
)


class ThreadLifecycleError(ValueError):
    """A requested lifecycle transition cannot be applied."""


@dataclass(frozen=True)
class LifecycleConfig:
    """Tunable retention thresholds (days). Tests pass tiny values."""

    dormant_after_days: int = LIFECYCLE_DORMANT_AFTER_DAYS
    archive_after_days: int = LIFECYCLE_ARCHIVE_AFTER_DAYS
    tool_trim_after_days: int = LIFECYCLE_TOOL_TRIM_AFTER_DAYS
    working_ttl_days: int = LIFECYCLE_WORKING_TTL_DAYS


@dataclass
class RetentionReport:
    reactivated: list[str] = field(default_factory=list)
    dormant: list[str] = field(default_factory=list)
    archived: list[str] = field(default_factory=list)
    tool_trimmed: int = 0
    working_files_trimmed: int = 0
    working_trim_errors: int = 0
    purge_cleanup_errors: int = 0
    ask_places_removed: int = 0
    ask_places_trim_errors: int = 0
    document_corrections_erased: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_ts(value) -> datetime | None:
    """Parse a stored ISO timestamp to an aware UTC datetime (or ``None``)."""
    if not value:
        return None
    ts = str(value)
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(ts)
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _row_get(row, key, default=None):
    """Column access that works for sqlite3.Row and plain tuples-as-dicts."""
    try:
        if hasattr(row, "keys"):
            return row[key] if key in row.keys() else default
    except (IndexError, KeyError):
        return default
    return default


# --- transitions ------------------------------------------------------------

def _set_dormant(db, sid: str, now: datetime) -> None:
    # Records the dormancy transition only. Idle is computed from message
    # activity (MAX(created_at)) under the candidate write lock, NOT from
    # updated_at, so this deliberately does not bump updated_at.
    db.execute(
        "UPDATE threads SET lifecycle_state = 'dormant', dormant_at = ? WHERE id = ?",
        (_iso(now), sid),
    )


def _rehome_on_end(db, thread_id: str, reason: str) -> None:
    from registry.ownership import rehome_on_thread_end

    rehome_on_thread_end(db, thread_id, reason)


def set_user_archive_state(
    db,
    sid: str,
    *,
    archived: bool,
    now: datetime | str | None = None,
) -> bool:
    """Synchronously apply the user-facing archive/unarchive transition.

    This changes durable lifecycle state only, so reversible archiving preserves
    ``working/``.
    Returns whether canonical state changed; callers own commit boundaries.
    """
    timestamp = now if isinstance(now, str) else _iso(now or _now())
    if archived:
        cursor = db.execute(
            "UPDATE threads SET lifecycle_state = 'archived', "
            "archived_at = CASE "
            "WHEN lifecycle_state = 'archived' AND archived_reason = 'dormancy' "
            "THEN COALESCE(archived_at, ?) ELSE ? END, "
            "archived_reason = 'user', updated_at = ? "
            "WHERE id = ? AND COALESCE(lifecycle_state, 'active') != 'purged' "
            "AND NOT (COALESCE(lifecycle_state, 'active') = 'archived' "
            "AND COALESCE(archived_reason, '') = 'user')",
            (timestamp, timestamp, timestamp, sid),
        )
    else:
        cursor = db.execute(
            "UPDATE threads SET lifecycle_state = 'active', dormant_at = NULL, "
            "archived_at = NULL, archived_reason = NULL, updated_at = ? "
            "WHERE id = ? AND lifecycle_state = 'archived' "
            "AND archived_reason = 'user'",
            (timestamp, sid),
        )
    if cursor.rowcount:
        if archived:
            _rehome_on_end(db, sid, "archived")
            _on_archived(db, sid)
            invalidate_markers_for_archive(db, sid)
            from plans import public
            public.on_child_thread_archived(db, sid, archived_at=timestamp)
        else:
            _announce_lifecycle(db, sid)
        return True

    # Classify a no-op from current truth after the guarded write: a thread an
    # earlier release purged must fail loudly, not read as an unchanged archive.
    row = db.execute("SELECT lifecycle_state FROM threads WHERE id = ?", (sid,)).fetchone()
    if row is None:
        raise ThreadLifecycleError("thread does not exist")
    if (_row_get(row, "lifecycle_state") or "active") == "purged":
        raise ThreadLifecycleError("purged thread cannot be archived or unarchived")
    return False


def _apply_archive(db, sid: str, now: datetime, reason: str) -> None:
    """Mark archived without deleting files or retiring their identities.

    ``reason`` is the archive provenance ('user' — the user set the archive flag;
    'dormancy' — the engine aged it in). It's what lets a later un-archive be
    recognized as a deliberate keep without also reactivating never-touched
    dormancy-archived threads (which would defeat dormancy-purge).

    User-initiated archive transitions are already recorded synchronously by
    ``set_user_archive_state``; this helper owns the retention transition and
    no physical cleanup.
    """
    cursor = db.execute(
        "UPDATE threads SET lifecycle_state = 'archived', archived_at = ?, "
        "archived_reason = ? WHERE id = ? "
        "AND COALESCE(lifecycle_state, 'active') != 'archived'",
        (_iso(now), reason, sid),
    )
    if cursor.rowcount:
        _rehome_on_end(db, sid, "archived")
        _on_archived(db, sid)


def _evaluate_thread(
    db,
    row,
    now: datetime,
    cfg: LifecycleConfig,
    report: RetentionReport,
) -> str:
    sid = _row_get(row, "id")
    state = _row_get(row, "lifecycle_state") or "active"
    if state == "purged":
        return state  # terminal
    archived_reason = _row_get(row, "archived_reason")
    dormant_at = _parse_ts(_row_get(row, "dormant_at"))

    last = _parse_ts(_row_get(row, "last_activity")) or _parse_ts(
        _row_get(row, "created_at")
    )
    idle_days = (now - last).days if last else 0

    # Retention transitions are not one-way: fresh activity reactivates a
    # dormant or dormancy-archived thread -- never a user archive (only the
    # user's unarchive does) nor a settled worker's (only a new assignment does).
    resumed = (
        state in ("dormant", "archived")
        and archived_reason not in ("user", *RETIRED_WORKER_REASONS)
        and idle_days < cfg.dormant_after_days
    )
    if resumed:
        db.execute(
            "UPDATE threads SET lifecycle_state = 'active', dormant_at = NULL, "
            "archived_at = NULL, archived_reason = NULL WHERE id = ?",
            (sid,),
        )
        state = "active"
        dormant_at = None
        report.reactivated.append(sid)

    # active -> dormant (idle >= threshold). State only; nothing physical.
    if state == "active" and idle_days >= cfg.dormant_after_days:
        _set_dormant(db, sid, now)
        dormant_at = now
        state = "dormant"
        report.dormant.append(sid)

    # dormant -> archived after the retention threshold. User archives already
    # enter this state synchronously through ``set_user_archive_state``.
    if state == "dormant":
        by_dormancy = (
            dormant_at is not None
            and (now - dormant_at).days >= cfg.archive_after_days
        )
        if by_dormancy:
            _apply_archive(db, sid, now, "dormancy")
            state = "archived"
            report.archived.append(sid)

    return state


def _evaluate_candidate(
    db,
    sid: str,
    now: datetime,
    cfg: LifecycleConfig,
    workspace: Path,
    report: RetentionReport,
    purged: list[tuple[str, Path]],
) -> None:
    """Judge one thread under the writer, and list the folder of one already purged.

    A purged thread's folder is not removed here. It is added to ``purged``, and the
    sweep removes every such folder once all rows are judged, so the Keep reader is
    asked once for the night and not once for each folder.
    """
    with write_transaction(db, scope="thread_lifecycle_candidate"):
        row = db.execute(
            "SELECT s.id, s.project_id, s.lifecycle_state, s.dormant_at, "
            "s.archived_reason, s.agent_enabled, "
            "s.created_at, "
            "(SELECT MAX(m.created_at) FROM messages m "
            " WHERE m.thread_id = s.id) AS last_activity "
            "FROM threads s WHERE s.id = ?",
            (sid,),
        ).fetchone()
        if row is None:
            return

        if bool(_row_get(row, "agent_enabled") or 0):
            state = _row_get(row, "lifecycle_state") or "active"
        else:
            state = _evaluate_thread(db, row, now, cfg, report)

    if state == "purged":
        remove_worker_start_dirs(db, sid)
        thread_root = _thread_dir(db, sid, _row_get(row, "project_id"), workspace)
        if thread_root is not None:
            purged.append((sid, thread_root))


def run_retention_sweep(
    db,
    *,
    now: datetime | None = None,
    config: LifecycleConfig | None = None,
    workspace: Path | None = None,
) -> RetentionReport:
    """Apply all lifecycle transitions + retention trims for one scope's DB.

    Guarded per-row by state/timestamp; a re-run finishes a purged thread's
    leftover files without repeating lifecycle transitions. Excludes agent-roster threads from the state
    machine; never deletes summaries.
    """
    if db.in_transaction:
        raise TransactionOwnershipError("retention sweep requires a clean connection before filesystem work")
    now = now or _now()
    config = config or LifecycleConfig()
    if workspace is None:
        from infra.config import WORKSPACE

        workspace = WORKSPACE

    report = RetentionReport()

    # Purged rows are read too: what is left of their folders is removed below.
    candidates = db.execute("SELECT id FROM threads").fetchall()
    purged: list[tuple[str, Path]] = []
    for candidate in candidates:
        _evaluate_candidate(
            db,
            _row_get(candidate, "id"),
            now,
            config,
            workspace,
            report,
            purged,
        )

    # Every row is judged; purged threads' leftover files go here, Keep asked once for all.
    from core.thread_lifecycle_keep import purge_folders

    purge_folders(db, workspace, now, purged, report)

    from core.thread_lifecycle_trims import run_trims

    run_trims(db, now, config, workspace, report)

    return report


def run_lifecycle_retention() -> dict:
    """Entry point for the scheduler: open the app DB, run one sweep, log."""
    from infra.database import get_db

    db = get_db()
    try:
        report = run_retention_sweep(db)
    finally:
        db.close()
    counts = report.as_dict()
    logger.info("lifecycle_retention: {}", " ".join(
        f"{k}={len(v) if isinstance(v, list) else v}" for k, v in counts.items()))
    return counts
