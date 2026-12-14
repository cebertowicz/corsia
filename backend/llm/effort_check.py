"""Check a requested effort level against what dispatch would send for a model.

One rule: a level is refused exactly when CORSIA knows it would not reach the
model as named. The vocabulary is ``capabilities.reasoning_config`` of the
model's status row, the same field the model list shows an agent. For a Claude
Code or Codex model the level must also survive ``infra.effort.sent_as``
unchanged, because dispatch clamps to that runtime's own set.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

NOT_TAKEN = "not_taken"
WOULD_CHANGE = "would_change"
NO_LEVELS = "no_levels"

_HARNESS_RUNTIME = {"claude-code": "cc", "codex": "codex"}


@dataclass(frozen=True)
class EffortCheck:
    """``refusal`` is the whole sentence to return; ``note`` rides in the receipt."""

    refusal: str | None = None
    cause: str | None = None
    note: str | None = None

    @property
    def accepted(self) -> bool:
        return self.refusal is None


def _not_taken(model: str, effort: str, levels: list[str]) -> EffortCheck:
    return EffortCheck(
        cause=NOT_TAKEN,
        refusal=(
            f"Error: effort '{effort}' is not a level {model} takes. It takes: {', '.join(levels)}. "
            "Nothing was started. Send it again with one of these, or leave effort out to run at its usual level."
        ),
    )


def _would_change(model: str, effort: str, other: str, levels: list[str]) -> EffortCheck:
    return EffortCheck(
        cause=WOULD_CHANGE,
        refusal=(
            f"Error: {model} lists effort '{effort}', but CORSIA would run it as '{other}'. "
            f"Levels it runs as named: {', '.join(levels)}. Nothing was started. "
            "Send it again with one of these, or leave effort out."
        ),
    )


def _harness_check(model: str, runtime: str, effort: str, listed: list[str]) -> EffortCheck:
    from infra.effort import sent_as, valid_levels

    named = [level for level in (listed or valid_levels(runtime)) if sent_as(level, runtime) == level]
    if effort in named:
        return EffortCheck()
    if effort in listed:
        return _would_change(model, effort, sent_as(effort, runtime), named)
    return _not_taken(model, effort, named)


def check_effort(status_row: Mapping[str, Any], effort: str) -> EffortCheck:
    """Accept, accept with a note, or refuse ``effort`` for the model this status row describes."""
    model = str(status_row.get("id") or "this model")
    capabilities = status_row.get("capabilities") or {}
    config = capabilities.get("reasoning_config")
    config = config if isinstance(config, Mapping) else None
    listed = [str(v) for v in (config or {}).get("values") or []]
    runtime = _HARNESS_RUNTIME.get(str(status_row.get("connection") or ""))
    if runtime is not None:
        return _harness_check(model, runtime, effort, listed)
    if capabilities.get("reasoning_levels_unknown"):
        return EffortCheck(
            cause=NO_LEVELS,
            refusal=(
                f"Error: {model} takes no effort level (CORSIA has no list of its levels, so it sends none). "
                "Nothing was started. Send it again without effort."
            ),
        )
    if config is None:
        return _unconfirmed(model, effort)
    if config.get("type") == "boolean":
        return _no_levels(model)
    if config.get("type") == "effort_levels" and listed:
        return EffortCheck() if effort in listed else _not_taken(model, effort, listed)
    return _unconfirmed(model, effort)


def _no_levels(model: str) -> EffortCheck:
    return EffortCheck(
        cause=NO_LEVELS,
        refusal=(
            f"Error: {model} takes no effort level (its thinking is only on or off). "
            "Nothing was started. Send it again without effort."
        ),
    )


def _unconfirmed(model: str, effort: str) -> EffortCheck:
    return EffortCheck(note=f"{model} lists no effort levels, so CORSIA can't confirm '{effort}' applies.")
