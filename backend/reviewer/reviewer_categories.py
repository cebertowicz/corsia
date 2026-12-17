"""Finding category taxonomy for the LLM code reviewer."""

from __future__ import annotations

APPROACH_CHURN_CATEGORY = "review-process/approach-churn"

VALID_CATEGORIES: tuple[str, ...] = (
    "anti-pattern/memorializing",
    "anti-pattern/reactive-guard",
    "anti-pattern/no-search-before-create",
    "anti-pattern/hardcoded-model-name",
    "anti-pattern/multi-branch-anchor",
    "anti-pattern/annotate-drift",
    "anti-pattern/hardcoded-user-name",
    "anti-pattern/memorial-kpi",
    "architecture/subsystem-conflict",
    "architecture/dependency-cycle",
    # No architecture/loc-budget: the file-size ratchet measures LOC budgets
    # deterministically and blocks on its own check. A second, unauthoritative
    # LLM opinion on the same rule added no enforcement and 8 of 90 recent
    # gate-blocking flags.
    "architecture/prompt-in-logic",
    "test-gap/missing-unit",
    "test-gap/missing-integration",
    "test-gap/missing-edge-case",
    "naming/convention",
    "naming/misleading",
    "security/secret-exposure",
    "security/path-traversal",
    "security/injection",
    "security/auth-bypass",
    "security/permission-boundary",
    "performance/n-plus-one",
    "performance/blocking-in-async",
    "performance/memory-pressure",
    "performance/cache-prefix-break",
    "correctness/logic-error",
    "correctness/race-condition",
    "correctness/silent-error",
    "style/readability",
    "style/dead-code",
    APPROACH_CHURN_CATEGORY,
    # Standards-contract violations — cite the obligation ID (EAS#/PS#/UX#/C#)
    # in ``cited_section``. Block/Flag/Nit reuse the existing severities 1:1.
    "standards/eng-arch",
    "standards/product",
    "standards/ux-ia",
    "standards/copy",
    # PRD-conformance — the diff vs the applicable approved PRD §0.0. Cite the
    # PRD requirement ID (e.g. CONNECTIONS-FR1.1) in ``cited_section``, or the
    # PRD slug + §0.0 heading when no stable ID exists.
    "prd-conformance/missing-requirement",
    "prd-conformance/drift",
    "prd-conformance/scope-creep",
)

# A maintainer adds it to approve the automated review of a fork pull request head.
LABEL_REVIEW = "review"

STATUS_CHECK_CONTEXT = "qa/llm-reviewer"
STATUS_PRESENCE_CONTEXT = "qa/llm-reviewer-present"
