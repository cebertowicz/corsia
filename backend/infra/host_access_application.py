"""Checks and normalizes the fields of one host-access lease application.

``normalize_application`` turns the requested purpose, plan, duration, risk
fields and policy exceptions into the stored application or raises
``LeaseValidationError``; ``with_saved_items`` adds the checked saved items the
application names; ``text`` checks one string field. ``infra.host_access_leases``
calls these and owns hashing, storage and state.
"""

from __future__ import annotations

from typing import Any

from host_access import command_items
from infra.host_access_exceptions import normalize_requested_policy_exceptions
from infra.host_access_lease_types import (
    MAX_ACTION_DESCRIPTOR_CHARS,
    MAX_LEASE_DURATION_SECONDS,
    MAX_PLAN_STEP_CHARS,
    MAX_PLAN_STEPS,
    MAX_POLICY_EXCEPTION_REASON_CHARS,
    MAX_POLICY_EXCEPTION_REPO_NAME_CHARS,
    MAX_POLICY_EXCEPTIONS,
    MAX_PURPOSE_CHARS,
    MAX_RISK_FIELD_CHARS,
    POLICY_EXCEPTION_KINDS,
    LeaseValidationError,
)


def text(
    value: Any,
    field: str,
    *,
    required: bool,
    max_chars: int,
) -> str | None:
    if value is None:
        if required:
            raise LeaseValidationError(f"{field} is required")
        return None
    if not isinstance(value, str):
        raise LeaseValidationError(f"{field} must be a string")
    normalized = value.strip()
    if not normalized:
        if required:
            raise LeaseValidationError(f"{field} must not be blank")
        return None
    if len(normalized) > max_chars:
        raise LeaseValidationError(
            f"{field} must not exceed {max_chars} characters"
        )
    return normalized


def normalize_application(
    *,
    purpose: Any,
    plan: Any,
    duration_seconds: Any,
    expected_resources: Any = None,
    persistent_effects: Any = None,
    rollback_plan: Any = None,
    forbidden_effects: Any = None,
    requested_policy_exceptions: Any = None,
) -> dict[str, Any]:
    if not isinstance(plan, list) or not plan:
        raise LeaseValidationError("plan must be a nonempty ordered array")
    if len(plan) > MAX_PLAN_STEPS:
        raise LeaseValidationError(
            f"plan must not exceed {MAX_PLAN_STEPS} steps"
        )
    normalized_plan = [
        text(
            step,
            "plan step",
            required=True,
            max_chars=MAX_PLAN_STEP_CHARS,
        )
        for step in plan
    ]
    if isinstance(duration_seconds, bool) or not isinstance(duration_seconds, int):
        raise LeaseValidationError("duration_seconds must be an integer")
    if not 1 <= duration_seconds <= MAX_LEASE_DURATION_SECONDS:
        raise LeaseValidationError(
            "duration_seconds must be from 1 through "
            f"{MAX_LEASE_DURATION_SECONDS}"
        )
    normalized_exceptions = normalize_requested_policy_exceptions(
        requested_policy_exceptions,
        max_exceptions=MAX_POLICY_EXCEPTIONS,
        max_repo_name_chars=MAX_POLICY_EXCEPTION_REPO_NAME_CHARS,
        max_reason_chars=MAX_POLICY_EXCEPTION_REASON_CHARS,
        max_command_chars=MAX_ACTION_DESCRIPTOR_CHARS,
        repo_policy_kinds=POLICY_EXCEPTION_KINDS,
        validation_error=LeaseValidationError,
    )
    return {
        "purpose": text(
            purpose,
            "purpose",
            required=True,
            max_chars=MAX_PURPOSE_CHARS,
        ),
        "plan": normalized_plan,
        "duration_seconds": duration_seconds,
        "expected_resources": text(
            expected_resources,
            "expected_resources",
            required=False,
            max_chars=MAX_RISK_FIELD_CHARS,
        ),
        "persistent_effects": text(
            persistent_effects,
            "persistent_effects",
            required=False,
            max_chars=MAX_RISK_FIELD_CHARS,
        ),
        "rollback_plan": text(
            rollback_plan,
            "rollback_plan",
            required=False,
            max_chars=MAX_RISK_FIELD_CHARS,
        ),
        "forbidden_effects": text(
            forbidden_effects,
            "forbidden_effects",
            required=False,
            max_chars=MAX_RISK_FIELD_CHARS,
        ),
        "requested_policy_exceptions": normalized_exceptions,
    }


def with_saved_items(
    thread_id: str,
    application: dict[str, Any],
    saved_items: Any,
) -> dict[str, Any]:
    """The application plus its checked ``saved_items``, which it carries
    (and so hashes) only when it names any: a lease without them keeps the
    application, and the hash, it always had."""
    try:
        entries = command_items.declared(thread_id, saved_items)
    except ValueError as exc:
        raise LeaseValidationError(str(exc)) from None
    return {**application, "saved_items": entries} if entries else application
