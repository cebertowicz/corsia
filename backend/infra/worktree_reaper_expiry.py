"""Expire dated saved worktree copies and their Git pins in the idle pass."""

from datetime import date, datetime, timedelta
import os
from pathlib import Path

from loguru import logger

from infra.repo_flock import RepoBusyError, repo_lock
from infra.worktree_reaper_probe import ReaperGitError, git, git_detail
from infra.worktree_reaper_remove import delete_tree
from infra.worktree_reaper_salvage import SALVAGE_REF_PREFIX, parse_salvage_day, salvage_root

# Basis: the full-day worktree idle rule and the recorded one-day discovery of lost work.
# Waiting for two calendar dates ensures even a late copy survives a full day.
SALVAGE_RETENTION_CALENDAR_DAYS = 2


def _expired(name: str, cutoff: date) -> bool:
    day = parse_salvage_day(name)
    return day is not None and day <= cutoff


def expire_salvage(repo: Path, now: float) -> tuple[int, int]:
    """Remove expired dated folders and only pins whose folder is gone."""
    root = salvage_root(repo)
    cutoff = datetime.fromtimestamp(now).date() - timedelta(days=SALVAGE_RETENTION_CALENDAR_DAYS)
    folders = pins = 0
    try:
        if root.is_symlink() or (os.path.lexists(root) and not root.is_dir()):
            logger.warning("worktree_reaper: salvage root is not a directory: {}", root)
            return 0, 0
        for entry in root.iterdir() if root.exists() else ():
            if not _expired(entry.name, cutoff) or entry.is_symlink() or not entry.is_dir():
                continue
            try:
                removed = delete_tree(entry)
            except OSError as exc:
                logger.warning("worktree_reaper: salvage folder deletion failed: {}: {}", entry, exc)
                continue
            if removed:
                folders += 1
            else:
                logger.warning("worktree_reaper: salvage folder deletion failed: {}", entry)
        with repo_lock(repo):
            env = {"GIT_DIR": str(repo / ".git")}
            listing = git(repo, ["for-each-ref", "--format=%(refname)", SALVAGE_REF_PREFIX], git_env=env)
            if listing.returncode:
                logger.warning("worktree_reaper: salvage pin listing failed: {}", git_detail(listing))
                return folders, pins
            for ref in listing.stdout.splitlines():
                parts = ref.removeprefix(SALVAGE_REF_PREFIX).split("/")
                if len(parts) < 2 or not _expired(parts[0], cutoff):
                    continue
                if os.path.lexists(root / parts[0]):
                    continue
                try:
                    result = git(repo, ["update-ref", "-d", ref], git_env=env)
                    if result.returncode:
                        logger.warning("worktree_reaper: salvage pin deletion failed: {}", git_detail(result))
                    else:
                        pins += 1
                except ReaperGitError as exc:
                    logger.warning("worktree_reaper: salvage pin deletion failed: {}", exc)
    except (OSError, ReaperGitError, RepoBusyError) as exc:
        logger.warning("worktree_reaper: salvage expiry failed: {}", exc)
    return folders, pins
