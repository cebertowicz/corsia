"""The declared attributes of a correction point's triage and outcome (``core.correction_learning``).

Kept here, beside the allowlist that spreads them in (``infra.outcome_event_attributes``).
"""

from __future__ import annotations

from core.correction_learning import (
    CAUSES, NEW_WORK_SIGNALS, OUTCOME_EVENT, TERMINAL_OUTCOMES, TIERS, TRIAGE_EVENT,
)


def attributes(id_attr, enum_attr, count_attr, text_attr, id_records_attr):
    return {
        # ``point`` is on every fact written since facts had points, so one without it is older and
        # never had ``went_wrong`` or ``about`` to give. ``about`` is empty when the agent could not tell.
        # ``went_wrong`` is one sentence and ``instruction_file`` one path: each has the 500 characters the
        # reason and the path beside it already had.
        TRIAGE_EVENT: {
            "point": count_attr(),
            "tier": enum_attr(*TIERS), "cause": enum_attr(*CAUSES),
            "went_wrong": text_attr(500), "about": id_records_attr("task_id", "step_id"),
            "new_work": enum_attr("yes", "no"),
            "new_work_signal": enum_attr(*NEW_WORK_SIGNALS), "target_file": text_attr(500),
            "serious_proposed": enum_attr("yes", "no"), "serious_lowered_reason": text_attr(500),
        },
        OUTCOME_EVENT: {
            "point": count_attr(),
            "outcome": enum_attr(*TERMINAL_OUTCOMES), "reason": text_attr(500),
            "lesson_id": id_attr(), "workflow_version": id_attr(), "instruction_file": text_attr(500),
        },
    }
