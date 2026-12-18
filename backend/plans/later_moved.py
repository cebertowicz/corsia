"""What an edit naming the cut moved with it: the rest of the item it named.

A top-level item sits on one side of the cut whole (``plans.later_fields``), so
naming ``later`` on one of its tasks moves every other open task of that item, and
the agent that named one task cannot see the others from the row it edited.
``later_fields.after_edit`` returns the tasks its write flipped; this keeps them by
item and names them for ``prompts.plan_top``. It reports what the writes did and
decides nothing about what moves.
"""

from __future__ import annotations

from collections.abc import Iterable

from plans import later_fields


class Moved:
    """The tasks one call's writes flipped, by the item each flip landed in."""

    def __init__(self) -> None:
        self._items: dict[str, dict[str, None]] = {}

    def add(self, connection, node_id: str, flipped: list[str]) -> None:
        """Keep one write's flip under the item ``node_id`` sits in once that write is done.

        That is the item ``after_edit`` flipped: after a move, the one the node landed in.
        """
        if flipped:
            self._items.setdefault(later_fields.item_root_id(connection, node_id), {}).update(
                dict.fromkeys(flipped),
            )

    def names(self, connection, taken: Iterable[str]) -> list[tuple[str, list[str]]]:
        """Each item's title and its moved tasks' titles, in the order the writes reached them.

        ``taken`` is the nodes whose own edit was taken: the agent knows those moved, and a
        phase's tasks are what it named, so they are left out. A node the call named whose
        edit was refused, but that moved with another, is listed: nothing else tells the
        agent it moved.
        """
        if not self._items:
            return []
        own = {str(node_id) for node_id in taken}
        own.update(str(row["id"]) for node_id in list(own) for row in later_fields.item_tasks(connection, node_id))
        named = []
        for root, tasks in self._items.items():
            listed = [task for task in tasks if task not in own]
            if listed:
                titles = _titles(connection, [root, *listed])
                named.append((titles[root], [titles[task] for task in listed]))
        return named


def _titles(connection, node_ids: list[str]) -> dict[str, str]:
    rows = connection.execute(
        f"SELECT id, title FROM plan_nodes WHERE id IN ({','.join('?' * len(node_ids))})", node_ids,
    ).fetchall()
    return {str(row["id"]): str(row["title"]) for row in rows}
