"""The effort level a thread's turn runs at."""

from __future__ import annotations

from infra.input_render import PreparedBatch
from infra.thread_input_types import ClaimedBatch, batch_option


def turn_effort(batch: ClaimedBatch, prepared: PreparedBatch) -> str | None:
    """The per-send level, else a worker's saved level for a harness that launches with it.

    A worker is a thread an agent started. Its level is chosen once at creation, so a
    wake or a restart of its Claude Code or Codex process runs at it, not at the default.
    Every other thread keeps the per-send level only.
    """
    sent = batch_option(batch, "reasoning_effort")
    if sent is not None or not prepared.is_subagent or prepared.provider not in ("cc", "codex"):
        return sent
    row = prepared.thread_row
    return (row["reasoning_effort"] if "reasoning_effort" in row.keys() else None) or None
