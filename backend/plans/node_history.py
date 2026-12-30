"""One node's durable history, and the exact read of a node that left the plan.

Split from ``plans.status`` because the retired read shares only the event
history with the live one: a retired node has no live execution, review, wait
or position to project, and ``status`` builds its detail from the live
projection that archived rows never enter.

That is why the exact-node read used to refuse every archived node. Archive
promises the row, its events and its links survive; the read could not show
them. Closing made that gap load-bearing while it archived in the same write;
a closed node now stays on its plan (#1887), and every archived node is read
here. So is a round sent back for changes, with whatever sits beneath it: it is
history of its task, never a row of the live projection (#3748).
"""

from __future__ import annotations

import json
from typing import Any

from plans import operator_display_state
from plans.status_time import parse

#: Newest events an exact read returns. Detail is a deliberate additional read,
#: but a long-lived node's history is still bounded.
DETAIL_EVENTS = 20


def events(db, node_id: str) -> list[dict[str, Any]]:
    """Return one node's newest events, newest first, with decoded payloads."""
    rows = db.execute(
        """SELECT id,event,prior_state,new_state,actor_id,provenance,payload_json,created_at
           FROM plan_node_events WHERE node_id=?
           ORDER BY created_at DESC,rowid DESC LIMIT ?""",
        (node_id, DETAIL_EVENTS),
    ).fetchall()
    return [
        {
            "id": row["id"], "event": row["event"], "prior_state": row["prior_state"],
            "new_state": row["new_state"], "actor_id": row["actor_id"],
            "provenance": row["provenance"], "created_at": row["created_at"],
            "payload": json.loads(row["payload_json"] or "null"),
        }
        for row in rows
    ]


def retired_detail(db, durable, *, clock: str, past_run: bool, reader: str | None) -> dict[str, Any]:
    """Return a node no live view holds exactly: its row, outcome, cost and history.

    Any such node, not only a closed one: every retirement is served the
    same way, so "archived" is never a special case of itself. The display is
    derived from the durable state alone, because nothing live remains. The cost
    is the one a live node's detail carries, under the same names.
    """
    from plans import intent_creation, node_cost_scoped

    node_id = str(durable["id"])
    own, rolled, _initiatives, _ledger = node_cost_scoped.project(
        (node_id,), (node_id,), (), db=db, now=parse(clock),
    )
    return {
        **dict(durable),
        **intent_creation.detail(db, durable, past_run=past_run, reader=reader),
        "display": operator_display_state.retired_display(str(durable["state"])),
        "node_cost": {"own": own[node_id], "rolled": rolled[node_id]},
        "execution_time": own[node_id]["execution"],
        "events": events(db, node_id),
        "as_of": clock,
    }
