"""Canonical model-pricing and LLM-usage ledger schema."""

from __future__ import annotations

from infra.limit_history_schema import LIMIT_HISTORY_SCHEMA_SQL
from infra.node_usage_schema import NODE_USAGE_SQL
from infra.usage_rollup_schema import USAGE_ROLLUP_SQL

LLM_USAGE_TURN_INDEX = "CREATE INDEX IF NOT EXISTS idx_llm_usage_turn ON llm_usage(turn_id) WHERE turn_id IS NOT NULL"
#: Every column the per-task usage read takes from the ledger, so its probe answers from the index
#: and never fetches a row (migration 226 -> 227; ``api.measurement_model_cost.MODEL_GROUPS_SQL``).
#: Declared once: the migration creates this text, and the schema test compares the two.
LLM_USAGE_NODE_COVERING_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_llm_usage_node_usage ON llm_usage(plan_node_id,model,"
    "context_manifest_id,prompt_tokens,completion_tokens,cache_creation_tokens,plan_id,thread_id) "
    "WHERE plan_node_id IS NOT NULL"
)

USAGE_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS model_pricing (
        id TEXT PRIMARY KEY,
        model TEXT NOT NULL,
        effective_date TEXT NOT NULL,
        input_cost_per_token REAL NOT NULL DEFAULT 0.0,
        output_cost_per_token REAL NOT NULL DEFAULT 0.0,
        cache_creation_cost_per_token REAL NOT NULL DEFAULT 0.0,
        cache_read_cost_per_token REAL NOT NULL DEFAULT 0.0,
        source TEXT NOT NULL DEFAULT 'litellm_sync',
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_model_pricing_lookup
        ON model_pricing(model, effective_date DESC);

    CREATE TABLE IF NOT EXISTS llm_usage (
        id TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL,
        turn_id TEXT,
        vendor_account_id TEXT REFERENCES vendor_accounts(id),
        model TEXT NOT NULL,
        prompt_tokens INTEGER DEFAULT 0,
        completion_tokens INTEGER DEFAULT 0,
        cache_creation_tokens INTEGER DEFAULT 0,
        cache_read_tokens INTEGER DEFAULT 0,
        total_tokens INTEGER DEFAULT 0,
        cost_usd REAL DEFAULT 0.0,
        ttft_ms INTEGER,
        plan_id TEXT,
        plan_node_id TEXT,
        plan_attempt_id TEXT,
        plan_commitment_id TEXT,
        plan_usage_role TEXT CHECK (
            plan_usage_role IS NULL OR plan_usage_role IN (
                'execution','delegation','verification','correction'
            )
        ),
        source TEXT NOT NULL DEFAULT 'conversation',
        created_at TEXT NOT NULL,
        context_manifest_id TEXT,
        reasoning_effort TEXT,
        -- Claude's 5m/1h prompt-cache write split, as the vendor reported it;
        -- NULL means it reported none that adds up to cache_creation_tokens.
        cache_creation_5m_tokens INTEGER,
        cache_creation_1h_tokens INTEGER,
        CHECK (
            (plan_id IS NULL AND plan_node_id IS NULL AND plan_attempt_id IS NULL
             AND plan_commitment_id IS NULL AND plan_usage_role IS NULL)
            OR
            (plan_id IS NOT NULL AND plan_node_id IS NOT NULL
             AND plan_attempt_id IS NOT NULL AND plan_commitment_id IS NOT NULL
             AND plan_usage_role IS NOT NULL)
        )
    );
    """ + LLM_USAGE_TURN_INDEX + """;
    CREATE INDEX IF NOT EXISTS idx_llm_usage_thread
        ON llm_usage(thread_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_llm_usage_commitment
        ON llm_usage(plan_commitment_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_llm_usage_model
        ON llm_usage(model, created_at);
    CREATE INDEX IF NOT EXISTS idx_llm_usage_source
        ON llm_usage(source, created_at);
    CREATE INDEX IF NOT EXISTS idx_llm_usage_plan_node
        ON llm_usage(plan_node_id) WHERE plan_node_id IS NOT NULL;
    """ + LLM_USAGE_NODE_COVERING_INDEX + """;
    CREATE INDEX IF NOT EXISTS idx_active_turns_plan_node
        ON active_turns(plan_node_id) WHERE plan_node_id IS NOT NULL;
    CREATE INDEX IF NOT EXISTS idx_llm_usage_context_manifest
        ON llm_usage(context_manifest_id) WHERE context_manifest_id IS NOT NULL;

    -- One content-addressed guidance list (core.guidance_manifest): refs and
    -- hashes only, never prompt text. Kept as long as the usage it explains.
    CREATE TABLE IF NOT EXISTS context_manifests (
        id TEXT PRIMARY KEY,
        harness TEXT NOT NULL,
        selector TEXT,
        resolved_model TEXT,
        resolved_model_source TEXT,
        entries_json TEXT NOT NULL CHECK (json_valid(entries_json)),
        entry_count INTEGER NOT NULL,
        created_at TEXT NOT NULL
    );

    -- One mid-Turn read of a SKILL.md through read_file.
    CREATE TABLE IF NOT EXISTS guidance_loads (
        id TEXT PRIMARY KEY,
        thread_id TEXT,
        turn_id TEXT,
        path TEXT NOT NULL,
        raw_sha256 TEXT NOT NULL,
        git_blob_oid TEXT NOT NULL,
        delivered_sha256 TEXT NOT NULL,
        byte_count INTEGER NOT NULL,
        partial INTEGER NOT NULL CHECK (partial IN (0, 1)),
        created_at TEXT NOT NULL,
        node_id TEXT,
        variant TEXT CHECK (variant IS NULL OR variant IN ('with', 'without', 'crossover')),
        checkpoint_generation_id TEXT,
        lesson_id TEXT,
        lesson_behavioral_sha256 TEXT,
        omission_reason TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_guidance_loads_turn
        ON guidance_loads(turn_id) WHERE turn_id IS NOT NULL;
    CREATE INDEX IF NOT EXISTS idx_guidance_loads_lesson_node
        ON guidance_loads(lesson_id, lesson_behavioral_sha256, node_id) WHERE lesson_id IS NOT NULL;
    CREATE INDEX IF NOT EXISTS idx_guidance_loads_trial_thread_time
        ON guidance_loads(thread_id, created_at, lesson_id, lesson_behavioral_sha256, id)
        WHERE variant='with' AND lesson_id IS NOT NULL AND lesson_behavioral_sha256 IS NOT NULL;

    -- One standards file a workflow step's doer received (or was only told of, or could
    -- not be read) at the step's start (core.step_standards). The revision is the sha256.
    CREATE TABLE IF NOT EXISTS step_standards_receipts (
        id TEXT PRIMARY KEY,
        node_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        turn_id TEXT,
        scope_kind TEXT NOT NULL CHECK (scope_kind IN ('workspace', 'project', 'agent')),
        scope_id TEXT NOT NULL,
        path TEXT NOT NULL,
        sha256 TEXT,
        bytes INTEGER,
        created_at TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('delivered', 'named')),
        error TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_step_standards_receipts_path
        ON step_standards_receipts(path, sha256);
    CREATE INDEX IF NOT EXISTS idx_step_standards_receipts_node
        ON step_standards_receipts(node_id);
""" + LIMIT_HISTORY_SCHEMA_SQL
# The hourly rollup Measurement reads in place of the ledger (``api.usage_rollup``).
USAGE_SCHEMA_SQL += USAGE_ROLLUP_SQL
# Each plan node's usage grouped at write (``core.node_usage_groups`` adds the triggers).
USAGE_SCHEMA_SQL += NODE_USAGE_SQL
