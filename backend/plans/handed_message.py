"""A new worker's first message, sent and attached to its plan task in one write.

The message says what the task asks, and its worker is told of a later edit only once it is
attached. Written apart, an edit between the two would be in neither. So the words, the
message's place in the worker's input and the attachment commit together
(``infra.thread_driver.admit_within``). A message to a worker the sender already has copies
nothing that can go out of date, and needs none of this (``plans.delegate_attach._step``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from infra.write_effects import after_commit
from plans import delegate_attach, notifications, service
from plans.delegate_attach import Step

#: Why a task is the caller's again when its new worker never ran.
NOT_STARTED = "the worker did not start"


class FirstMessage:
    """The first message to a new worker of ``parent``, called inside the write that admits it.

    ``text`` is the message as composed when ``step`` was chosen, and after the write as sent:
    ``words`` says it again as the worker takes the task over. A refused attach does not stop the
    worker: it starts without the task, and ``error`` says why.
    """

    via = "delegate_task"

    def __init__(
        self, step: Step, parent: dict[str, Any], text: str, *, words: Callable[[Step], str], version: str | None = None,
    ) -> None:
        self.step, self.parent, self.text, self.version = step, parent, text, version
        self._words = words
        self.sender = str(parent["id"])
        self.error: Exception | None = None
        #: Set once the write commits: who has the task, what there is to show and whom it woke.
        self.worker: str | None = None
        self.deferred: Any = None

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

    def _attach(self, db, worker: str):
        return delegate_attach.hand_over(
            self.step, worker, self.parent, via=self.via, version=self.version, db=db,
        )

    def _committed(self, worker: str, deferred) -> None:
        self.worker, self.deferred = worker, deferred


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
