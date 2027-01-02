"""Write one eligible checkpoint install inside the writer ``checkpoints.install`` holds."""

from __future__ import annotations

import sqlite3

from core.checkpoint_types import CheckpointRecord
from infra.checkpoint_entry_index import index_checkpoint_entries
from infra.checkpoint_install_preflight import InstallPreflight, finish_preflight
from infra.checkpoint_sizes import add_unsaved_row
from infra.continuity_staging import merge_staged_edits


def write_install(
    connection: sqlite3.Connection,
    record: CheckpointRecord,
    *,
    thread_row: sqlite3.Row,
    through_at: str,
    installed_at: str,
    preflight: InstallPreflight | None,
    give_back_if_plan_moved: bool,
) -> bool:
    """Publish ``record`` as installed; False, with nothing written, to be prepared again.

    That answer is given only when ``give_back_if_plan_moved`` is set and the
    thread's plan changed after ``preflight`` read it. Without it, the changed
    plan's status is built here, inside the writer.
    """
    # Freeze pane rows and plan status beside continuity (#1602).
    from infra.checkpoint_snapshots import capture_checkpoint_snapshots, plan_status_moved
    from infra.input_writes import release_checkpoint_inputs

    _presence, artifact_json, plan_status_json, stamp = preflight or (None, None, None, None)
    if plan_status_json is not None and plan_status_moved(connection, record.thread_id, stamp):
        if give_back_if_plan_moved:
            return False
        plan_status_json = None
    continuity_snapshot_json = merge_staged_edits(connection, record.id)
    artifact_snapshot_json, plan_status_snapshot_json = capture_checkpoint_snapshots(
        connection, record.thread_id, thread_row=thread_row,
        artifact_snapshot_json=artifact_json, plan_status_json=plan_status_json,
    )
    installed = connection.execute(
        "UPDATE checkpoints SET status='installed',"
        "continuity_snapshot_json=?,artifact_snapshot_json=?,"
        "plan_status_snapshot_json=?,through_at=?,installed_at=?,ended_at=? "
        "WHERE id=? AND status='captured'",
        (
            continuity_snapshot_json, artifact_snapshot_json, plan_status_snapshot_json,
            through_at, installed_at, installed_at, record.id,
        ),
    )
    if installed.rowcount == 1:
        add_unsaved_row(connection, record.generation_order, record.thread_id, installed_at)
    index_checkpoint_entries(connection, record.id)
    finish_preflight(preflight, record, thread_row, installed_at, connection)
    release_checkpoint_inputs(
        connection, str(thread_row["model"] or ""), thread_id=record.thread_id,
    )
    return True
