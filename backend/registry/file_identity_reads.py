"""Read routing for file identities and their current owners."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote

from core.workspace_layout import uploads_root_for_path
from registry import models, registration_events
from registry.file_identity import FileIdentity, external_identity_for_path


def find_workspace(identity: FileIdentity, *, db):
    """Find a workspace identity in any state, logical before legacy."""
    return models.find_identity_by_external_ids(
        "workspace", identity.artifact_type,
        (identity.external_id, identity.canonical), db=db,
    )


def workspace_files_below(folder: Path, *, db) -> set[Path]:
    """Every workspace file registered below a resolved folder, in any state, logical and legacy.

    Two range reads on ``external_id``, so the cost is the registrations below
    the folder, never the files in it or the whole table.
    """
    logical = external_identity_for_path(str(folder), "workspace", db=db)
    found: set[Path] = set()
    for prefix, decode in ((logical, unquote), (str(folder), str)):
        # "0" is the character after "/", so the range holds exactly the ids below the prefix.
        # The "+" keeps the planner on the external_id index: with no ANALYZE it otherwise reads
        # every workspace registration.
        rows = db.execute(
            "SELECT external_id FROM artifact_identities "
            "WHERE external_id>? AND external_id<? AND +integration='workspace'",
            (f"{prefix}/", f"{prefix}0"),
        )
        found.update(folder / decode(row["external_id"][len(prefix) + 1:]) for row in rows)
    return found


def _read(identity: FileIdentity, *, include_retired: bool, db):
    """Route active owners first; inspect any-state identities only on a miss."""
    for candidate in dict.fromkeys((identity.external_id, identity.canonical)):
        artifact = models.resolve("workspace", identity.artifact_type, candidate, db=db)
        if artifact is not None:
            return artifact, True
    upload_eligible = uploads_root_for_path(identity.canonical) is not None
    if upload_eligible:
        artifact = registration_events.resolve_upload_path(identity.canonical, db=db)
        if artifact is not None:
            return artifact, True
    if not include_retired:
        return None, False
    if find_workspace(identity, db=db) is not None:
        return None, True
    if upload_eligible:
        return None, registration_events.select_upload_path(identity.canonical, active_only=False, db=db) is not None
    return None, False


def resolve_active(identity: FileIdentity, *, db):
    """Resolve workspace logical, legacy, then eligible upload ownership."""
    return _read(identity, include_retired=False, db=db)[0]


def inspect(identity: FileIdentity, *, db):
    """Return active owner and whether any routed identity exists."""
    return _read(identity, include_retired=True, db=db)
