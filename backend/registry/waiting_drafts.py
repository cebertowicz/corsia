"""The files a draft still waiting for the person needs, which cleanup leaves alone."""

from __future__ import annotations

import json
from pathlib import Path

from infra.action_drafts_schema import WAITING_DRAFT_SQL
from infra.path_resolve import resolve_with_memo


def waiting_drafts(db) -> list[dict]:
    """Every draft of any kind, in any thread, that still waits for its person."""
    return [dict(row) for row in db.execute(
        f"""SELECT d.id,d.thread_id,d.kind,d.path,d.target_json
              FROM action_drafts d JOIN threads t ON t.id=d.thread_id WHERE {WAITING_DRAFT_SQL}
              ORDER BY d.id""")]


def draft_files(draft: dict, workspace: Path) -> list[Path]:
    """The draft's own file and the files attached to it, which Send refuses to go without.

    A draft is saved at ``<working root>/<kind folder>/<file>`` and its attachments are
    stored relative to that working root (``connections.mail.attachments``). An entry that
    names no path is skipped, so a malformed list never costs the draft its own hold.
    """
    own = workspace / draft["path"]
    target = json.loads(draft["target_json"])
    attached = target.get("attachments") if isinstance(target, dict) else None
    paths = [item.get("path") for item in attached if isinstance(item, dict)] if isinstance(attached, list) else []
    return [own, *(own.parents[1] / path for path in paths if isinstance(path, str) and path)]


def waiting_draft_marks(drafts: list[dict], workspace: Path, memo: dict[Path, Path]) -> list[tuple[Path, None, str]]:
    """One undated Keep record per file a waiting draft needs: it holds for as long as the draft waits."""
    return [(resolve_with_memo(path, memo), None, "waiting_draft")
            for draft in drafts for path in draft_files(draft, workspace)]
