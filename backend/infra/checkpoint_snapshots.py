"""Frozen install-time snapshots of a thread's artifacts and plan status.

One install writes three once-frozen columns atomically (#1602): the
continuity snapshot (owned elsewhere) plus, from here, the thread's
owned-and-followed visible artifact rows and its bounded plan status. The
point is the first turn after a fold already knows the thread's files and
plan without a tool call.

An already-owned caller transaction captures inside the checkpoint transaction,
against that transaction's connection, so all three columns freeze at one
commit. Normal installs and clean caller-provided connections preflight the
artifact pane and the plan status before their writer begins, then carry those
bytes into the atomic checkpoint update. The prepared plan status is kept only
while ``prepared_status_stamp`` shows the thread's own plan, and what was asked of
the task it has in hand, unchanged (``checkpoints.install``). Both
captures are best-effort by section: the artifact query and the plan projection
belong to other lanes, and a failure in either must not block the checkpoint's
own install. A failed section stores
``CAPTURE_FAILED_JSON`` so the model reads "unavailable" instead of silence
(a NULL column means only a pre-change row), and the warning log records the
distinct reason.

Bounds follow the in-lane decisions of 2026-09-24: at most 20 artifact rows
under the ``_cut`` pattern (first row always kept, then an "N more omitted"
count), one locator field (path, else external id), and the plan view is
``plans.status_context``'s thin projection under its own byte budget.
"""

from __future__ import annotations

import json
import logging
import sqlite3

from core.checkpoint_snapshot_render import CAPTURE_FAILED_JSON
from plans.public import bounded_label as bounded, PlanError, cut_rows
from plans.public import AskedStamp, PlanActor, asked_stamp, read_checkpoint_status, render_status as render
from registry.identity_bridge import OWNER_REGISTRATION_STATES

log = logging.getLogger(__name__)

#: The failures a capture degrades on: the store or the plan read refusing.
#: Anything else is a programming error and fails the install loudly.
_EXPECTED_CAPTURE_FAILURES = (sqlite3.Error, PlanError, PermissionError)

#: (the thread's own plan, what was asked of the task in hand), as ``prepared_status_stamp`` reads them.
PlanStatusStamp = tuple[tuple, AskedStamp]

#: At most 20 artifact rows in one frozen snapshot, under its own serialized
#: byte cap, so the frozen prefix stays small next to the narrative and
#: continuity entries it joins. The byte cap and the two field cuts below have
#: no measured basis yet: the cap was set equal to the old plan-status Current
#: cap (3584), which is gone. Their basis is owed from a measurement of real
#: snapshots (#3112).
ARTIFACT_ROWS = 20
ARTIFACT_BYTES = 3584
TITLE_MAX_BYTES = 96
LOCATOR_MAX_BYTES = 96
TRIGGER_MAX_CHARS = 60


def capture_checkpoint_snapshots(
    connection: sqlite3.Connection, thread_id: str, *, thread_row: sqlite3.Row,
    artifact_snapshot_json: str | None = None,
    plan_status_json: str | None = None,
) -> tuple[str, str]:
    """Return the artifact and plan-status snapshot JSON for one install.

    Each value is stored verbatim in its column: the artifact snapshot is
    always a JSON object (``{"rows": [...], "omitted_count": N,
    "total_count": M}``, empty set included), and the plan snapshot is the
    frozen ``plans.status_context`` projection, or the JSON literal ``null``
    when the thread has no plan. A failed capture (an expected store or plan
    error) returns ``CAPTURE_FAILED_JSON`` for its column; other errors
    propagate.

    ``artifact_snapshot_json`` and ``plan_status_json`` are values the caller
    prepared before its writer and has checked are still current; a missing
    one is computed here.
    """
    artifact_json = (
        artifact_snapshot_json
        if artifact_snapshot_json is not None
        else capture_artifact_snapshot(connection, thread_id)
    )
    if plan_status_json is not None:
        return artifact_json, plan_status_json
    try:
        plan_json = _plan_status_snapshot(
            connection, thread_id, thread_row,
        )
    except _EXPECTED_CAPTURE_FAILURES:
        log.warning(
            "checkpoint plan-status snapshot capture failed for thread %s",
            thread_id, exc_info=True,
        )
        plan_json = CAPTURE_FAILED_JSON
    return artifact_json, plan_json


def capture_artifact_snapshot(
    connection: sqlite3.Connection, thread_id: str,
) -> str:
    """Capture the artifact pane, degrading only expected external failures."""
    try:
        return _artifact_snapshot(connection, thread_id)
    except _EXPECTED_CAPTURE_FAILURES:
        log.warning(
            "checkpoint artifact snapshot capture failed for thread %s",
            thread_id, exc_info=True,
        )
        return CAPTURE_FAILED_JSON


def _artifact_snapshot(connection: sqlite3.Connection, thread_id: str) -> str:
    """Freeze the thread's pane row set, bounded, as one JSON object."""
    from registry.view import checkpoint_pane_rows

    rows = [_artifact_row(raw) for raw in checkpoint_pane_rows(connection, thread_id)]
    kept = cut_rows(rows, ARTIFACT_ROWS, ARTIFACT_BYTES, _minimal_artifact_row)
    return json.dumps(
        {
            "rows": kept,
            "omitted_count": len(rows) - len(kept),
            "total_count": len(rows),
        },
        sort_keys=True,
    )


def plan_status_stamp(connection: sqlite3.Connection, thread_id: str) -> tuple:
    """A cheap fingerprint of the thread's own plan, as its status shows it.

    One indexed row for the thread's own plan (``UNIQUE(owner_kind,
    owner_id)``): ``revision``, which every node, dependency and artifact-link
    write bumps, and the ``updated_at`` that write set. Selecting or releasing
    a task can move neither, so two more follow it: ``dirty_seq``, the marker
    every plan write leaves in its own transaction
    (``plans.status_context.mark_touched``), and the seq of the plan's newest
    journaled status, because the drain that removes that marker journals the
    new status in the same write when it says anything new
    (``plans.status_drain``). Neither seq is ever reused. A caller may keep a
    projection it computed earlier only while this tuple is unchanged.

    It does not cover what the status says about other threads (a worker's
    plan, a running turn): those move without a write to this plan, so a kept
    status shows them as of its own ``as_of``, earlier than the install by the
    wait for the writer.
    """
    from plans.public import STATUS_CHANGE_KIND

    row = connection.execute(
        """SELECT p.revision, p.updated_at, dirty.dirty_seq,
                  (SELECT seq FROM context_change_journal
                   WHERE object_kind='plan' AND object_id=p.id AND change_kind=?
                   ORDER BY seq DESC LIMIT 1) AS journaled_seq
           FROM plans p LEFT JOIN plan_status_dirty dirty ON dirty.plan_id=p.id
           WHERE p.owner_kind='thread' AND p.owner_id=?""",
        (STATUS_CHANGE_KIND, thread_id),
    ).fetchone()
    return (None,) if row is None else tuple(row)


def prepared_status_stamp(
    connection: sqlite3.Connection, thread_id: str, status: dict | None,
) -> PlanStatusStamp:
    """The stamp of a status just built: the thread's own plan, and what its task rests on in others."""
    current = (status or {}).get("current_task") or {}
    return plan_status_stamp(connection, thread_id), asked_stamp(connection, thread_id, current.get("id"))


def plan_status_moved(
    connection: sqlite3.Connection, thread_id: str, stamp: PlanStatusStamp | None,
) -> bool:
    """Whether what the status shows changed since ``stamp``; a failed read, logged, says yes."""
    if stamp is None:
        return True
    own, asked = stamp
    try:
        return (
            plan_status_stamp(connection, thread_id) != own
            or asked_stamp(connection, thread_id, asked.current_id) != asked
        )
    except _EXPECTED_CAPTURE_FAILURES:
        log.warning(
            "checkpoint plan status stamp unreadable for thread %s", thread_id, exc_info=True,
        )
        return True


def _plan_status_snapshot(
    connection: sqlite3.Connection, thread_id: str, thread_row: sqlite3.Row,
) -> str:
    """Freeze the actor's thin plan status, as ``plans.status_context`` renders it.

    That module owns the projection a checkpoint or context assembly delivers
    (its own byte budget, paused and nothing-ready handling), so the frozen
    view and the passive-digest line cannot disagree; its ``as_of`` clock is
    the capture moment. Only the install's own write reaches this.
    """

    actor = PlanActor(thread_id, str(thread_row["user_id"]), thread_row["project_id"])
    status = read_checkpoint_status(actor=actor, db=connection, writing=True)
    return render(status) if status is not None else "null"


def _artifact_row(raw: dict) -> dict:
    """Shape one capture row: identity, one locator, ownership, plan origin."""
    title = raw["title"] or raw["external_id"] or "Untitled artifact"
    row = {
        "id": str(raw["id"]),
        "title": bounded(str(title), TITLE_MAX_BYTES),
        "integration": str(raw["integration"]),
        "type": str(raw["type"]),
        "locator": bounded(str(_locator(raw)), LOCATOR_MAX_BYTES),
        "owns": raw["relationship_state"] in OWNER_REGISTRATION_STATES,
        "origin_plan_node_id": raw["origin_plan_node_id"],
    }
    if "update_trigger" in raw:
        row["trigger"] = _clip_trigger(raw.get("update_trigger"))
        if raw.get("freshness_state") in {"overdue", "never_verified"}:
            row["freshness"] = raw["freshness_state"]
    return row


def _clip_trigger(value: object) -> str:
    text = " ".join(str(value or "").splitlines()).strip()
    return text if len(text) <= TRIGGER_MAX_CHARS else text[:TRIGGER_MAX_CHARS] + "…"


def _minimal_artifact_row(row: dict) -> dict:
    """The smallest truthful artifact row: identity alone, marked truncated."""
    return {
        "id": row["id"], "integration": row["integration"], "type": row["type"],
        "truncated": True,
    }


def _locator(raw: dict) -> str:
    """One locator, by precedence: path, else external id."""
    return str(raw["path"] or raw["external_id"])
