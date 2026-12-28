"""Schema 240 -> 241: records in a folder their project left before the leaving was noted say whose they are.

Giving a project another folder now notes the project on each record in the old one
(``registry.moved_files.note_folder_left``). A folder left before that has no note, and its
path no longer tells: no project's row names it. The threads that registered a record do, when
every one of them belongs to the same project. A record whose threads are of several projects,
of none, or gone stays as it is, so its owner stays unknown.

A project whose stored folder isn't a workspace reference may still be placed by its name or by
the last part of that folder, so records under either are left alone.

Not additive: it rewrites existing rows, so the runner takes the whole foreign-key check
(``FULL_CHECK_STEPS`` in the additive-step proof). It reads the database only, never the
folders, and logs its counts. A second run changes nothing.

Runs inside the runner's transaction; it never commits or rolls back.
"""

from __future__ import annotations

import logging
import time
from pathlib import PurePath
from urllib.parse import quote

log = logging.getLogger(__name__)

_NEEDS = {
    "projects": {"id", "name", "path"},
    "threads": {"id", "project_id"},
    "artifact_registrations": {"artifact_id", "parent_thread_id"},
    "artifact_identities": {"id", "integration", "external_id", "state", "metadata"},
}

_OF_ONE_PROJECT = """
    SELECT i.id, i.external_id, MIN(t.project_id)
      FROM artifact_identities i
      JOIN artifact_registrations r ON r.artifact_id=i.id
      LEFT JOIN threads t ON t.id=r.parent_thread_id
     WHERE i.integration='workspace' AND i.state='active' AND i.external_id LIKE 'workspace://%/projects/%/%'
       AND CASE WHEN json_valid(i.metadata) THEN json_extract(i.metadata,'$.zone') IS NOT NULL
                 AND json_extract(i.metadata,'$.left_by_project') IS NULL ELSE 0 END
     GROUP BY i.id
    HAVING COUNT(*)=COUNT(t.project_id) AND COUNT(DISTINCT t.project_id)=1"""


def _project_folder_name(reference: str) -> str | None:
    """``alpha`` in ``workspace://<id>/projects/alpha/...``, still encoded, or None for any other path."""
    parts = reference.split("/", 5)
    return parts[4] if len(parts) > 4 and parts[3] == "projects" else None


def _names_in_use(conn) -> set[str]:
    """Every folder name a project has or may be placed by, encoded as a stored reference is."""
    names: set[str] = set()
    for name, path in conn.execute("SELECT name, path FROM projects"):
        if isinstance(path, str) and path.startswith("workspace://"):
            names.add(_project_folder_name(path) or "")
            continue
        by_name = str(name or "").strip().lower().replace(" ", "-")
        names.update(quote(used, safe="-._~") for used in (by_name, PurePath(str(path or "")).name))
    return names


def migrate_240_to_241(conn) -> None:
    started = time.monotonic()
    # The older steps' tests reach this one on partial schemas.
    if any(not columns <= {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
           for table, columns in _NEEDS.items()):
        return
    in_use, read, left = _names_in_use(conn), 0, []
    for artifact_id, external_id, project_id in conn.execute(_OF_ONE_PROJECT):
        read += 1
        folder = _project_folder_name(external_id)
        if folder is not None and folder not in in_use:
            left.append((project_id, artifact_id))
    conn.executemany(
        "UPDATE artifact_identities SET metadata=json_set(metadata,'$.left_by_project',?) WHERE id=?", left)
    log.info("left project folders migration: records_read=%d noted=%d elapsed_ms=%.1f",
             read, len(left), (time.monotonic() - started) * 1000)
