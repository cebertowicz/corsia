"""The sweep of other changed guidance: outside edits a save or a server start finds and records.

Git and the guidance lock are reached through ``guidance_git``, the single writer of the history.
"""

from __future__ import annotations

import time
from contextlib import closing
from pathlib import Path

from loguru import logger

from core.document_history_paths import is_history_text
from infra import guidance_git
from infra.guidance_history_paths import read_regular
from infra.guidance_states import _LockBusy
from infra.history_ignore import ignored

# Keeps the lock hold short. Nothing is dropped: the rest wait for the next save, and a line says so.
_SWEEP_LIMIT = 100


def sweep_others(repo: Path, workspace: Path, exclude: set[str]) -> list[str]:
    """Sweep up to ``_SWEEP_LIMIT`` other dirty guidance files; a fault becomes a line.

    The search runs without the guidance lock: ``git status`` and every per-path check happen
    with the lock released, against one set of facts read once for the whole sweep, and the
    searches keep git's optional locks off so a walk cannot hold ``.git/index.lock`` against the
    save beside it. The guidance lock is taken only to record, and only when there is something
    to record; under it every found file is compared with HEAD again, so a save that landed in
    between keeps its author and is never recorded as an unknown editor's. One summary line per
    sweep: counts and milliseconds, no file paths or contents."""
    from core.guidance_paths import classify_guidance_path, sweep_pathspecs
    from core.workspace_facts import workspace_facts
    from infra.database import get_db
    from infra.history_record import sweep

    started = time.monotonic()
    try:
        with closing(get_db()) as db:
            facts = workspace_facts(workspace, db)
            changed_specs, new_specs = sweep_pathspecs(workspace, db, facts=facts)
            no_optional_locks = {"GIT_OPTIONAL_LOCKS": "0"}
            seen = set(guidance_git._changed(repo, changed_specs, untracked=False, env=no_optional_locks))
            if new_specs:
                seen.update(guidance_git._changed(repo, new_specs, env=no_optional_locks))
            found: list[str] = []
            left = 0
            for rel in sorted(seen):
                if len(found) == _SWEEP_LIMIT:
                    left += 1
                elif rel not in exclude and classify_guidance_path(repo / rel, workspace=workspace, db=db, facts=facts) and is_history_text(read_regular(repo / rel)):
                    found.append(rel)
            # The sweep passes the same gate as a save: a credential-shaped file in a skill's evals is never recorded.
            if found:
                skip = ignored(repo, found)
                found = [rel for rel in found if rel not in skip]
            searching_ms = (time.monotonic() - started) * 1000
            lines: list[str] = []
            waiting_ms = held_ms = 0.0
            if found:
                wait_start = time.monotonic()
                try:
                    handle, waiting_ms = guidance_git._acquire(repo)
                except _LockBusy:
                    # Another save holds the guidance lock; the next save's own sweep picks the rest up.
                    logger.info(
                        "guidance sweep: {} changed paths seen, {} left for the next save, {:.0f} ms searching, "
                        "{:.0f} ms waiting for the lock, 0 ms holding the lock",
                        len(seen), len(found) + left, searching_ms, (time.monotonic() - wait_start) * 1000,
                    )
                    return [f"{len(found) + left} more changed guidance candidates wait for the next save."]
                held_start = time.monotonic()
                try:
                    with guidance_git._locked(handle):
                        # Under the lock, a file that now matches HEAD was recorded by a save that
                        # landed while we searched: drop it, so that save's author stands.
                        refound = set(guidance_git._changed(repo, [f":(literal){rel}" for rel in found]))
                        found = [rel for rel in found if rel in refound]
                        lines = sweep(repo, found, "guidance")
                finally:
                    held_ms = (time.monotonic() - held_start) * 1000
        logger.info(
            "guidance sweep: {} changed paths seen, {} left for the next save, {:.0f} ms searching, "
            "{:.0f} ms waiting for the lock, {:.0f} ms holding the lock",
            len(seen), left, searching_ms, waiting_ms, held_ms,
        )
        return lines + ([f"{left} more changed guidance candidates wait for the next save."] if left else [])
    except Exception as exc:  # the save stands; the sweep failure must still be visible
        logger.opt(exception=True).warning("guidance sweep failed")
        return [f"Guidance sweep failed: {exc}. Outside edits remain on disk and not in history. Report this."]
