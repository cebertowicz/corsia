"""Schema 227 -> 228: index artifact registrations by the plan task they were made under.

Settling or archiving a plan task retires the rows registered under it
(``registry.node_retirement.retire_registrations_for_node``). No index covered
``origin_plan_node_id``, so each task read the whole table while the write held the lock, and a
call that settles several tasks read it once for each. Measured on a synthetic copy with 290,000
rows, closing 13 tasks in one call took 6.0 s of CPU without this index and 11 ms with it.

Partial on ``IS NOT NULL``: the reads for rows with no task keep the plans they have.

Runs inside the runner's transaction; it never commits or rolls back.
"""

from __future__ import annotations

import sqlite3

from infra.artifact_registration_schema import ARTIFACT_REGISTRATION_ORIGIN_NODE_INDEX

INDEX = "idx_artifact_registrations_origin_node"
#: The statement ``infra.artifact_registration_schema`` declares, imported rather than copied, so an
#: upgraded database and a fresh one store the same definition.
CREATE_INDEX = ARTIFACT_REGISTRATION_ORIGIN_NODE_INDEX


def migrate_227_to_228(db: sqlite3.Connection) -> None:
    columns = {row[1] for row in db.execute("PRAGMA table_info(artifact_registrations)")}
    if "origin_plan_node_id" not in columns:
        return
    db.execute(CREATE_INDEX)
