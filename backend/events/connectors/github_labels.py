"""What a person reads for GitHub's events and facts where a rule is shown to them.

Declared data for the GitHub manifest's ``label``, ``event_labels``, ``fact_labels``, ``fact_phrases`` and
``value_labels`` (``events.connectors.readable``). A fact left out here shows its own name.
"""

from __future__ import annotations

from typing import Any

#: GitHub's ``author_association`` codes in words, after GitHub's own definitions (CommentAuthorAssociation in its
#: public GraphQL schema). A code not here shows as GitHub sends it.
ROLES = {
    "OWNER": "owner",
    "MEMBER": "member of the organization that owns it",
    "COLLABORATOR": "invited collaborator",
    "CONTRIBUTOR": "past contributor",
    "FIRST_TIME_CONTRIBUTOR": "first-time contributor",
    "FIRST_TIMER": "new to GitHub",
    "MANNEQUIN": "placeholder for an unclaimed account",
    "NONE": "none",
}


def _role(value: Any, _db: Any) -> str | None:
    return ROLES.get(value) if isinstance(value, str) else None


LABELS = {
    "label": "GitHub",
    "event_labels": {
        "pr.opened": "a pull request is opened",
        "pr.synchronize": "a pull request gets new commits",
        "pr.ready_for_review": "a pull request is marked ready for review",
        "pr.labeled": "a pull request gets a label",
        "pr.unlabeled": "a pull request loses a label",
        "pr.reopened": "a pull request is reopened",
        "pr.merged": "a pull request is merged",
        "pr.closed": "a pull request is closed without merging",
        "issue.opened": "an issue is opened",
        "issue.closed": "an issue is closed",
        "issue.reopened": "an issue is reopened",
        "issue.labeled": "an issue gets a label",
        "issue.unlabeled": "an issue loses a label",
        "issue.edited": "an issue is edited",
        "issue_comment.created": "a comment is posted on an issue or pull request",
        "issue_comment.edited": "a comment on an issue or pull request is edited",
        "pr_comment.created": "a comment is posted on a pull request’s changes",
        "pr_comment.edited": "a comment on a pull request’s changes is edited",
        "review.submitted": "a pull request review is submitted",
        "review.edited": "a pull request review is edited",
        "head.checks_completed": "all checks finish on a pull request’s latest commit",
        "check.completed": "a set of checks finishes on a commit",
    },
    "fact_labels": {
        "repo": "the repository",
        "branch": "branch",
        "head_branch": "branch",
        "pr_number": "pull request number",
        "issue_number": "issue number",
        "author": "author",
        "pr_author_login": "pull request’s author",
        "author_association": "author’s role in the repository",
        "actor": "who made the change",
        "label": "label",
        "labels": "any of its labels",
        "draft": "draft",
        "conclusion": "result",
        "state": "review state",
        "state_reason": "reason closed",
        "path": "file",
    },
    "fact_phrases": {"draft": ("it’s a draft", "it isn’t a draft")},
    "value_labels": {"author_association": _role},
}
