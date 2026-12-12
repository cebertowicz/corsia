"""Where a task sits in its plan: the top-level item it is under.

Nothing here writes.
"""

from __future__ import annotations

_CHAIN = """
    WITH RECURSIVE up(id,parent_id,plan_id) AS (
        SELECT id,parent_id,plan_id FROM plan_nodes WHERE id=?
        UNION ALL SELECT n.id,n.parent_id,n.plan_id FROM plan_nodes n JOIN up ON n.id=up.parent_id
    ) SELECT id,parent_id,plan_id FROM up
"""


def _chain(db, node_id: str) -> list:
    """The node and its ancestors, nearest first; empty when the node does not exist."""
    return db.execute(_CHAIN, (node_id,)).fetchall()


def top_level(db, node_id: str) -> str | None:
    """The top-level item ``node_id`` sits under (itself when it is one), or None when it does not exist."""
    chain = _chain(db, node_id)
    return str(chain[-1]["id"]) if chain else None
