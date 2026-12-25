"""Schema fragment for continuity_edit's immutable correction-learning facts."""

from __future__ import annotations

from core.correction_learning import CAUSES, NEW_WORK_SIGNALS, TERMINAL_OUTCOMES, TIERS

LEARNING_OPERATIONS = ("triage", "outcome")
LEARNING_OPERATION_FIELDS = {
    "triage": {
        "subject_key", "point", "tier", "went_wrong", "about", "cause", "new_work", "new_work_signal",
        "target_file", "serious_lowered_reason",
    },
    "outcome": {"subject_key", "point", "outcome", "reason", "lesson_id", "workflow_version", "instruction_file"},
}
# ``went_wrong`` is owed for three tiers, which ``core.correction_point_fields`` refuses in words that are
# enough to send the call again. Listed here it would be refused by name only.
LEARNING_REQUIRED_FIELDS = {
    "triage": ("subject_key", "tier"),
    "outcome": ("subject_key", "outcome"),
}
LEARNING_OPERATION_DESCRIPTION = (
    "triage records one immutable correction triage fact; outcome records its one terminal outcome. "
)
LEARNING_FIELD_SCHEMAS: dict[str, dict[str, object]] = {
    "subject_key": {
        "type": "string", "minLength": 1,
        "description": "The immutable correction subject named by the correction note.",
    },
    "point": {
        "type": "integer", "minimum": 1,
        "description": (
            "When the correction makes more than one point, this point's number: 1, 2, 3, in the order the "
            "person made them. The same number on its triage and its outcome. Leave it out when there is one point."
        ),
    },
    "tier": {
        "type": "string", "enum": list(TIERS),
        "description": "The System correction tier.",
    },
    "went_wrong": {
        "type": "string", "minLength": 1,
        "description": (
            "Required for a note, miss or serious; for instruction, only when a call of yours did go wrong; omit "
            "for not_correction. The call you made that went wrong, in one sentence, naming no person or "
            "organization. If you can't tell which call, say what came out wrong and that you can't tell."
        ),
    },
    "about": {
        "type": "array",
        "items": {
            "type": "object", "additionalProperties": False, "required": ["task_id"],
            "properties": {"task_id": {"type": "string"}, "step_id": {"type": "string"}},
        },
        "description": (
            "The tasks this point is about, each by `task_id`. For work that ran as a workflow run, give the run's "
            "id, and add `step_id`, the step's own id in the plan, only when you can tell which step the wrong call "
            "was made in. Several tasks are fine. Leave `about` out when you can't tell which task."
        ),
    },
    "cause": {
        "type": "string", "enum": list(CAUSES),
        "description": "The first matching System correction cause. Required for a miss or serious; omit for not_correction.",
    },
    "new_work": {
        "type": "string", "enum": ["yes", "no"],
        "description": "Required for every tier but not_correction, which records only its tier.",
    },
    "new_work_signal": {
        "type": "string", "enum": list(NEW_WORK_SIGNALS),
        "description": "Required when new_work is yes; omitted otherwise.",
    },
    "target_file": {
        "type": "string", "minLength": 1,
        "description": "A file loaded in this turn that the correction changes. Omit when none was loaded or changed.",
    },
    "serious_lowered_reason": {
        "type": "string", "minLength": 1,
        "description": "Why an automatically proposed Serious tier was lowered, if applicable.",
    },
    "outcome": {
        "type": "string", "enum": list(TERMINAL_OUTCOMES),
        "description": "How the correction ended: fixed, instruction, watch, lesson, workflow, or dropped (dropped requires reason).",
    },
    "lesson_id": {
        "type": "string", "minLength": 1,
        "description": "The lesson that carries the correction; use with outcome lesson.",
    },
    "workflow_version": {
        "type": "string", "minLength": 1,
        "description": "The workflow version that carries the correction; use with outcome workflow.",
    },
    "instruction_file": {
        "type": "string", "minLength": 1,
        "description": (
            "The file you wrote this point's instruction into, once it is written. Leave it out if you wrote none."
        ),
    },
}
