"""Approved, product-generic framing for a document review task."""
from __future__ import annotations

from collections.abc import Iterable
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
# Closes a description whose framing still promises to settle but can't be found exactly to drop it.
NO_LONGER_SETTLES_NOTE = (
    "This task now also holds other comments or edits, so it does not settle by itself. "
    "Close it once they are answered."
)
STOPPED_DELIVERY_NOTE = (
    "{evidence} This step was paused, held or waiting on a watch then, so it did not settle by "
    "itself. Do not review again: once that ends, mark it done with that delivery as the evidence."
)


def note_block(request: Any) -> str:
    return NOTE_LABEL.format(requester=request["requester_display"], time=request["created_at"], note=request["note"])


# The wait every earlier framing named: agent comments reached the owner 120 seconds after the last one.
_EARLIER_QUIET = "two minutes"


# Each framing a review on a task may have been written with, its settles-by-itself clause and what
# that clause gives way to: this framing, and the earlier one tasks written before it still hold.
_FRAMINGS = ((REVIEW_FRAMING, SETTLES_CLAUSE, ""), (_EARLIER_FRAMING, _EARLIER_SETTLES_CLAUSE, "."))


def _rendered(template: str, clause: str, rest: str, path: str, requester: str, *, settles: bool) -> str:
    text = template if settles else template.replace(clause, rest)
    return text.format(path=path, requester=requester, quiet=_EARLIER_QUIET)


def framing(path: str, requester: str, *, settles: bool = True) -> str:
    """One review's framing paragraph, with the settles-by-itself clause unless the task can't settle by itself."""
    return _rendered(*_FRAMINGS[0], path, requester, settles=settles)


def without_settling(held: str, blocks: str, reviews: Iterable[tuple[str, str]]) -> str:
    """The description once ``blocks`` join a task that no longer settles by itself.

    ``reviews`` is the (path, requester) of each review request already on the task. A whole
    paragraph of ``held`` byte-identical to one of their framings as written, this framing or the
    earlier one, loses its settles-by-itself clause; nothing else in it changes. A review whose
    framing isn't found either way gets NO_LONGER_SETTLES_NOTE instead, once, kept at the end.
    """
    paragraphs = held.split("\n\n") if held else []
    noted = NO_LONGER_SETTLES_NOTE in paragraphs
    for path, requester in reviews:
        found = False
        for written in _FRAMINGS:
            settling = _rendered(*written, path, requester, settles=True)
            settled = _rendered(*written, path, requester, settles=False)
            if settling in paragraphs:
                paragraphs = [settled if paragraph == settling else paragraph for paragraph in paragraphs]
                found = True
            found = found or settled in paragraphs
        noted = noted or not found
    kept = [paragraph for paragraph in paragraphs if paragraph != NO_LONGER_SETTLES_NOTE]
    return "\n\n".join([*kept, blocks, *([NO_LONGER_SETTLES_NOTE] if noted else [])])


def description(path: str, request: Any, *, settles: bool = True) -> str:
    """The review's framing and note; without the settles-by-itself clause unless the task can settle by itself."""
    text = framing(path, request["requester_display"], settles=settles)
    return f"{text}\n\n{note_block(request)}" if request["note"] else text
