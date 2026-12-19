"""Startup conversion of repository pins saved in Git's short form to branch names.

This runs on every start, not on each read, so one stored pin is read exactly one
way: a pin is the checkout's branch name, nothing else. Before #1000 a repository
linked while a tag shared its branch's name saved its pin as ``heads/<branch>``,
because Git then shortened HEAD to that name. A row converts only while all three
hold at this moment: the pin is ``heads/`` plus the checkout's branch, no branch
is literally named the pin, and Git still shortens HEAD to the pin. Any other row
keeps its stored pin verbatim and is retried on the next start, so a checkout
off-branch today converts once it is back on it. An unreadable checkout is left
stored and logged, not guessed at. A pin that is not shaped like a short form is
skipped without reading Git, and current writers store exact names, so the sweep
is a single SELECT once every legacy row has converted (debt ledger: short-form
pin converter).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from infra.database import write_transaction
from infra.project_repo_policy import short_form_pin_branch
from infra.project_repo_policy_writes import replace_pinned_branch


@dataclass(frozen=True, slots=True)
class ShortFormPinConversionResult:
    """Counts from one idempotent short-form pin conversion pass."""

    converted: int
    kept: int


def _row_value(row: Any, key: str) -> Any:
    if hasattr(row, "keys") and key in row.keys():
        return row[key]
    if isinstance(row, dict):
        return row.get(key)
    return None


def _could_be_short_form(pinned: Any) -> bool:
    """Return whether a stored pin is shaped like a branch saved in Git's short form."""
    return isinstance(pinned, str) and pinned.startswith("heads/")


def _log_kept(project_id: str, repo_name: str, pinned: str, reason: str) -> None:
    logger.warning(
        "short-form pin conversion kept project_id={} repo_name={} pinned_branch={!r}: {}",
        project_id, repo_name, pinned, reason,
    )


def _convert_row(
    connection, project_id: str, repo_name: str, repo_path: Path, pinned: str,
) -> bool:
    """Read one slashed pin and store the branch it names; say whether it changed."""
    try:
        branch = short_form_pin_branch(repo_path, pinned)
    except (OSError, ValueError) as exc:
        _log_kept(project_id, repo_name, pinned, f"checkout unreadable: {exc}")
        return False
    if branch is None:
        _log_kept(project_id, repo_name, pinned, "is not this checkout's short form")
        return False
    changed = replace_pinned_branch(
        project_id, repo_name, pinned, branch, db=connection,
    )
    if changed:
        logger.info(
            "short-form pin conversion converted project_id={} repo_name={} "
            "pinned_branch={!r} to {!r}",
            project_id, repo_name, pinned, branch,
        )
    return changed


def convert_short_form_pins(*, db=None) -> ShortFormPinConversionResult:
    """Rewrite every pin saved in Git's short form to the branch name it holds."""
    converted = 0
    kept = 0
    with write_transaction(db, scope="convert_short_form_pins") as connection:
        rows = connection.execute(
            "SELECT project_id, repo_name, repo_path, pinned_branch "
            "FROM project_repo_policies ORDER BY project_id, repo_name"
        ).fetchall()
        for row in rows:
            pinned = _row_value(row, "pinned_branch")
            if not _could_be_short_form(pinned):
                continue
            project_id = str(_row_value(row, "project_id"))
            repo_name = str(_row_value(row, "repo_name"))
            repo_path = Path(str(_row_value(row, "repo_path")))
            if _convert_row(connection, project_id, repo_name, repo_path, pinned):
                converted += 1
            else:
                kept += 1

    result = ShortFormPinConversionResult(converted=converted, kept=kept)
    if result.converted or result.kept:
        logger.info(
            "short-form pin conversion: converted={} kept={}",
            result.converted, result.kept,
        )
    return result
