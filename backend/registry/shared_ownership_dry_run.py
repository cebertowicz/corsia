"""Print who would own each file in one scope's shared tree, reading the database without changing it."""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from registry.shared_ownership_assignment import Assignment, inventory_shared_ownership


def _markdown(rows: tuple[Assignment, ...]) -> str:
    fallback = sum(row.rule == "fallback" for row in rows)
    unresolved = sum(row.unresolved_header is not None for row in rows)
    lines = [
        f"Conductor fallback: {fallback}", f"Unresolved Owner headers: {unresolved}", "",
        "| Path | Owner | Rule | Conflict | Trigger | Unresolved header |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    lines.extend(
        f"| {row.path} | {row.owner or ''} | {row.rule} | {str(row.conflict).lower()} "
        f"| {row.trigger or ''} | {row.unresolved_header or ''} |"
        for row in rows
    )
    return "\n".join(lines) + "\n"


_DRY_RUN_TABLES = {
    "artifact_identities", "artifact_registrations", "projects", "settings", "threads",
}


def _open_readonly_database(path: Path) -> sqlite3.Connection:
    try:
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise SystemExit(f"cannot open --db read-only: {exc}") from exc
    db.row_factory = sqlite3.Row
    found = {
        str(row[0])
        for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    missing = sorted(_DRY_RUN_TABLES - found)
    if missing:
        db.close()
        raise SystemExit(
            "--db is missing the CORSIA registry schema: " + ", ".join(missing)
        )
    return db


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--project-id")
    args = parser.parse_args()
    if args.apply or not args.dry_run:
        parser.error("only --dry-run is supported")
    db = _open_readonly_database(args.db)
    try:
        print(_markdown(inventory_shared_ownership(args.workspace, args.project_id, db=db)), end="")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    from infra.log_locals import drop_traceback_locals

    drop_traceback_locals()
    raise SystemExit(main())
