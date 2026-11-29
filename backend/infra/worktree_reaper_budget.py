"""Shared per-trigger worktree reaper budget."""

from dataclasses import dataclass, field
import time

MAX_REMOVALS_PER_RUN = 100
# Hang guard, not a speed reading: expiry defers the rest to the next pass.
RUN_BUDGET_SECONDS = 600.0


@dataclass
class RunBudget:
    """Per-run caps shared by every repository in one trigger."""

    removals_left: int = MAX_REMOVALS_PER_RUN
    deadline: float = field(default_factory=lambda: time.monotonic() + RUN_BUDGET_SECONDS)

    def exhausted(self) -> bool:
        return self.removals_left <= 0 or time.monotonic() >= self.deadline

    def reason(self) -> str | None:
        if self.removals_left <= 0:
            return "removals"
        if time.monotonic() >= self.deadline:
            return "deadline"
        return None
