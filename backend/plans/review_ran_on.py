"""What a review step's reviewer ran on, for the step's settle script."""

from __future__ import annotations

from datetime import UTC, datetime


def reviewer_identity(connection, node_id: str, worker: str) -> dict:
    """The reviewer, and every model and effort its calls ran on for this hand-over.

    Read from the usage ledger (``llm_usage``), which records per call the model and the
    effort the call ran with, never from the reviewer's saved thread setting (which dispatch
    may reconcile or clamp) or anything the reviewer wrote, so a project's settle script can
    hold a pass to a bar on what the review actually ran on. ``ran_on`` lists each distinct
    pair once, in the order first used, from the step's latest hand-over on: a review that
    switched models shows both. Only the reviewer's own turns count: side runs on its thread
    (a checkpoint, its title, a comment or artifact side run) write no turn and are not the
    review. An effort the call could not know is ``None``; nothing here
    guesses one. An empty list means no call was recorded. Bounded by the reviewer's thread
    and the hand-over time (``idx_llm_usage_session``).
    """
    from plans.delegation import _latest_attachment

    attached = _latest_attachment(node_id, connection)
    # The ledger stores naive UTC; plan events carry an offset. Compare in the ledger's shape.
    since = ""
    if attached is not None:
        at = datetime.fromisoformat(attached["created_at"])
        since = (at if at.tzinfo is None else at.astimezone(UTC).replace(tzinfo=None)).isoformat()
    rows = connection.execute(
        """SELECT model, NULLIF(reasoning_effort, '') AS effort, MIN(created_at) AS first_used
           FROM llm_usage WHERE thread_id=? AND created_at>=? AND turn_id IS NOT NULL
           GROUP BY model, NULLIF(reasoning_effort, '') ORDER BY first_used, model""",
        (worker, since),
    ).fetchall()
    return {
        "thread_id": worker,
        "ran_on": [{"model": row["model"], "effort": row["effort"]} for row in rows],
    }
