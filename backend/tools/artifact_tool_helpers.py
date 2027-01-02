"""Micro-helpers shared by the artifact tool modules."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from infra.workspace_paths import resolve_registered_path
from registry.shared_principals import acting_owner
from tools.filesystem_gate import join_and_resolve


def default_workspace(workspace: Path | None) -> Path:
    """Return the constructor workspace, or the configured workspace root."""
    from infra.config import WORKSPACE

    return workspace or WORKSPACE


def tool_path(path: str, workspace: Path) -> str:
    """Return the physical file a path argument names for this tool (#872).

    A relative path joins onto the tool's own workspace through the shared
    join rule, so artifact tools name the same file as the file, shell and
    promote tools built on that workspace; the registry receives it absolute.
    """
    return str(join_and_resolve(path, workspace))


#: What an owner outside its document's project can still do with it, ahead of the project refusal.
OWNER_ELSEWHERE = (
    "You own this document but no longer work in its project. "
    "Hand it over with `artifact_rehome` to an agent that does."
)


def artifact_file(row: Mapping[str, Any]) -> str | None:
    """The local file a registry row stands for, also when the row holds only the file's identity."""
    external_id = row["external_id"]
    try:
        path = resolve_registered_path(external_id, row["path"])
    except ValueError:  # another workspace's identity: the recorded path is all there is
        path = row["path"]
    return path or (external_id if str(external_id).startswith("/") else None)


def names_local_file(path: str) -> bool:
    """Whether a recorded path is a file here, not a web address. One that climbs with ``..`` can reach a file."""
    return not re.match(r"[A-Za-z][A-Za-z0-9+.-]*://", path) or ".." in Path(path).parts


def other_project_refusal(
    thread_id: str, *paths: str | None, db, names: Mapping[str | None, str] | None = None,
) -> str | None:
    """Why this agent may not name one of these files, or None.

    The file tools' own project check, for the artifact and document tools that take a file by
    path or by its registry row. A row with no local file (a URL, or no path) names nothing to check.
    ``names`` gives what the caller typed for a path it didn't type, such as the artifact's id.
    """
    from tools.project_fence import fence_for_thread

    local = [path for path in paths if path and names_local_file(path)]
    if not local:
        return None
    fence = fence_for_thread(thread_id, db=db)
    return next(filter(None, (
        fence.refusal(Path(path), leasable=False, named=(names or {}).get(path)) for path in local)), None)


def _owns(thread_id: str, owner: str | None, db) -> bool:
    return owner is not None and owner in (thread_id, acting_owner(thread_id, False, db=db))


def record_refusal(
    thread_id: str, row: Mapping[str, Any], owner: str | None, *, named: str, db,
) -> str | None:
    """Why this agent may not change this artifact's record or comments, or None.

    An owner whose chat moved to another project is told first what it can still do.
    """
    path = artifact_file(row)
    refusal = other_project_refusal(thread_id, path, db=db, names={path: named})
    if refusal is not None and _owns(thread_id, owner, db):
        return f"{OWNER_ELSEWHERE} {refusal}"
    return refusal


def handover_refusal(
    thread_id: str, row: Mapping[str, Any], owner: str | None, *, named: str, db,
) -> str | None:
    """Why this agent may not hand over or release this artifact, or None.

    Its current owner always may, wherever that agent works now: refusing would leave the
    document with an owner that can neither use it nor give it away.
    """
    if _owns(thread_id, owner, db):
        return None
    path = artifact_file(row)
    return other_project_refusal(thread_id, path, db=db, names={path: named})


def to_json(data: dict[str, Any]) -> str:
    return json.dumps(data, sort_keys=True)


def causal_turn_id(kwargs: dict[str, Any]) -> str | None:
    """Return the current turn id, when one is bound, as the removal batch key.

    Every artifact-removal chat event from this turn shares this id, letting
    the frontend collapse them into one grouped line (see
    ``registry.removal_events.emit_artifact_removal_event``).
    """
    identity = kwargs.get("_host_access_turn_identity")
    turn_id = getattr(identity, "turn_id", None)
    return turn_id if isinstance(turn_id, str) else None
