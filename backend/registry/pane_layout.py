"""How the Files list is arranged: the approved row order and the Deleted group.

Split out of ``registry.view`` (which is at its size limit) so the order the
person approved lives in one place that every reader of the pane's ``nodes``
sees. This module only arranges rows it is handed; it reads nothing and decides
no Keep answer — ``registry.keep_pane`` owns that, ``registry.keep_removals``
owns what cleanup took.
"""

from __future__ import annotations

import os

DELETED_GROUP_KEY = "deleted"
DELETED_GROUP_LABEL = "Deleted"


def row_tier(item: dict) -> int:
    """The order's three tiers: pinned, staying for now, leaving."""
    if item.get("pinned"):
        return 0
    return 2 if item.get("leave_date") else 1


def row_recency(item: dict) -> str:
    """What orders a row inside its tier: its leave date once it shows one.

    A pinned row keeps today's order by last change even when it is also
    leaving: the leave date answers how long a file lasts, pin where it sits.
    """
    if not item.get("pinned") and item.get("leave_date"):
        return str(item["leave_date"])
    return item.get("updated_at") or ""


def sort_rows(rows: list[dict]) -> None:
    """Newest first inside each tier, then the tiers themselves.

    Two passes rather than one tuple key: an ISO timestamp cannot be negated the
    way a number can, and the second pass is stable, so each tier keeps the
    recency order the first pass gave it.
    """
    rows.sort(key=row_recency, reverse=True)
    rows.sort(key=row_tier)


def placement(node: dict) -> tuple[int, str]:
    """Where a top-level node sits; a group is placed by the row that leads it."""
    lead = node["children"][0] if node["kind"] == "worktree-group" else node
    return (row_tier(lead), row_recency(lead))


def sort_nodes(nodes: list[dict]) -> None:
    """Order the pane's top-level nodes in place, groups included.

    A group is never reordered with its children and never lifted out of them:
    it is placed by whichever row ends up leading it.
    """
    nodes.sort(key=lambda n: placement(n)[1], reverse=True)
    nodes.sort(key=lambda n: placement(n)[0])


def deleted_group(removed: list[dict]) -> dict | None:
    """The collapsed ``Deleted`` group, or None when nothing left in the last 30 days.

    These rows are not artifacts — cleanup retired the identity — so a row carries
    facts only (name, path, the day) and the row component draws it in the
    disabled style it already has. ``path`` cannot key a row on its own: the same
    path can be written and removed twice inside the 30 days. The caller appends
    the group after ordering everything else, so it is always last.
    """
    if not removed:
        return None
    children = []
    for row in removed:
        path = row["path"]
        children.append({
            "kind": "removed",
            "id": f"{path}|{row['removed_at']}",
            "name": os.path.basename(path.rstrip(os.sep)) or path,
            "path": path,
            "is_folder": bool(row["is_folder"]),
            "removed_at": row["removed_at"],
        })
    return {
        "kind": "worktree-group",
        "key": DELETED_GROUP_KEY,
        "label": DELETED_GROUP_LABEL,
        "branch": "",
        "file_count": len(children),
        "attention": False,
        "children": children,
    }
