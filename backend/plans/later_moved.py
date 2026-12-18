"""What an edit naming the cut moves with it: the rest of the item it named.

A top-level item sits on one side of the cut whole (``plans.later_fields``), so
naming ``later`` on one of its tasks moves every other open task of that item, and
the agent that named one task cannot see the others from the row it edited. This
reads them before the write, for ``prompts.plan_top`` to put in the answer.

The read comes first because afterwards the item already reads as the side the edit
named and no row is left to say what moved. An edit that also moves the node reads
its destination instead: ``plans.mutations`` places the node first, and
``later_fields.after_edit`` then flips the item the node lands in, so the item it
came from is not what moves.
"""

from __future__ import annotations

from plans import later_fields, service

#: An edit that named no parent leaves the node where it is.
NOT_NAMED = object()


def tasks_moved_with_it(
    connection, node_id: str, later: bool, *, named=frozenset(), parent=NOT_NAMED,
) -> tuple[str, str, list[tuple[str, str]]] | None:
    """What an edit on ``node_id`` moves with it: its item's id, its title, and its other tasks.

    An item sits on one side of the cut whole, so naming ``later`` on one of its tasks
    moves the rest too, and the agent that named one task needs the others back. The
    named node's own subtree is left out, as is anything under a node the caller named
    itself, and ``named`` holds their ids for a call that named several.

    An edit that also moves the node names the item it lands in, which is where the
    flip lands: ``parent`` None promotes the node to an item of its own, whose tasks
    are the work the agent named, so nothing moves with it.

    Returns:
        ``(item id, item title, [(task id, task title)])`` in the item's own order, or
        None when nothing else of the item moves. Both ids travel: a caller groups the
        items by id, since two items may carry the same title, and lists tasks by
        title, since two tasks of one item may.
    """
    if parent is None:
        return None
    root = later_fields.item_root_id(connection, node_id if parent is NOT_NAMED else parent)
    skip = {str(node_id), *(str(other) for other in named)}
    skip.update(
        str(task["id"]) for other in named for task in later_fields.item_tasks(connection, other)
    )
    flipped = [
        row for row in later_fields.item_tasks(connection, root, exclude=node_id)
        if bool(row["later"]) != later and str(row["id"]) not in skip
    ]
    if not flipped:
        return None
    return root, str(service._node_row(connection, root)["title"]), [
        (str(row["id"]), str(row["title"])) for row in flipped
    ]