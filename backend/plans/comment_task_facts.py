"""What the runs answering a comment task say about its row: display facts, never admission's."""

from __future__ import annotations

from doceditor import feedback_answered, page_claims


def read(node_plans, attempt_counts: dict[str, dict[str, int]], *, lean: bool, db) -> tuple[set[str], set[str]]:
    """The tasks a side run is working now, and those begun with no attempt of their own.

    A run can answer a task's comments, or check the person's edits, without selecting the task, which
    records no attempt, so only an active task with no attempt is asked about. That is one read whatever the plan holds, so the number
    of reads never depends on its tasks; ``lean`` rows have no reason line and make none.
    """
    claimed = page_claims.held(db, [node["id"] for node, _plan in node_plans])
    if lean:
        return claimed, set()
    unattempted = [
        node["id"] for node, _plan in node_plans
        if node["state"] == "active" and not attempt_counts.get(node["id"], {}).get("attempt_count")
    ]
    return claimed, feedback_answered.begun(db, unattempted)
