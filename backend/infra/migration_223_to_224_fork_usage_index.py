"""Schema 223 -> 224: the priceable-usage index counts document-review and comment side-run calls.

``core.measurement_token_contract`` now treats sources ``artifact_review`` and
``comment_side_run`` (both written by ``infra.fork_usage.record_fork_call``) as a
proven bucket contract, so the Measurement start lookup's WHERE text changed.
SQLite uses a partial index only when the query's WHERE matches the index's,
and ``CREATE INDEX IF NOT EXISTS`` leaves the old definition in place, so an
existing install would scan all of ``llm_usage``. Drop and recreate it.

The predicate is frozen here as literal text, like migration 146 -> 147, so
a later change to the live contract never rewrites what this step did.
"""

from __future__ import annotations

_INDEX = "idx_llm_usage_priceable_measurement_start"
_CREATE_INDEX = (
    f"CREATE INDEX IF NOT EXISTS {_INDEX} ON llm_usage(created_at)\n    WHERE "
    "typeof(prompt_tokens)='integer' AND prompt_tokens>=0 AND "
    "typeof(completion_tokens)='integer' AND completion_tokens>=0 AND "
    "typeof(cache_creation_tokens)='integer' AND cache_creation_tokens>=0 AND "
    "typeof(cache_read_tokens)='integer' AND cache_read_tokens>=0 AND "
    "(total_tokens IS NULL OR total_tokens=prompt_tokens+completion_tokens+"
    "cache_creation_tokens+cache_read_tokens) AND (CASE WHEN COALESCE(source,'') IN "
    "('external_harness:claude-code','checkpoint','artifact_review','comment_side_run',"
    "'host_access_action_review','host_access_application_review','thread_title') "
    "AND COALESCE(model,'') LIKE 'claude-code/%' THEN 1 WHEN COALESCE(source,'') IN "
    "('external_harness:codex','checkpoint','artifact_review','comment_side_run') AND COALESCE(model,'') LIKE "
    "'codex/%' AND length(id)=24 AND id NOT GLOB '*[^0-9a-f]*' THEN 1 WHEN "
    "COALESCE(source,'') IN ('host_access_action_review',"
    "'host_access_application_review','thread_title') AND COALESCE(model,'') LIKE "
    "'codex/%' THEN 1 WHEN COALESCE(source,'')='conversation' AND "
    "COALESCE(model,'') LIKE 'external@%' AND created_at>='2026-09-17' THEN 1 "
    "WHEN cache_creation_tokens=0 AND cache_read_tokens=0 AND "
    "COALESCE(source,'')<>'external_harness:codex' AND COALESCE(model,'') "
    "NOT LIKE 'codex/%' THEN 1 ELSE 0 END)=1"
)


def migrate_223_to_224(db) -> None:
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "llm_usage" not in tables:
        return
    db.execute(f"DROP INDEX IF EXISTS {_INDEX}")
    db.execute(_CREATE_INDEX)
