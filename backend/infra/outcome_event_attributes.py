"""Per-event attribute allowlists for ``outcome_events``.

The allowlist, not the sanitizer, is the control: each event name declares the
ids, counts and enums its attributes may carry, and everything else is dropped
and counted. Values that survive then pass the one canonical redactor,
``host_access.credential_sanitizer.sanitize_credential_data``; there is no
second redactor here. An event name with no entry keeps no attributes.

Registered so far: the test seed and the GitHub receipt mapping (spine §3.2,
events/connectors/github_outcomes.py); each later intake adds its own names
beside them.

An attribute whose value falls outside its registered set is dropped and counted,
never rewritten into a plausible-looking substitute: the row keeps no such attribute
and the event name's ``attribute_dropped`` total grows. That count is an aggregate
loss signal per event name — it does not record which row, or which value, was lost.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from core.carry_in_facts import (
    CLAIMED as CARRY_IN_CLAIMED, COVERAGE as CARRY_IN_COVERAGE,
    COVERAGE_REASONS as CARRY_IN_COVERAGE_REASONS, PENDING as CARRY_IN_PENDING,
    RESULT as CARRY_IN_RESULT, RETIRE_REASONS as CARRY_IN_RETIRE_REASONS,
    RETIRED as CARRY_IN_RETIRED, SAVED as CARRY_IN_SAVED,
    SAVED_PROCESSED as CARRY_IN_SAVED_PROCESSED, VERDICTS as CARRY_IN_VERDICTS,
    WAITING as CARRY_IN_WAITING, WAITING_REASONS as CARRY_IN_WAITING_REASONS,
)
from core.corrections_recording import (
    CORRECTION_EVENT,
    FACT_KEYS as CORRECTION_FACT_KEYS,
    LABELS as CORRECTION_LABELS,
)
from core.lesson_gate import EVENT as LESSON_GATE_EVENT
from core.machinery_cost import BUCKETS as MACHINERY_BUCKETS, RECORD_EVENT as MACHINERY_RECORD_EVENT
from core.size_rating import BASES, FACT_KEYS, SIZE_CLASSES, SIZE_EVENT
from core.usage_fields import ENUMS as USAGE_ENUMS
from core.usage_fields import PATTERNS as USAGE_PATTERNS
from core.usage_fields import USAGE_EVENT
from doceditor.health_record_attributes import INSTALL_WIDE_EVENTS  # noqa: F401 - re-exported for the KPI read
from doceditor.health_record_attributes import attributes as document_health_attributes
from host_access.credential_sanitizer import contains_credential, sanitize_credential_data
from infra.ask_place_event_attributes import attributes as ask_place_attributes
from infra.correction_event_attributes import attributes as correction_point_attributes
from infra.outcome_event_input import OutcomeInputRefusal

MAX_ATTRIBUTES_BYTES = 4 * 1024
_ID_RE = re.compile(r"[A-Za-z0-9_.:#/@+-]{1,200}")
# GitHub App bot logins add `[bot]` to the app slug. Only `author_login`
# accepts that suffix; owner claims, SHAs and keys retain the opaque-token shape.
_BOT_LOGIN_RE = re.compile(r"[A-Za-z0-9_.:#/@+-]{1,194}\[bot\]")


@dataclass(frozen=True)
class AttributeSpec:
    """One allowed attribute: an ``id``, a ``login``, a non-negative ``count``, an ``enum``, a ``pattern`` or ``id_records``."""

    kind: str
    values: frozenset[str] = frozenset()
    max_chars: int = 0
    pattern: str = ""
    required: str = ""

    def accepts(self, value: Any) -> bool:
        """Whether ``value`` is a legal value for this attribute."""
        if self.kind == "count":
            return isinstance(value, int) and not isinstance(value, bool) and value >= 0
        if self.kind == "num":
            return (
                isinstance(value, (int, float)) and not isinstance(value, bool)
                and value >= 0 and value == value and value not in (float("inf"), float("-inf"))
                and round(value, 6) == value
            )
        if self.kind == "login":
            return (
                isinstance(value, str)
                and bool(_ID_RE.fullmatch(value) or _BOT_LOGIN_RE.fullmatch(value))
                and not contains_credential(value)
            )
        if self.kind == "id":
            return (
                isinstance(value, str) and _ID_RE.fullmatch(value) is not None
                and not contains_credential(value)
            )
        if self.kind == "pattern":
            return isinstance(value, str) and re.fullmatch(self.pattern, value) is not None
        if self.kind == "text":
            return (
                isinstance(value, str) and bool(value.strip())
                and len(value) <= self.max_chars and "\x00" not in value
                and not contains_credential(value)
            )
        if self.kind == "id_records":
            return isinstance(value, list) and all(
                isinstance(record, dict) and self.required in record
                and record.keys() <= {self.required, *self.values}
                and all(id_attr().accepts(item) for item in record.values())
                for record in value
            )
        return isinstance(value, str) and value in self.values


def id_attr() -> AttributeSpec:
    """An opaque identifier: a short token of letters, digits and ``_.:#/@+-``."""
    return AttributeSpec("id")


def login_attr() -> AttributeSpec:
    """A GitHub account login: the opaque token shape, or a bot's ``<slug>[bot]``."""
    return AttributeSpec("login")


def count_attr() -> AttributeSpec:
    """A non-negative integer."""
    return AttributeSpec("count")


def enum_attr(*values: str) -> AttributeSpec:
    """One of a fixed set of strings."""
    return AttributeSpec("enum", frozenset(values))


def pattern_attr(pattern: str) -> AttributeSpec:
    """A string that fully matches ``pattern``; the module that defines the field owns the pattern."""
    return AttributeSpec("pattern", pattern=pattern)


def id_records_attr(required: str, *optional: str) -> AttributeSpec:
    """A list of records of opaque ids: ``required`` in each, ``optional`` where known, no other key."""
    return AttributeSpec("id_records", frozenset(optional), required=required)


def text_attr(max_chars: int) -> AttributeSpec:
    """A bounded, credential-free text field for an explicitly registered fact."""
    return AttributeSpec("text", max_chars=max_chars)


# A bounded union of documented workflow triggers and observed API values, including
# `dynamic`. Unknown values are dropped and counted; `none` means an absent key.
_ACTIONS_TRIGGER_EVENTS = frozenset({
    "branch_protection_rule", "check_run", "check_suite", "create", "delete",
    "deployment", "deployment_status", "discussion", "discussion_comment",
    "dynamic", "fork", "gollum", "image_version", "issue_comment", "issues",
    "label", "merge_group", "milestone", "none", "page_build", "public",
    "pull_request", "pull_request_review", "pull_request_review_comment",
    "pull_request_target", "push", "registry_package", "release",
    "repository_dispatch", "schedule", "status", "watch", "workflow_call",
    "workflow_dispatch", "workflow_run",
})

# GitHub check conclusions shared by run and suite rows; `none` is our absent-key sentinel.
_CONCLUSION_VALUES = (
    "success", "failure", "neutral", "cancelled", "timed_out",
    "action_required", "startup_failure", "stale", "skipped", "none",
)


_PR_ATTRS = {
    "repo": id_attr(), "pr": id_attr(), "base_ref": id_attr(), "head_sha": id_attr(),
}
# Observed and unverified: who opened the PR and what owner its body declares.
# The author is a GitHub login, which a bot writes with its `[bot]` suffix; the
# declared owner stays on the opaque-token shape because it comes from body text.
_PR_DECLARATION_ATTRS = {
    "author_login": login_attr(), "declared_owner_id": id_attr(),
    "declaration_count": count_attr(),
}
PRIORITY_VALUES = ("p0", "p1", "p2", "p3")
ISSUE_KIND_VALUES = ("bug", "feature", "enhancement", "documentation", "spec-update")

_ISSUE_ATTRS = {
    "repo": id_attr(), "issue": id_attr(), "label_count": count_attr(),
    "lane": id_attr(), "lane_count": count_attr(),
    "priority": enum_attr(*PRIORITY_VALUES),
    "kind": enum_attr(*ISSUE_KIND_VALUES),
}

# A label change names the one label changed (a label may hold spaces, so text, not id)
# and the login that changed it; the item's whole label set stays out of the row.
_LABEL_CHANGE_ATTRS = {"label": text_attr(100), "actor": login_attr()}

_ASSOCIATION = enum_attr(
    "OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR",
    "FIRST_TIMER", "MANNEQUIN", "NONE",
)
_PR_REPLY_ATTRS = {
    "repo": id_attr(), "pr_number": id_attr(), "head_sha": id_attr(),
    "author_login": login_attr(), "author_association": _ASSOCIATION,
    "pr_author_login": login_attr(), "pr_author_association": _ASSOCIATION,
    "has_reviewer_marker": enum_attr("yes", "no"),
    "minutes_since_pr_created": count_attr(),
}
_REVIEW_ATTRS = {
    **_PR_REPLY_ATTRS, "review_id": id_attr(), "commit_id": id_attr(),
    "state": enum_attr("approved", "changes_requested", "commented", "dismissed", "pending"),
}

ATTRIBUTE_ALLOWLISTS: dict[str, dict[str, AttributeSpec]] = {
    **document_health_attributes(id_attr, enum_attr, lambda: AttributeSpec("num"), count_attr),
    **ask_place_attributes(id_attr, enum_attr, pattern_attr),
    MACHINERY_RECORD_EVENT: {
        **{f"{prefix}_{bucket}": count_attr() for prefix in ("c", "b") for bucket in MACHINERY_BUCKETS},
        "skill_count": count_attr(), "skill_bytes": count_attr(),
        "fresh_tokens": pattern_attr(r"-?[0-9]+"),
    },
    "test.outcome.recorded": {
        "ref_id": id_attr(),
        "count": count_attr(),
        "result": enum_attr("ok", "failed"),
    },
    # GitHub receipt mapping (spine §3.2); see events/connectors/github_outcomes.py.
    "github.pr.opened": {
        **_PR_ATTRS, **_PR_DECLARATION_ATTRS,
        "head_ref": id_attr(), "draft": enum_attr("yes", "no"),
    },
    "github.pr.ready": {"repo": id_attr(), "pr": id_attr(), "minutes_since_pr_created": count_attr()},
    "github.pr.drafted": {"repo": id_attr(), "pr": id_attr()},
    "github.status": {"repo": id_attr(), "sha": id_attr(), "context": text_attr(255),
                      "state": enum_attr("error", "failure", "pending", "success")},
    "github.release.published": {"repo": id_attr(), "tag": text_attr(255),
                                 "prerelease": enum_attr("yes", "no"), "draft": enum_attr("yes", "no")},
    "github.pr.pushed": {**_PR_ATTRS, "before_sha": id_attr()},
    "github.pr.reopened": {**_PR_ATTRS},
    "github.pr.closed": {**_PR_ATTRS},
    "github.pr.retargeted": {**_PR_ATTRS, "base_from": id_attr()},
    "github.pr.labeled": {"repo": id_attr(), "pr": id_attr(), "head_sha": id_attr(),
                          "label_count": count_attr(), **_LABEL_CHANGE_ATTRS},
    "github.pr.unlabeled": {"repo": id_attr(), "pr": id_attr(), "head_sha": id_attr(),
                            "label_count": count_attr(), **_LABEL_CHANGE_ATTRS},
    "github.pr.merged": {
        **_PR_ATTRS, **_PR_DECLARATION_ATTRS,
        "head_ref": id_attr(), "merge_sha": id_attr(), "minutes_since_opened": count_attr(),
        "reverts_sha": id_attr(), "reverts_pr": id_attr(),
    },
    "github.pr.introduced_by": {
        "repo": id_attr(), "pr": id_attr(), "introduced_by_pr": id_attr(),
        "confidence": enum_attr("stated"),
    },
    "github.pr.closes_issue": {
        "repo": id_attr(), "pr": id_attr(), "issue_repo": id_attr(),
        "issue": id_attr(), "confidence": enum_attr("stated"),
    },
    "github.workflow_run.completed": {
        "repo": id_attr(), "run_id": id_attr(), "attempt": count_attr(),
        "workflow_id": id_attr(), "head_sha": id_attr(), "head_branch": id_attr(),
        "pr": id_attr(), "pr_count": count_attr(),
        "event": enum_attr(*_ACTIONS_TRIGGER_EVENTS),
        "conclusion": enum_attr(*_CONCLUSION_VALUES),
    },
    "github.check_suite.completed": {
        "repo": id_attr(), "suite_id": id_attr(), "head_sha": id_attr(),
        "pr": id_attr(), "head_branch": id_attr(), "app": id_attr(),
        "pr_count": count_attr(),
        "conclusion": enum_attr(*_CONCLUSION_VALUES),
    },
    # CI jobs and check runs (events/connectors/github_ci_outcomes.py). Names are text, not ids:
    # they hold spaces and parentheses. Runner labels are one bounded, sorted, comma-joined
    # text, and the two check-run times are ids (the id shape admits an ISO timestamp).
    "github.workflow_job.completed": {
        "repo": id_attr(), "run_id": id_attr(), "job_id": id_attr(), "run_attempt": count_attr(),
        "name": text_attr(200), "workflow_name": text_attr(200), "head_sha": id_attr(),
        "runner_labels": text_attr(200), "conclusion": enum_attr(*_CONCLUSION_VALUES),
        "queue_seconds": count_attr(),
    },
    "github.check_run.completed": {
        "repo": id_attr(), "check_run_id": id_attr(), "name": text_attr(200),
        "head_sha": id_attr(), "conclusion": enum_attr(*_CONCLUSION_VALUES),
        "started_at": id_attr(), "completed_at": id_attr(),
    },
    # Reviews and comments (events/connectors/github_reply_outcomes.py): logins, an author
    # association, ids, a state, a path, minutes and a yes/no marker flag; never a body.
    # A path is bounded at Linux's PATH_MAX (4096), so a real repository path is never dropped.
    "github.pr.review.submitted": {**_REVIEW_ATTRS},
    "github.pr.review.dismissed": {**_REVIEW_ATTRS},
    "github.pr.review_comment.created": {
        **_PR_REPLY_ATTRS, "comment_id": id_attr(), "commit_id": id_attr(),
        "path": text_attr(4096), "in_reply_to_id": id_attr(),
    },
    "github.pr.comment.created": {**_PR_REPLY_ATTRS, "comment_id": id_attr()},
    "github.issue.comment.created": {
        "repo": id_attr(), "issue_number": id_attr(), "comment_id": id_attr(),
        "author_login": login_attr(), "author_association": _ASSOCIATION,
        "issue_author_login": login_attr(), "issue_author_association": _ASSOCIATION,
        "minutes_since_issue_created": count_attr(),
    },
    # Estimated outcome size; core/size_rating.py owns the fact's keys, enums and
    # meaning. Ids, counts and enums only: no task text or hours.
    SIZE_EVENT: {
        **{key: id_attr() for key in FACT_KEYS},
        "node_revision": count_attr(),
        "basis": enum_attr(*BASES),
        "size_class": enum_attr(*SIZE_CLASSES),
    },
    # This install's weekly usage summary (core/usage_fields.py): the closed field list, no identity.
    USAGE_EVENT: {
        **{key: pattern_attr(pattern) for key, pattern in USAGE_PATTERNS.items()},
        **{key: enum_attr(*values) for key, values in USAGE_ENUMS.items()},
    },
    # Local correction classifications retain only versioned result metadata,
    # never source-message text or an LLM explanation.
    CORRECTION_EVENT: {
        **{key: id_attr() for key in CORRECTION_FACT_KEYS if key not in {"label", "threshold", "truncated", "original_tokens"}},
        "label": enum_attr(*CORRECTION_LABELS),
        "threshold": id_attr(),
        "truncated": enum_attr("true", "false"),
        "original_tokens": count_attr(),
    },
    # The lesson gate's refusals, accepted placed lessons, and completed-save observations.
    # Only accepted placement carries a decision, so reports never treat observations as lessons.
    LESSON_GATE_EVENT: {
        "result": enum_attr("refused", "accepted", "observed"),
        "reason": enum_attr("fields", "widens", "verbatim", "lesson-outside-placement", "rewording", "stewardship"),
        "verdict": enum_attr("written", "proposed", "trial", "save"),
        "fields": text_attr(80), "decision": text_attr(300), "widens": id_attr(),
        "items_before": count_attr(), "items_after": count_attr(),
    },
    # C1 carry-in facts (core/carry_in_facts.py): ids, hashes, state and counts,
    # never case text or transcripts. Every fact names its identity.
    CARRY_IN_SAVED: {"identity": id_attr(), "commit": id_attr(), "target_path": text_attr(500)},
    CARRY_IN_SAVED_PROCESSED: {"identity": id_attr(), "pending": count_attr()},
    CARRY_IN_PENDING: {
        "identity": id_attr(), "lesson_id": id_attr(), "behavioral_sha256": id_attr(),
        "case_sha256": id_attr(), "owner_thread_id": id_attr(), "target_commit": id_attr(),
        "lesson_path": text_attr(500), "target_path": text_attr(500), "delivery_sha256": id_attr(),
    },
    CARRY_IN_CLAIMED: {"identity": id_attr(), "model": text_attr(300), "boot": id_attr()},
    CARRY_IN_WAITING: {"identity": id_attr(), "reason": enum_attr(*CARRY_IN_WAITING_REASONS)},
    CARRY_IN_RESULT: {
        "identity": id_attr(), "verdict": enum_attr(*CARRY_IN_VERDICTS),
        "baseline_failures": count_attr(), "candidate_passes": count_attr(),
        "samples_completed": count_attr(),
    },
    CARRY_IN_RETIRED: {"identity": id_attr(), "reason": enum_attr(*CARRY_IN_RETIRE_REASONS)},
    CARRY_IN_COVERAGE: {
        "identity": id_attr(), "reason": enum_attr(*CARRY_IN_COVERAGE_REASONS),
        "samples_completed": count_attr(),
    },
    # Saved targets are closed by the same append-only fact sequence, not a retry queue.
    **correction_point_attributes(id_attr, enum_attr, count_attr, text_attr, id_records_attr),
    "github.issue.opened": {**_ISSUE_ATTRS},
    "github.issue.assigned": {"repo": id_attr(), "issue": id_attr(), "assignee_login": login_attr(),
                              "minutes_since_issue_created": count_attr()},
    "github.issue.labeled": {**_ISSUE_ATTRS, **_LABEL_CHANGE_ATTRS, "minutes_since_opened": count_attr()},
    "github.issue.unlabeled": {**_ISSUE_ATTRS, **_LABEL_CHANGE_ATTRS, "minutes_since_opened": count_attr()},
    "github.issue.reopened": {**_ISSUE_ATTRS, "actor": login_attr(), "minutes_since_opened": count_attr()},
    "github.issue.closed": {
        **_ISSUE_ATTRS, "state_reason": enum_attr("completed", "not_planned", "reopened", "duplicate"),
    },
    # Immutable verdict records use bounded serialized details rather than a
    # second table.  The engine writes these only while its switch is enabled.
    "measurement.verdict.planned": {"plan": text_attr(2_000)},
    "measurement.verdict.reached": {
        "verdict": enum_attr("keep", "revert"),
        "reason": text_attr(200), "detail": text_attr(2_000),
    },
}


def filter_attributes(
    event_name: str, attributes: dict[str, Any] | None,
    declared: dict[str, AttributeSpec] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Return (kept, dropped keys): allowlisted valid values only, sanitized.

    ``declared`` is a declared measure event's own specs, passed in by admission; without it the
    event's built-in allowlist applies, so what is kept never depends on what has been loaded.

    Raises ``OutcomeInputRefusal`` (a ``ValueError``) at the kept-attribute 4 KiB guard.

    An attribute outside a registered set is dropped, never rewritten into a
    substitute. Its key name comes back to the caller here, and the store turns that
    into one ``attribute_dropped`` total per event name: an aggregate loss signal.
    Which row lost the value, and what the value was, is recorded nowhere, so inside
    a row a dropped enum value is simply absent — only the moving counter says that
    anything was dropped at all.
    """
    allowed = declared if declared is not None else ATTRIBUTE_ALLOWLISTS.get(event_name, {})
    kept: dict[str, Any] = {}
    dropped: list[str] = []
    for key, value in (attributes or {}).items():
        spec = allowed.get(key) if isinstance(key, str) else None
        if spec is None or not spec.accepts(value):
            dropped.append(str(key))
        else:
            kept[key] = value
    kept = sanitize_credential_data(kept)
    if len(json.dumps(kept, separators=(",", ":")).encode("utf-8")) > MAX_ATTRIBUTES_BYTES:
        raise OutcomeInputRefusal(f"attributes for {event_name!r} exceed {MAX_ATTRIBUTES_BYTES} bytes")
    return kept, dropped
