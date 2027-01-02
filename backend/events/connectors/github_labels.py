"""What a person reads for GitHub's events and facts where a rule is shown to them.

Declared data for the GitHub manifest's ``label``, ``event_labels``, ``fact_labels``, ``fact_phrases`` and
``value_labels`` (``events.connectors.readable``). A fact left out here shows its own name.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: GitHub's ``author_association`` codes in words, after GitHub's own definitions (CommentAuthorAssociation in its
#: public GraphQL schema). A code not here shows as GitHub sends it.
ROLES = {
    "OWNER": "the owner",
    "MEMBER": "a member of the organization that owns it",
    "COLLABORATOR": "an invited collaborator",
    "CONTRIBUTOR": "a past contributor",
    "FIRST_TIME_CONTRIBUTOR": "a first-time contributor",
    "FIRST_TIMER": "someone new to GitHub",
    "MANNEQUIN": "a placeholder for an unclaimed account",
    "NONE": "none",
}


def _roles(values: Mapping[str, list[Any]], _db: Any) -> dict[str, dict[str, str]]:
    roles = {value: ROLES[value] for value in values.get('author_association', [])
             if isinstance(value, str) and value in ROLES}
    return {'author_association': roles} if roles else {}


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
        "branch": "the branch",
        "head_branch": "the branch",
        "pr_number": "the pull request number",
        "issue_number": "the issue number",
        "author": "the author",
        "pr_author_login": "the pull request’s author",
        "author_association": "the author’s role in the repository",
        "actor": "the person who made the change",
        "label": "the label",
        "labels": "any of its labels",
        "draft": "draft",
        "conclusion": "the result",
        "state": "the review state",
        "state_reason": "the reason it was closed",
        "path": "the file",
    },
    "fact_phrases": {"draft": ("it’s a draft", "it isn’t a draft")},
    "value_labels": _roles,
}
