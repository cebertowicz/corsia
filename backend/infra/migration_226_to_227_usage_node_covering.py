"""Schema 226 -> 227: a covering index for the per-task usage read.

``api.measurement_model_cost.MODEL_GROUPS_SQL`` sums each task node's calls through
``idx_llm_usage_plan_node``, which carries ``plan_node_id`` alone. Every match then has to be
fetched from ``llm_usage`` by rowid for the model, manifest, three token columns and the plan and
thread ids its join to ``plans`` tests. A node's calls sit scattered through the ledger, so each
task pays a page read per call: measured on a census-sized copy, that one statement read 1,006,816 KB
from the device for a 13 KB reply, 73% of the whole read.

This index carries every column that read takes from ``llm_usage``, so the probe answers from the
index and never touches the ledger. Measured on the same copy: 54,144 KB read instead of 1,006,816 KB,
and the same 70,200 rows with the same values.

``idx_llm_usage_plan_node`` stays: ``core.node_usage_groups`` forces it by name and it is narrower
for the reads that want only the id. Unforced reads keyed on ``plan_node_id`` (the where-to-look
cost read) may now plan through this index instead; it is the same key probe.

Runs inside the runner's transaction; it never commits or rolls back.
"""

from __future__ import annotations

import sqlite3

from infra.usage_schema import LLM_USAGE_NODE_COVERING_INDEX

INDEX = "idx_llm_usage_node_usage"
#: The statement ``infra.usage_schema`` declares, imported rather than copied: the schema test
#: compares a migrated database's stored definitions with a fresh one's, text for text.
CREATE_INDEX = LLM_USAGE_NODE_COVERING_INDEX


def migrate_226_to_227(db: sqlite3.Connection) -> None:
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "llm_usage" not in tables:
        return
    db.execute(CREATE_INDEX)
