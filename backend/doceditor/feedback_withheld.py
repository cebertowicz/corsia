"""What one agent's send did: whether anything reached a recipient, and which comments were left out and why.

A comment refused as Local only, or a reply to someone who has left or acknowledged its thread,
leaves its batch for good when the batch is delivered. The batch then reads delivered, or empty when
nothing is left, so neither tells the sender what happened. Delivery knows both as it decides them, and
reports them to the send that is running.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Literal

LeftOutReason = Literal["local_only", "left", "acknowledged"]


@dataclass(frozen=True, slots=True)
class LeftOut:
    """Comments one delivery dropped for good, their recipient and the reason."""

    recipient_id: str
    comment_ids: tuple[str, ...]
    reason: LeftOutReason


@dataclass(slots=True)
class SendReport:
    """What the deliveries inside one send did."""

    reached: bool = False
    left_out: list[LeftOut] = field(default_factory=list)


_running: ContextVar[SendReport | None] = ContextVar("doc_feedback_send_report", default=None)


@contextmanager
def reporting() -> Iterator[SendReport]:
    """Collect what every delivery inside this block did."""
    report = SendReport()
    token = _running.set(report)
    try:
        yield report
    finally:
        _running.reset(token)


def record(outcome: str | None, left_out: Iterable[LeftOut]) -> None:
    """Add one settled delivery to the send that is running, if one is."""
    if (report := _running.get()) is not None:
        report.reached = report.reached or outcome in ("node", "ui")
        report.left_out.extend(left_out)


def told(db, author_id: str, report: SendReport, *, in_fork: bool) -> str:
    """The sentences that tell the author what was left out, with a next step only where it can take one."""
    if not report.left_out:
        return ""
    ids = {author_id, *(item.recipient_id for item in report.left_out)}
    threads = {row["id"]: row for row in db.execute(
        f"SELECT id,title,user_id,project_id FROM threads WHERE id IN ({','.join('?' * len(ids))})", tuple(ids),
    ).fetchall()}
    reachable = {
        recipient_id: not in_fork and _can_message(db, threads.get(author_id), threads.get(recipient_id))
        for recipient_id in ids - {author_id}
    }
    return " ".join(_sentence(item, threads.get(item.recipient_id), reachable.get(item.recipient_id, False))
                    for item in report.left_out)


def _can_message(db, author, recipient) -> bool:
    """Whether delegate_send takes a message between these two: one person's, in one project,
    and a recipient that can receive."""
    from doceditor.feedback_delivery import recipient_problem

    return (author is not None and recipient is not None
            and author["user_id"] == recipient["user_id"]
            and (author["project_id"] or None) == (recipient["project_id"] or None)
            and recipient_problem(db, recipient["id"]) is None)


def _sentence(item: LeftOut, recipient, reachable: bool) -> str:
    from infra.local_only import send_held_reason

    name = (recipient["title"] if recipient else None) or item.recipient_id
    several = len(item.comment_ids) > 1
    them = "them" if several else "it"
    said = (f"Comment{'s' if several else ''} {', '.join(item.comment_ids)} to {name} "
            f"{'were' if several else 'was'} not delivered: ")
    if item.reason == "local_only":
        stays = (f"{'They stay' if several else 'It stays'} on the document, unread by {name}. "
                 f"{'They' if several else 'It'} won't be delivered later, even if you send feedback again "
                 f"or {name} changes model.")
        step = (f' Send {them} to "{item.recipient_id}" with delegate_send, which holds {them} for the person\'s '
                f"approval, or send {them} to a local agent.") if reachable else ""
        return f"{said}{send_held_reason(name)}. {stays}{step}"
    # Delivery reports these one reply at a time: each is about its own thread.
    step = f' If {name} needs to see it, send it to "{item.recipient_id}" with delegate_send.' if reachable else ""
    return f"{said}{name} has {item.reason} that comment thread. It stays on the thread, unread by {name}.{step}"
