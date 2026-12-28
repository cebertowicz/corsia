"""Host-access lease limits, states and errors, shared by the lease store and its callers."""

from __future__ import annotations

from typing import Final


NONTERMINAL_STATES = frozenset(
    {"reviewing", "awaiting_user", "activating", "active"}
)
TERMINAL_STATES = frozenset({"expired", "revoked", "blocked", "rejected"})
_APPLICATION_VERSION = 4
MAX_LEASE_DURATION_SECONDS: Final[int] = 30 * 60
MAX_PURPOSE_CHARS = 2000
MAX_PLAN_STEPS = 20
MAX_PLAN_STEP_CHARS = 1000
MAX_RISK_FIELD_CHARS = 2000
MAX_POLICY_EXCEPTIONS = 8
MAX_POLICY_EXCEPTION_REASON_CHARS = 1000
MAX_POLICY_EXCEPTION_REPO_NAME_CHARS = 255
#: Saved items one application may list; bounds the per-name checks and the list the person reads, as MAX_PLAN_STEPS does the plan.
MAX_SAVED_ITEMS = 20
POLICY_EXCEPTION_KINDS = (
    "branch_pinning",
    "protected_base_checkout",
)
MAX_REVIEWER_MODEL_CHARS = 500
MAX_TERMINAL_REASON_CHARS = 2000
MAX_TOOL_NAME_CHARS = 200
#: One action's whole review record, so a reviewer can read all of it before a permit.
MAX_ACTION_DESCRIPTOR_CHARS = 16_000
ACTION_PERMIT_TTL_SECONDS = 10


class LeaseError(RuntimeError):
    """Base class for durable lease failures."""


class LeaseValidationError(LeaseError):
    """The submitted application is not reviewable."""


class LeaseConflictError(LeaseError):
    """A state, revision, hash, or concurrent application conflicts."""


class LeaseNotFoundError(LeaseError):
    """The lease does not exist for the authoritative user."""


class LeaseLineageError(LeaseError):
    """Canonical spawned-by lineage cannot be proven safely."""
