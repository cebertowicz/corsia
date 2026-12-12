"""Approved, product-generic framing for a document review task."""
from __future__ import annotations

import re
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
# The framing tasks written before this one still hold, and its own place for the same promise.
_EARLIER_FRAMING = (
    "A review of `{path}` was requested by `{requester}`. If the requester's note names "
    "a section, review only that section, for the question it asks; otherwise read it "
    "against its purpose and current sources. Leave each change as a suggestion "
    "(`doc_comment_create` with `quote` and `replacement`); the owner or the user accepts or "
    "rejects it, and you can only reply on it. Comment without one only "
    "to ask a question or flag what no edit fixes. If you find "
    "nothing, leave one whole-document comment (`review: true`) naming what you "
    "reviewed and saying you found nothing there. You "
    "review; you do not edit the document or do the work it describes. Your comments "
    "reach the owner when you pass `submit: true` on your last comment, or about "
    "{quiet} after it; this task then settles by itself, so do not close it."
)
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


def _fill(template: str) -> str:
    """``template`` as a pattern, whatever one-line text fills its fields."""
    parts = re.split(r"(\{\w+\})", template)
    return "".join("[^\n]*?" if re.fullmatch(r"\{\w+\}", part) else re.escape(part) for part in parts)


def _framing_paragraph(template: str, clause: str) -> re.Pattern[str]:
    """A whole paragraph written from ``template``, its ``clause`` captured where the template puts it."""
    before, after = template.split(clause)
    return re.compile(rf"(?:\A|(?<=\n\n))({_fill(before)}){re.escape(clause)}({_fill(after)})(?=\n\n|\Z)")


# Each framing paragraph, and what its settles-by-itself clause gives way to.
_FRAMING_PARAGRAPHS = (
    (_framing_paragraph(REVIEW_FRAMING, SETTLES_CLAUSE), ""),
    (_framing_paragraph(_EARLIER_FRAMING, _EARLIER_SETTLES_CLAUSE), "."),
)


def without_settling(text: str) -> str:
    """``text`` with the settles-by-itself clause dropped from each review framing paragraph written in it.

    Only the clause's own place in a whole framing paragraph changes, this framing's or the earlier
    one's. Anyone's words elsewhere, a comment or a requester's note, stay exactly as written even
    where they repeat the clause.
    """
    for paragraph, rest in _FRAMING_PARAGRAPHS:
        text = paragraph.sub(lambda framing, rest=rest: f"{framing[1]}{rest}{framing[2]}", text)
    return text


def description(path: str, request: Any, *, settles: bool = True) -> str:
    """The review's framing and note; without the settles-by-itself clause unless the task can settle by itself."""
    framing = REVIEW_FRAMING if settles else REVIEW_FRAMING.replace(SETTLES_CLAUSE, "")
    text = framing.format(path=path, requester=request["requester_display"])
    return f"{text}\n\n{note_block(request)}" if request["note"] else text
