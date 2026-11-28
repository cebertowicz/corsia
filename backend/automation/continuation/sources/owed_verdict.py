"""Returned delegated steps whose verdict is owed, noticed on the continuation runner's clock.

Like ``SilentChildSource``, this source raises no triggers of its own: the
reminder is written by ``plans.delegation_owed_verdict.notify_owed_verdicts``
through the one parent-wake writer, and the runner lends only its cadence.
"""

from __future__ import annotations

from automation.continuation.triggers import Trigger, TriggerRequest
from infra.database import get_db
from plans import public


class OwedVerdictSource:
    """Remind a parent once that a returned worker still awaits its verdict."""

    kind = "owed_verdict"

    def prepare(self, now: str, *, db) -> list[str]:
        """Return the parents reminded of an owed verdict, for the runner to drive.

        The candidates are read first, outside any write: a sweep that finds
        no owed verdict never takes the database writer (#2748). The runner's
        own sweep passes ``db=None``, so the read takes the pooled connection
        itself; only the write below owns a transaction.
        """
        read_db = db if db is not None else get_db()
        return self.prepare_apply(now, self.prepare_read(now, db=read_db), db=db)

    def prepare_read(self, now: str, *, db) -> list[str]:
        """Read the owed steps' node ids; a helper process may run this."""
        return [str(row["node_id"]) for row in public.owed_verdicts(db, now=now)]

    def prepare_apply(self, now: str, node_ids: list[str], *, db) -> list[str]:
        """Write the reminders for ``node_ids``; the write re-reads each one."""
        if not node_ids:
            return []
        woken: list[str] = []
        with (
            public.plan_transaction(db) as connection,
            public.collect_wake_recipients(connection, woken),
        ):
            public.notify_owed_verdicts(connection, now=now, node_ids=node_ids)
        return woken

    def due(self, _now: str, *, db) -> list[TriggerRequest]:
        """Raise nothing: the reminder is written in ``prepare``."""
        return []

    def settle(self, _trigger: Trigger, _outcome: str, _reason: str, *, db) -> None:
        """Settle nothing, since this source never owns a trigger row."""
