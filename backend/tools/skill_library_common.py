"""Shared state, identity, and confirmation helpers for the library tool."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any


class LibraryIndexError(Exception):
    """The agent-facing form of a raw-index failure."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message


def persistent_owner(thread_id: str, db) -> str:
    """Resolve a caller to its persistent thread owner."""
    from core.skill_resolution import thread_ancestry

    return thread_ancestry(thread_id, db)[0]


def index():
    """Load the raw-only library index as an actionable tool-level result."""
    from library import LibraryUnreachableError, load_index
    from library.index import LibraryIndexValidationError

    try:
        result = load_index()
    except LibraryUnreachableError as error:
        raise LibraryIndexError(
            "library_unreachable", "the library index is unavailable; continue without it and try again later",
        ) from error
    except LibraryIndexValidationError as error:
        raise LibraryIndexError(
            "library_invalid", "the library index is malformed; report it to the conductor and do not retry",
        ) from error
    if result.refreshed:
        from library.producer import request_refresh

        request_refresh()
    return result


def effective(owner_id: str, project_id: str | None, workspace: Path, db, scope: str = "thread"):
    """Return the owner's effective skills and the local skills at one scope (its own, or its project's).

    A skill linked to a file the owner can't open is in neither, so nothing here changes it through the link.
    """
    from core.context_links import LEFT_OUT
    from core.skill_resolution import local_skill_inventory, resolve_effective_skills

    resolution = resolve_effective_skills(
        thread_id=owner_id, project_id=project_id, workspace=workspace, db=db,
    )
    local = local_skill_inventory(
        scope=scope, thread_id=owner_id, project_id=project_id, workspace=workspace, db=db,
    )
    closed = {row.found_at for row in resolution.omitted if LEFT_OUT in row.errors}
    return resolution.included, [row for row in local if row.found_at not in closed]


def installed_library_origins(owner_id: str, db, project_id: str | None = None) -> dict[str, dict[str, Any]]:
    """Read the library copies this owner loads: its own, and its project's, which its own copy of a name overrides."""
    from events.connectors.library import INSTALLED_SKILL_TYPE, LIBRARY_INTEGRATION
    from library.installed import read_origin

    project_prefix = f"project/{project_id}/" if project_id else "\0"
    rows = db.execute(
        """SELECT identities.external_id, identities.path
             FROM artifact_identities AS identities
             JOIN artifact_registrations AS registrations ON registrations.artifact_id=identities.id
             WHERE identities.integration=? AND identities.type=? AND identities.state='active'
               AND (registrations.parent_thread_id=? OR substr(identities.external_id, 1, ?)=?)
               AND registrations.relationship_state IN ('owner-active', 'owner-pinned')
             ORDER BY substr(identities.external_id, 1, ?)=? DESC""",
        (LIBRARY_INTEGRATION, INSTALLED_SKILL_TYPE, owner_id,
         len(project_prefix), project_prefix, len(project_prefix), project_prefix),
    ).fetchall()
    origins: dict[str, dict[str, Any]] = {}
    for row in rows:
        path = row["path"]
        external_id = row["external_id"]
        if not isinstance(path, str) or not isinstance(external_id, str):
            continue
        origin = read_origin(Path(path).parent)
        if origin is not None:
            origins[external_id.rpartition("/")[2]] = origin
    return origins


def local_edits_refusal(owner_id: str, name: str, folder: Path, paths: list[str], exact: bool) -> dict[str, Any]:
    """Stop before replacing an edited copy, naming the edits and the token to confirm with."""
    return {
        "error": "local_edits",
        "message": f"{edits_lead(paths, exact)}; review them before choosing whether to discard them",
        "changed_files": paths if exact else [],
        "local_edits_digest": local_edits_digest(owner_id, name, folder),
    }


def library_origin(row) -> dict[str, Any] | None:
    """Return a copied library-origin mapping from one local skill row."""
    origin = row.corsia.get("origin") if isinstance(row.corsia, dict) else None
    return dict(origin) if isinstance(origin, dict) and isinstance(origin.get("source"), str) else None


def same_library_item(origin: dict[str, Any], item: dict[str, Any]) -> bool:
    """Whether one origin belongs to the same named upstream library item."""
    source = origin.get("source")
    prefix = f"{item['source']['repository']}@"
    suffix = f":{item['source']['path']}"
    return isinstance(source, str) and source.startswith(prefix) and source.endswith(suffix)


def current_library_item(origin: dict[str, Any], item: dict[str, Any]) -> bool:
    """Whether origin records the current source and declared item manifest."""
    from library.items import item_manifest, source_ref

    return origin.get("source") == source_ref(item) and origin.get("item_manifest") == item_manifest(item)


def bundle_token(owner_id: str, name: str, files: dict[str, bytes], problems: list[str]) -> str:
    """Bind edit-discard confirmation to one complete visible bundle snapshot."""
    digest = hashlib.sha256()
    digest.update(owner_id.encode() + b"\0" + name.encode() + b"\0")
    for relative in sorted(files):
        digest.update(relative.encode() + b"\0" + hashlib.sha256(files[relative]).digest())
    for problem in sorted(problems):
        digest.update(b"!" + problem.encode() + b"\0")
    return digest.hexdigest()


def local_edits_digest(owner_id: str, name: str, folder: Path) -> str | None:
    """Return the confirmation token for the current visible bundle."""
    from library.installed import local_bundle

    files, problems = local_bundle(folder)
    return bundle_token(owner_id, name, files, problems) if files is not None else None


def confirmed_bundle(owner_id: str, name: str, folder: Path, token: object) -> dict[str, bytes] | None:
    """Return the token-confirmed bytes for the mutation writer's CAS snapshot."""
    from library.installed import local_bundle

    files, problems = local_bundle(folder)
    if files is not None and isinstance(token, str) and token == bundle_token(owner_id, name, files, problems):
        return files
    return None


def edits_lead(paths: list[str], exact: bool) -> str:
    """Name an edited copy's files, saying so when CORSIA can't tell which one changed."""
    listed = ", ".join(paths) or "skill folder"
    return f"your changed files: {listed}" if exact else f"this copy was edited, but CORSIA can't tell which file; its files: {listed}"


def discard_confirmation(
    owner_id: str, name: str, folder: Path, paths: list[str], exact: bool, token: object,
) -> dict[str, Any]:
    """Return the actionable refusal when current bytes no longer match the token."""
    current = local_edits_digest(owner_id, name, folder)
    if confirmed_bundle(owner_id, name, folder, token) is not None:
        return {}
    return {
        "error": "discard_confirmation_required",
        "message": f"{edits_lead(paths, exact)}; review them, then repeat with discard_local_edits: true and the local_edits_digest from this response",
        "changed_files": paths if exact else [],
        "local_edits_digest": current,
    }


def changed_paths(
    current: dict[str, bytes] | None, name: str, skill_md: bytes, description: str, bundle: dict[str, bytes],
) -> list[str]:
    """Name visible files whose installed bytes change, arrive, or disappear in an update."""
    from core.skill_sidecar import parse_sidecar
    from infra.skill_install import InvalidSidecar, installed_skill_text, upstream_workflow

    try:
        # The write's own reading, so an invalid upstream shows as a change the write then refuses.
        incoming: object = upstream_workflow(name, bundle).get("workflow")
    except InvalidSidecar as error:
        incoming = {"invalid": str(error)}
    try:
        installed, _ = parse_sidecar((current or {}).get("corsia.yaml", b"").decode("utf-8"))
    except UnicodeDecodeError:
        installed = None
    installed_skill = installed_skill_text(name, skill_md, description)
    new_files = {"SKILL.md": installed_skill.encode("utf-8") if installed_skill is not None else skill_md,
                 **{path: data for path, data in bundle.items() if path.casefold() != "corsia.yaml"}}
    dropped = (set(current or {}) - set(new_files)) - {"corsia.yaml"}
    changed = {
        path for path, data in new_files.items()
        if current is None or current.get(path) != data
    }
    if (installed or {}).get("workflow") != incoming:
        changed.add("corsia.yaml")
    return sorted(changed | dropped)


def emit_action(action: str, thread_id: str, result: dict[str, Any]) -> None:
    """Record one privacy-safe outcome for every completed library action."""
    from infra.product_events import emit_product_event

    outcome = result.get("outcome") or result.get("error") or (
        "empty" if action == "search" and not result.get("results") else "success"
    )
    emit_product_event("skill_library", action, thread_id=thread_id, properties={"outcome": outcome})


def write_result(result: dict[str, str]) -> dict[str, Any]:
    """Translate install-writer outcomes into actionable agent-facing errors."""
    if result.get("outcome") == "already_here":
        return {"error": "destination_exists", "message": "a leftover folder is already at this destination; remove it, then retry"}
    if result.get("outcome") == "not_installed":
        return {"error": "not_installed", "message": "this skill is not installed here; search first, then install it"}
    if result.get("outcome") == "not_removed":
        return {"error": "not_removed", "message": "the installed files were removed, but files that were not part of the copy remain in its folder; review them, then remove the folder"}
    if result.get("history_outcome") == "stale":
        return {"error": "stale", "message": "the copy changed while saving; re-read or search it, then retry"}
    if result.get("history_outcome") == "history-off":
        return {"error": "history_off", "message": "guidance history is off for this folder, so nothing changed; turn history back on first"}
    if result.get("reason") == "invalid_destination":
        return {"error": "invalid_destination", "message": "this skill's folder is not a valid destination for you, so nothing changed; report it to the conductor"}
    if result.get("reason") == "invalid_sidecar":
        return {"error": "invalid_sidecar", "message": f"the library sidecar is invalid: {result.get('detail')}; report it to the library maintainer"}
    if result.get("reason") == "save_error":
        return {"error": "save_error", "message": "the skill could not be saved; retry later"}
    return {"error": "invalid_item", "message": "the library item could not be written without changing your existing skills"}
