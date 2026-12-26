"""Daily, read-only notice producer for installed library skills."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

from events.connectors.library import (
    INSTALLED_SKILL_TYPE,
    INSTALLED_PACK_TYPE,
    PACK_CHANGED_EVENT,
    PACK_WITHDRAWN_EVENT,
    ITEM_CHANGED_EVENT,
    ITEM_WITHDRAWN_EVENT,
    LIBRARY_CONNECTOR,
    LIBRARY_INTEGRATION,
)
from infra.db_async import run_off_db
from library.index import LibraryIndex, LibraryUnreachableError
from library.installed import local_edits, read_origin, follow_conductor
from library.items import corsia_authored, item_manifest, source_ref


log = logging.getLogger(__name__)
REFRESH_SECONDS = 24 * 60 * 60

INSTALLED_ROWS_SQL = """SELECT identities.external_id, identities.path, registrations.parent_thread_id, registrations.created_at, registrations.surfacing
    FROM artifact_identities AS identities
    JOIN artifact_registrations AS registrations ON registrations.artifact_id=identities.id
    WHERE identities.integration=? AND identities.type=? AND identities.state='active'
      AND registrations.relationship_state IN ('owner-active', 'owner-pinned')"""


def _installed_rows(db=None, *, artifact_type: str = INSTALLED_SKILL_TYPE) -> list[dict[str, Any]]:
    """Read only active installed-library artifacts, never scan the full registry."""
    from infra.database import get_db

    owned = db is None
    connection = db or get_db()
    try:
        rows = connection.execute(
            INSTALLED_ROWS_SQL, (LIBRARY_INTEGRATION, artifact_type),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        if owned:
            connection.close()


def produce_once(index: LibraryIndex) -> int:
    """Compare one index read with active installed artifacts and deliver notices."""
    from events.platform import DUPLICATE, deliver_platform_event_sync
    from infra.config import WORKSPACE
    from infra.user_profile import uses_community_improvements

    use_community_improvements = uses_community_improvements(Path(WORKSPACE))
    items = {item["name"]: item for item in index.items}
    delivered = 0
    rows = _installed_rows()
    _follow_conductors(rows)
    for row in rows:
        payload = _notice_payload(row, items, index.generations)
        if payload is None:
            continue
        if payload["event_type"] == ITEM_CHANGED_EVENT and not _offered(payload, items, use_community_improvements):
            continue
        deliveries = deliver_platform_event_sync(LIBRARY_CONNECTOR, payload)
        delivered += sum(delivery.outcome != DUPLICATE for delivery in deliveries)
    for row in _newest_pack_rows(_installed_rows(artifact_type=INSTALLED_PACK_TYPE)):
        payload = _pack_notice_payload(row, items, index.generations)
        if payload is None or (payload["event_type"] == PACK_CHANGED_EVENT and not _offered(payload, items, use_community_improvements)):
            continue
        deliveries = deliver_platform_event_sync(LIBRARY_CONNECTOR, payload)
        delivered += sum(delivery.outcome != DUPLICATE for delivery in deliveries)
    return delivered


def _follow_conductors(rows: list[dict[str, Any]]) -> None:
    """Notices route to a copy's owner, so a project's copies go to its current conductor first."""
    from infra.database import get_db, write_transaction

    projects = {row["external_id"].split("/")[1] for row in rows
                if isinstance(row.get("external_id"), str) and row["external_id"].startswith("project/")}
    if not projects:
        return
    db = get_db()
    try:
        for project_id in sorted(projects):
            with write_transaction(db, scope="library_follow_conductor") as conn:
                follow_conductor(project_id, conn)
    finally:
        db.close()


def _offered(payload: dict[str, Any], items: dict[str, dict[str, Any]], use_community_improvements: bool) -> bool:
    """A newer version is offered when the person uses community improvements or CORSIA wrote the item."""
    return use_community_improvements or corsia_authored(items[payload["name"]])


def _newest_pack_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compare only the highest installed version for each owner and pack."""
    import semver

    newest: dict[tuple[str, str], tuple[Any, dict[str, Any]]] = {}
    for row in rows:
        external_id = row.get("external_id")
        if not isinstance(external_id, str):
            continue
        parts = external_id.rsplit("/", 2)
        if len(parts) != 3 or parts[0] != row.get("parent_thread_id"):
            continue
        try:
            version = semver.Version.parse(parts[2])
        except ValueError:
            continue
        key = (parts[0], parts[1])
        if key not in newest or version > newest[key][0]:
            newest[key] = (version, row)
    return [entry[1] for entry in newest.values()]


def _pack_notice_payload(row: dict[str, Any], items: dict[str, dict[str, Any]], generations: dict[str, int]) -> dict[str, Any] | None:
    import semver

    external_id = row.get("external_id")
    if not isinstance(external_id, str):
        return None
    parts = external_id.rsplit("/", 2)
    if len(parts) != 3:
        return None
    _owner, name, version = parts
    item = items.get(name)
    if not item or item.get("kind") != "pack" or item.get("pack_kind") != "blueprint":
        return None
    if not item["withdrawn"]:
        try:
            if semver.Version.parse(item["version"]) <= semver.Version.parse(version):
                return None
        except ValueError:
            return None
    return {"event_type": PACK_WITHDRAWN_EVENT if item["withdrawn"] else PACK_CHANGED_EVENT,
            "external_id": external_id, "name": name,
            "installed_version": version, "library_version": item["version"],
            "item_manifest": item["digest"], "library_index_generation": generations.get(name, 0),
            "installed_at": row["created_at"], "edited": False, "changed_files": [],
            "withdrawn_reason": item.get("withdrawn_reason")}


def _notice_payload(
    row: dict[str, Any], items: dict[str, dict[str, Any]], index_generations: dict[str, int],
) -> dict[str, Any] | None:
    path = row.get("path")
    external_id = row.get("external_id")
    if not isinstance(path, str) or not isinstance(external_id, str):
        return None
    name = external_id.rpartition("/")[2]
    item = items.get(name)
    origin = read_origin(Path(path).parent)
    if item is None or item.get("kind", "skill") != "skill" or origin is None or not isinstance(origin.get("source"), str):
        return None
    edited, changed_files, exact = local_edits(Path(path).parent, origin)
    if not exact:
        # A copy without per-file digests can't say which file changed; don't call every file changed.
        changed_files = []
    base = {
        "external_id": external_id,
        "name": name,
        "installed_version": origin.get("version"),
        "library_version": item["version"],
        "item_manifest": item_manifest(item),
        "library_index_generation": index_generations.get(name, 0),
        "installed_at": origin.get("adopted_at"),
        "changed_files": changed_files,
        "edited": edited,
        "withdrawn_reason": item["withdrawn_reason"],
    }
    if item["withdrawn"]:
        return {"event_type": ITEM_WITHDRAWN_EVENT, **base}
    if origin["source"] != source_ref(item) or origin.get("item_manifest") != item_manifest(item):
        return {"event_type": ITEM_CHANGED_EVENT, **base}
    return None


async def _refresh_once() -> None:
    """Read the index once, then deliver its notices.

    Only the second step holds up a stop. It uses the database, so a cancelled refresh waits for it
    before the pool closes. The fetch waits on the network, for as long as a stalled connection
    likes, and writes nothing but its own cache file (replaced whole), so a stop by SIGTERM (quit,
    restart, update) leaves it behind. Ctrl+C still waits for it: Python joins its worker threads
    when it exits normally.
    """
    from library import load_index

    index = await asyncio.to_thread(load_index)  # Exactly one cache-backed raw-main read per refresh.
    await run_off_db(produce_once, index)


def _is_offline(error: Exception) -> bool:
    """Whether the index's source never answered. An HTTP error or an unreadable index is an answer someone must fix."""
    cause = error.__cause__
    return isinstance(error, LibraryUnreachableError) and isinstance(cause, OSError) and not isinstance(cause, HTTPError)


async def _refresh_and_log() -> None:
    """Run one refresh and log its failure. Being offline is ordinary, so it is a warning with no traceback."""
    try:
        await _refresh_once()
    except Exception as error:
        if _is_offline(error):
            cause = error.__cause__
            log.warning("library notice refresh skipped: %s (%s: %s)", error, type(cause).__name__, cause)
        else:
            log.exception("library notice refresh failed")


async def library_refresh_loop() -> None:
    """Run an initial check then one read-only producer pass per day."""
    while True:
        await _refresh_and_log()
        await asyncio.sleep(REFRESH_SECONDS)


def request_refresh() -> None:
    """Schedule one producer pass after an agent refreshes the library index."""
    import infra.app_loop as app_loop

    try:
        app_loop.submit(_refresh_and_log())
    except app_loop.AppLoopUnavailable:
        # Calls before startup and after shutdown have no live recipient; the
        # daily startup loop remains the recovery path.
        return
