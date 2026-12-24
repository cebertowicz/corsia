"""Why a resolved comment thread is resolved: by its decision or by everyone agreeing, not a person."""

from __future__ import annotations


def closed_by_decision(connection, comment_id: str) -> bool:
    """Whether a suggestion is resolved because its decision resolved it, not a person.

    The decision sets ``closed_by_decision`` (``comment_actions._record_decision_row``); every other
    change to ``resolved`` clears it (``comments.update``).
    """
    root = connection.execute(
        "SELECT decision, resolved, closed_by_decision FROM doc_comments WHERE id=?", (comment_id,)
    ).fetchone()
    return root is not None and bool(root["decision"] and root["resolved"] and root["closed_by_decision"])


def closed_by_agreement(connection, comment_id: str) -> bool:
    """Whether a thread is resolved because everyone in it agreed, not because someone resolved it.

    The agreement sets ``closed_by_agreement`` (``comment_state_updates``); every other change to
    ``resolved`` clears it (``comments.update``).
    """
    row = connection.execute(
        "SELECT resolved, closed_by_agreement FROM doc_comments WHERE id=?", (comment_id,)
    ).fetchone()
    return row is not None and bool(row["resolved"] and row["closed_by_agreement"])
