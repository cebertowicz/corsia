"""The message that hands a plan task over, sent and attached in one write.

A worker reads what the task asks in the message, and is told of a later edit only once it
is attached. Written apart, an edit between the two could reach the worker ahead of the
message it corrects, or after it had started on the old words. So the words, the message's
place in the worker's input and the attachment commit together
(``infra.thread_driver.admit_within``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from infra.write_effects import after_commit
from plans import delegate_attach, notifications, service
from plans.delegate_attach import Step

#: Why a task is the caller's again when its new worker never ran.
NOT_STARTED = "the worker did not start"


class HandedMessage:
    """One message handing ``step`` over from ``parent``, called inside the write that admits it.

    ``text`` is the message as composed when the step was chosen, and after the write as sent.
    """

    via: str

    def __init__(self, step: Step, parent: dict[str, Any], text: str, *, version: str | None = None) -> None:
        self.step, self.parent, self.text, self.version = step, parent, text, version
        self.sender = str(parent["id"])
        #: Why the attach was refused.
        self.error: Exception | None = None
        #: Set once the write commits: who has the task, what there is to show and whom it woke.
        self.worker: str | None = None
        self.deferred: Any = None

    def _attach(self, db, worker: str):
        return delegate_attach.hand_over(
            self.step, worker, self.parent, via=self.via, version=self.version, db=db,
        )

    def _committed(self, worker: str, deferred) -> None:
        self.worker, self.deferred = worker, deferred


class FirstMessage(HandedMessage):
    """A new worker's first message, in the words the task has as the worker takes it over.

    A refused attach does not stop the worker: it starts without the task, and ``error`` says why.
    """

    via = "delegate_task"

    def __init__(self, *args, words: Callable[[Step], str], **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._words = words

    def __call__(self, db, worker: str, admit):
        now = delegate_attach.as_handed_now(db, self.step, self.sender, worker)
        if now is not None:
            self.text = self._words(now)
        admission = admit(self.text)
        try:
            deferred = self._attach(db, worker)
        except Exception as error:
            if not db.in_transaction:  # SQLite ended the whole write (a full disk), the message with it
                raise
            self.error = error  # only the attach is rolled back
        else:
            after_commit(db, lambda: self._committed(worker, deferred))
        return admission


class LaterMessage(HandedMessage):
    """A message to a worker the sender already has. A refused attach sends nothing.

    Its words stay as the sender wrote them, or as the person released them, so a task
    edited since then is told right after the message, in the same Turn.
    """

    via = "delegate_send"

    def __call__(self, db, worker: str, admit):
        floor = notifications.capture_message_floor(db)
        attached = self._attach(db, worker)
        admission = admit(self.text, before_claim=lambda: self._tell_if_outdated(db, worker))
        deferred = notifications.deferred_mutation(  # again, to cover the notice
            attached.result, (), db=db, message_floor=floor,
            drives=notifications.wake_recipients(floor, db=db),
        )
        after_commit(db, lambda: self._committed(worker, deferred))
        return admission

    def _attach(self, db, worker: str):
        try:
            return super()._attach(db, worker)
        except Exception as error:
            self.error = error
            raise

    def _tell_if_outdated(self, db, worker: str) -> None:
        from plans import plan_wake_missed

        now = delegate_attach.as_handed_now(db, self.step, self.sender, worker)
        if now is None:
            return
        words = now.brief or now.task_line
        edited = now.requirements_revision != self.step.requirements_revision
        if edited or (words is not None and words not in self.text):
            plan_wake_missed.handed_outdated(
                db, service._node_row(db, self.step.node_id), sender=self.sender, again=self.step.already_attached)


class RepeatedMessage(LaterMessage):
    """A message written before its worker had the task and released after: it hands nothing over.

    It says what the task was when it was written, so a change the worker was already told of is told again.
    """

    def _attach(self, db, worker: str):
        return notifications.deferred_mutation({}, (), db=db, message_floor=notifications.capture_message_floor(db))


def take_back(first: FirstMessage, *, db=None):
    """Give the task back to the caller whose new worker failed to start after it was attached."""
    from plans import delegation, delegation_child_lifecycle

    with service._connection(db) as connection:
        with notifications.collect_touched() as touched, service._write(connection):
            floor = notifications.capture_message_floor(connection)
            node = service._node_row(connection, first.step.node_id)
            if node["spawned_thread_id"] == first.worker:
                acted = {"actor_id": first.sender, "provenance": f"tool.{first.via}", "reason": NOT_STARTED}
                delegation_child_lifecycle.end_open_work(connection, first.worker, **acted)
                delegation.detach_spawned_thread(first.step.node_id, db=connection, **acted)
            drives = notifications.wake_recipients(floor, db=connection)
        return notifications.deferred_mutation(
            {}, [first.step.plan_id, *touched], db=connection, message_floor=floor, drives=drives,
        )
