"""What a step's standards fragment says: the entries, the notices, and the due answer.

The files, hashes and receipts live in ``core.step_standards``; the decision whether to run a
delivery at a given read or call lives in ``core.step_standards_attach``. This module is the wording
and the reply sizing: which files got their whole text within the reply's budget (``_plan``), which
are named or reported, what a later read lists, and whether anything is still owed. A reader who was
not the one sent a file is told so (``Others``, looked up in ``core.step_standards_told``). It imports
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

# For a reader who was not the one sent a file.
NOTICE_SENT_TO = (
    "A file marked `sent_to` was not sent to you. Read it before you work on or judge this step, and say in "
    "your result which revision of it you read."
)
SENT_TO = "{who}, not you"
SENT_TO_NO_ONE = "no one on record for this step"
CHANGED_SINCE_SENT_TO = (
    "current revision {revision}. {name} was sent {sent}, so work on this step may follow {sent}, not the "
    "current text. Only the fingerprint of {sent} was recorded, not its text."
)
SENT_EARLIER = (
    'On step "{step}" of this run, {who} was sent revision {sent} of this file. It has changed since, so that '
    "step's work may follow {sent}, not the current text. Only the fingerprint of {sent} was recorded, not its "
    "text. Say in your result which revision you used."
)

STANDARDS_ERROR = (
    "This step has standards files, but they could not be checked or sent here because of an internal error. "
    "If you are doing this step, read it once more to get them. If this message comes back, carry on and say "
    "in your result that its standards were not delivered."
)

# Display length only: it shortens the revision the agent sees (revision, revision_sent, changed_since);
# every comparison and receipt uses the full sha256. A step has at most three files (SCOPES), so the
# shown value only has to tell apart revisions of one path; 8 hex characters is 32 bits.
_SHA_SHOWN = 8


@dataclass(frozen=True)
class Agent:
    """An agent a file was sent to, as its reader may see it named."""

    thread_id: str
    name: str

    @property
    def who(self) -> str:
        return f"{self.name} (thread {self.thread_id})"


@dataclass(frozen=True)
class SentEarlier:
    """A revision that is no longer current, sent to another agent on another step of the run."""

    step: str
    sha256: str
    agent: Agent


@dataclass(frozen=True)
class Others:
    """What a reader has to be told of the files sent to others, each keyed by path.

    ``sent_to`` is the agent a listed file was last sent to on this step, when that is not the reader.
    ``unsent`` are the files with no receipt on a step of another agent's plan. A reader with nothing to
    be told has no ``Others`` at all, and its reply is the plain one.
    """

    sent_to: dict[str, Agent] = field(default_factory=dict)
    unsent: frozenset[str] = frozenset()
    earlier: dict[str, SentEarlier] = field(default_factory=dict)


def _entry(file: StandardsFile, **more: str) -> dict[str, str]:
    return {"scope": file.scope, "path": file.path, **more}


def _sent_entry(file: StandardsFile, sent: str) -> dict[str, str]:
    entry = _entry(file, revision_sent=sent[:_SHA_SHOWN])
    if file.sha256 is not None and file.sha256 != sent:
        entry["changed_since"] = CHANGED_SINCE.format(revision=file.revision)
    return entry


def _earlier(file: StandardsFile, others: Others | None) -> dict[str, str]:
    """The line naming the older revision another agent was sent on another step of the run, if one was."""
    earlier = None if others is None else others.earlier.get(file.path)
    if earlier is None:
        return {}
    return {"sent_earlier": SENT_EARLIER.format(
        step=earlier.step, who=earlier.agent.who, sent=earlier.sha256[:_SHA_SHOWN])}


def _told(file: StandardsFile, sent: str | None, others: Others | None) -> dict[str, str]:
    """What an entry without the text gains for this reader; ``sent`` is the revision last sent on this step."""
    if others is None:
        return {}
    if sent is None:
        if file.path not in others.unsent:
            return {}
        return {"revision": str(file.revision), "sent_to": SENT_TO_NO_ONE, **_earlier(file, others)}
    more = _earlier(file, others)
    agent = others.sent_to.get(file.path)
    if agent is not None:
        more["sent_to"] = SENT_TO.format(who=agent.who)
        if file.sha256 != sent:
            more["changed_since"] = CHANGED_SINCE_SENT_TO.format(
                revision=file.revision, name=agent.name, sent=sent[:_SHA_SHOWN])
    return more


def _listed(file: StandardsFile, sent: str | None, others: Others | None) -> dict[str, str]:
    return {**(_entry(file) if sent is None else _sent_entry(file, sent)), **_told(file, sent, others)}


def listing(files: list[StandardsFile], delivered: dict[str, str], others: Others | None = None) -> dict | None:
    """The reply fragment for a read that delivers nothing: each attached file's path and the revision sent."""
    entries = [_listed(f, delivered.get(f.path), others) for f in files if f.attached and f.error is None]
    if not entries:
        return None
    standards: dict = {"files": entries}
    if any("sent_to" in entry for entry in entries):
        standards["notice"] = NOTICE_SENT_TO
    elif delivered:
        standards["notice"] = NOTICE_LATER
    return standards


@dataclass
class _Plan:
    """What one delivery says and the receipt rows it needs."""

    standards: dict | None
    rows: list[tuple[StandardsFile, str, str | None]] = field(default_factory=list)


def _plan(
    files: list[StandardsFile], keys: set[_Key], delivered: dict[str, str], base: dict, others: Others | None = None,
) -> _Plan:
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
            to_others = any("sent_to" in entry for entry in sent)
            if fresh:
                standards["notice"] = f"{NOTICE_FIRST} {NOTICE_SENT_TO}" if to_others else NOTICE_FIRST
            elif to_others:
                standards["notice"] = NOTICE_SENT_TO
            elif any("revision_sent" in entry for entry in sent):
                standards["notice"] = NOTICE_LATER
        for key, value in (("named", named), ("errors", errors), ("not_attached", not_attached)):
            if value:
                standards[key] = value
        return standards

    def still_to_add(later: list[StandardsFile]) -> dict:
        """What the files after this one gain for this reader, so a whole text leaves room for it."""
        gains = []
        for file in later:
            if file.attached and file.error is None:
                told = file.path in delivered or (file.path, file.sha256, "named") in keys
                gains.append(_told(file, delivered.get(file.path), others) if told else _earlier(file, others))
        notice = [NOTICE_SENT_TO] if any("sent_to" in gain for gain in gains) else []
        return {"still_to_add": [*filter(None, gains), *notice]} if any(gains) else {}

    for at, file in enumerate(files):
        if not file.attached:
            not_attached.append(_entry(file, reason=NOT_ATTACHED))
        elif file.error is not None:
            if (file.path, None, "named") in keys:
                continue  # the error was reported and receipted: later reads list nothing, as the listing never listed it
            errors.append(_entry(file, error=file.error))
            rows.append((file, "named", file.error))
        elif file.path in delivered:
            sent.append(_listed(file, delivered[file.path], others))
        elif (file.path, file.sha256, "named") in keys:
            sent.append(_listed(file, None, others))  # the named note was sent and receipted at this revision: the path only now
        else:
            earlier = _earlier(file, others)
            fresh.append(_entry(file, revision=str(file.revision), text=str(file.text), **earlier))
            reply = {**base, "standards": assemble(), **still_to_add(files[at + 1:])}
            if _estimate_tokens(json.dumps(reply, sort_keys=True)) <= HARNESS_TOOL_RESULT_BUDGET_TOKENS:
                if (file.path, file.sha256, "delivered") not in keys:
                    rows.append((file, "delivered", None))
            else:
                fresh.pop()
                named.append(_entry(file, revision=str(file.revision), note=NAMED_NOTE, **earlier))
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
