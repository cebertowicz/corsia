"""Workspace-bound startup work that must not prevent the backend from serving."""

from __future__ import annotations

from pathlib import Path


def initialize_workspace(workspace: Path, logger) -> None:
    """Refresh workspace projections, sweep, repair knowledge headers, assign owners, then backfill."""
    from core.system_projection import ensure_system_projection
    from infra.guidance_git import startup_sweep
    from memory import knowledge_header_repair
    from registry import (
        finished_task_row_backfill,
        ownership_row_backfill,
        taskless_row_backfill,
    )
    from registry.shared_ownership_assignment import run_startup_assignment

    ensure_system_projection(workspace)
    startup_sweep(workspace)
    try:
        knowledge_header_repair.run_startup_repair()
    except Exception:
        logger.exception("knowledge header repair failed; retrying next start")
    try:
        run_startup_assignment(workspace)
    except Exception:
        logger.exception(
            "shared ownership assignment startup pass failed; retrying next start"
        )
    # In rule order: each pass reads what the one before it left.
    for label, backfill in (
        ("ownership assignment", ownership_row_backfill),
        ("finished-task", finished_task_row_backfill),
        ("taskless", taskless_row_backfill),
    ):
        try:
            backfill.run_startup_backfill()
        except Exception:
            logger.exception("%s pane-row backfill failed; retrying next start", label)
    from plans.public import run_plan_cap_startup_spill

    try:
        run_plan_cap_startup_spill()
    except Exception:
        logger.exception("plan cap first spill failed; retrying next start")
