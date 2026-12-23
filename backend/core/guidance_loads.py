"""Write guidance receipts inside the caller's transaction."""
from __future__ import annotations

import logging
from pathlib import Path
import uuid

from core.guidance_manifest import (
    STATUS_WRITE_FAILED,
    _sha256_bytes,
    git_blob_oid,
)
from infra.time import utc_now_iso

log = logging.getLogger(__name__)


def insert_guidance_load(
    tx, *, thread_id: str | None, turn_id: str | None, path: Path, data: bytes,
    returned_text: str, partial: bool, node_id: str | None = None,
    variant: str | None = None, checkpoint_generation_id: str | None = None,
    lesson_id: str | None = None, lesson_behavioral_sha256: str | None = None,
    omission_reason: str | None = None,
) -> None:
    tx.execute(
        """INSERT INTO guidance_loads
               (id, thread_id, turn_id, path, raw_sha256, git_blob_oid,
                delivered_sha256, byte_count, partial, node_id, variant,
                checkpoint_generation_id, lesson_id, lesson_behavioral_sha256, omission_reason, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (uuid.uuid4().hex, thread_id, turn_id, str(path), _sha256_bytes(data), git_blob_oid(data),
         _sha256_bytes(returned_text.encode("utf-8")), len(data), int(partial), node_id, variant,
         checkpoint_generation_id, lesson_id, lesson_behavioral_sha256, omission_reason, utc_now_iso()),
    )


# Receipt writes are shared with task-start trial delivery.
def record_guidance_load(
    *, thread_id: str | None, turn_id: str | None, path: Path, data: bytes,
    returned_text: str, partial: bool,
) -> None:
    """Record one mid-Turn read of a ``SKILL.md``; never raises.

    ``data`` is the bytes the read returned text from, never a second read.
    """
    from infra.database import write_transaction

    try:
        with write_transaction(None, scope="record_guidance_load") as tx:
            insert_guidance_load(
                tx, thread_id=thread_id, turn_id=turn_id, path=path, data=data,
                returned_text=returned_text, partial=partial,
            )
    except Exception:
        log.exception("guidance_loads: skill read of %s unrecorded", path)
        if thread_id and turn_id:
            _mark_guidance_load_failed(thread_id, turn_id)


def _mark_guidance_load_failed(thread_id: str, turn_id: str) -> None:
    from infra.database import write_transaction
    from infra.turn_manifest_binding import mark_guidance_load_status

    try:
        with write_transaction(None, scope="guidance_load_status") as tx:
            mark_guidance_load_status(
                tx, thread_id=thread_id, turn_id=turn_id, status=STATUS_WRITE_FAILED,
            )
    except Exception:
        log.exception(
            "guidance_loads: skill read failure unrecorded for turn %s", turn_id,
        )
