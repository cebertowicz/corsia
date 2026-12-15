"""What a step's standards fragment says: the entries, the notices, and the due answer.

The files, hashes and receipts live in ``core.step_standards``; the decision whether to run a
delivery at a given read or call lives in ``core.step_standards_attach``. This module is the wording
and the reply sizing: which files got their whole text within the reply's budget (``_plan``), which
are named or reported, what a later read lists, and whether anything is still owed. It imports
nothing from those modules at runtime.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from core.token_estimation import _estimate_tokens
from core.tool_result_projection import HARNESS_TOOL_RESULT_BUDGET_TOKENS

if TYPE_CHECKING:
    from core.step_standards import _Key, StandardsFile

NOTICE_FIRST = (
    "Standards for this step, widest scope first. Work to them, and check your result against them "
    "before you finish the step. This is the only time their full text is sent; if it later leaves "
    "your context, read the paths below."
)
NOTICE_LATER = "Their text was sent when this step started. If it is no longer in your context, read the file."
NOT_ATTACHED = (
    "Not attached: its registered owner is not this workflow's owner, so it is not a standard for this step. "
    "Don't follow it as one. Carry on with the files above."
)
NAMED_NOTE = "Too long to include here. Read this file before you work on the step."
CHANGED_SINCE = "current revision {revision}; read the file for the current text."

STANDARDS_ERROR = (
    "This step has standards files, but they could not be checked or sent here because of an internal error. "
    "If you are doing this step, read it once more to get them. If this message comes back, carry on and say "
    "in your result that its standards were not delivered."
)

# Display length only: it shortens the revision the agent sees (revision, revision_sent, changed_since);
# every comparison and receipt uses the full sha256. A step has at most three files (SCOPES), so the
# shown value only has to tell apart revisions of one path; 8 hex characters is 32 bits.
_SHA_SHOWN = 8


def _entry(file: StandardsFile, **more: str) -> dict[str, str]:
    return {"scope": file.scope, "path": file.path, **more}


def _sent_entry(file: StandardsFile, sent: str) -> dict[str, str]:
    entry = _entry(file, revision_sent=sent[:_SHA_SHOWN])
    if file.sha256 is not None and file.sha256 != sent:
        entry["changed_since"] = CHANGED_SINCE.format(revision=file.revision)
    return entry


def listing(files: list[StandardsFile], delivered: dict[str, str]) -> dict | None:
    """The reply fragment for a read that delivers nothing: each attached file's path and the revision sent."""
    entries = [
        _sent_entry(f, delivered[f.path]) if f.path in delivered else _entry(f)
        for f in files if f.attached and f.error is None
    ]
    if not entries:
        return None
    standards: dict = {"files": entries}
    if delivered:
        standards["notice"] = NOTICE_LATER
    return standards


@dataclass
class _Plan:
    """What one delivery says and the receipt rows it needs."""

    standards: dict | None
    rows: list[tuple[StandardsFile, str, str | None]] = field(default_factory=list)


def _plan(files: list[StandardsFile], keys: set[_Key], delivered: dict[str, str], base: dict) -> _Plan:
    """Decide, for each file, whole text, named, or already sent, within the reply's remaining budget."""
    sent: list[dict] = []
    fresh: list[dict] = []
    named: list[dict] = []
    errors: list[dict] = []
    not_attached: list[dict] = []
    rows: list[tuple[StandardsFile, str, str | None]] = []

    def assemble() -> dict:
        standards: dict = {}
        shown = [*fresh, *sent]
        if shown:
            standards["files"] = shown
            if fresh:
                standards["notice"] = NOTICE_FIRST
            elif any("revision_sent" in entry for entry in sent):
                standards["notice"] = NOTICE_LATER
        for key, value in (("named", named), ("errors", errors), ("not_attached", not_attached)):
            if value:
                standards[key] = value
        return standards

    for file in files:
        if not file.attached:
            not_attached.append(_entry(file, reason=NOT_ATTACHED))
        elif file.error is not None:
            if (file.path, None, "named") in keys:
                continue  # the error was reported and receipted: later reads list nothing, as the listing never listed it
            errors.append(_entry(file, error=file.error))
            rows.append((file, "named", file.error))
        elif file.path in delivered:
            sent.append(_sent_entry(file, delivered[file.path]))
        elif (file.path, file.sha256, "named") in keys:
            sent.append(_entry(file))  # the named note was sent and receipted at this revision: the path only now
        else:
            whole = _entry(file, revision=str(file.revision), text=str(file.text))
            fresh.append(whole)
            if _estimate_tokens(json.dumps({**base, "standards": assemble()}, sort_keys=True)) <= (
                HARNESS_TOOL_RESULT_BUDGET_TOKENS
            ):
                if (file.path, file.sha256, "delivered") not in keys:
                    rows.append((file, "delivered", None))
            else:
                fresh.pop()
                named.append(_entry(file, revision=str(file.revision), note=NAMED_NOTE))
                if (file.path, file.sha256, "named") not in keys:
                    rows.append((file, "named", None))
    standards = assemble()
    return _Plan(standards or None, rows)


def _due(plan: _Plan) -> bool:
    """Whether a delivery still owes the doer text or news: whole text now, or news whose receipt is unwritten.

    ``_plan`` only puts a file into ``named``/``errors`` while its news is still owed, so counting those
    entries is enough: once the receipt is written the news counts as delivered at that revision.
    """
    standards = plan.standards or {}
    return bool(standards.get("named") or standards.get("errors")
                or any("text" in entry for entry in standards.get("files", ())))
