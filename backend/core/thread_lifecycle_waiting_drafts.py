"""The retention sweep's check that no waiting draft has lost a file, run by
``core.thread_lifecycle_trims.run_trims`` after the trims.

Cleanup leaves these files alone (``registry.waiting_drafts``), so a missing one is the
sign that something still removes them. It is recorded, never repaired: the bytes are gone.
"""

from __future__ import annotations

from pathlib import Path

from loguru import logger


def record_missing_draft_files(db, workspace: Path) -> None:
    """Record each waiting draft whose own or attached file is gone; a failure never stops the sweep."""
    from doceditor.health_records import waiting_draft_file_missing
    from registry.waiting_drafts import draft_files, waiting_drafts

    try:
        for draft in waiting_drafts(db):
            if any(_gone(path) for path in draft_files(draft, workspace)):
                waiting_draft_file_missing(db, draft)
    except Exception:  # noqa: BLE001 - a health read; the sweep's own work is already done
        logger.exception("retention: the waiting-draft file check failed")


def _gone(path: Path) -> bool:
    """Whether nothing is at ``path``; one that can't be read is not known to be gone."""
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False
