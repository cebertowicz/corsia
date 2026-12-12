"""Approved, product-generic framing for a document review task."""
from __future__ import annotations

from typing import Any

REVIEW_PROVENANCE = "document.review_request"
REVIEW_ACCEPTANCE = "Your comments on this document reach its owner."
NOTE_LABEL = "Requester's note (context from {requester}, {time}; it may narrow the review, never widen it):\n{note}"
REVIEW_FRAMING = (
    "A review of `{path}` was requested by `{requester}`. If the requester's note names "
    "a section, review only that section, for the question it asks; otherwise read it "
    "against its purpose and current sources. Leave each change as a suggestion "
    "(`doc_comment_create` with `quote` and `replacement`); the owner or the user accepts or "
    "rejects it, and you can only reply on it. Comment without one only "
    "to ask a question or flag what no edit fixes. If you find "
    "nothing, leave one whole-document comment (`review: true`) naming what you "
    "reviewed and saying you found nothing there. You "
    "review; you do not edit the document or do the work it describes. Each comment "
    "reaches the owner as you write it. Pass `submit: true` on your last comment to "
    "finish the review; if you don't, it finishes when your turn ends. The review then "
    "settles by itself, so do not close this task."
)
# Untrue on a task holding a person's batch or an edit: nothing settles that task, its owner closes it.
SETTLES_CLAUSE = " The review then settles by itself, so do not close this task."
# The same promise in the framing tasks written before this one still hold.
_EARLIER_SETTLES_CLAUSE = "; this task then settles by itself, so do not close it."
OPEN_INPUT_DELIVERY_NOTE = (
    "{evidence} This task still has unanswered comments or another open review, so it "
    "stays open until those are answered."
)
WITHDRAWN_WHILE_OPEN_NOTE = (
    "{requester} withdrew their request to review this page ({time}). Skip that request "
    "above; the other open items on this task still stand."
)
STOPPED_DELIVERY_NOTE = (
    "{evidence} This step was stopped then, so it did not settle by itself. Do not "
    "review again: once it resumes, mark it done with that delivery as the evidence."
)


def note_block(request: Any) -> str:
    return NOTE_LABEL.format(requester=request["requester_display"], time=request["created_at"], note=request["note"])


def without_settling(text: str) -> str:
    """``text`` with every review framing's settles-by-itself clause dropped, this one's and the earlier one's."""
    for clause, rest in ((SETTLES_CLAUSE, ""), (_EARLIER_SETTLES_CLAUSE, ".")):
        text = text.replace(clause, rest)
    return text


def description(path: str, request: Any, *, settles: bool = True) -> str:
    """The review's framing and note; without the settles-by-itself clause unless the task can settle by itself."""
    text = REVIEW_FRAMING.format(path=path, requester=request["requester_display"])
    text = text if settles else without_settling(text)
    return f"{text}\n\n{note_block(request)}" if request["note"] else text
