"""Continuation trigger DDL, split out of ``infra.schema``."""

# Shared by fresh installs and migration 139, which made next_run_at nullable:
# a script only event rules start has no next run (no semicolon in this comment either).
AUTOMATION_SCHEDULES_SQL = """
    CREATE TABLE IF NOT EXISTS automation_schedules (
        id TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL REFERENCES threads(id),
        scope_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('clock', 'cadence', 'script')),
        spec TEXT NOT NULL,
        next_run_at TEXT CHECK (next_run_at IS NOT NULL OR kind = 'script'),
        last_run_at TEXT,
        runs INTEGER NOT NULL DEFAULT 0,
        max_runs INTEGER NOT NULL CHECK (max_runs > 0),
        state TEXT NOT NULL DEFAULT 'active'
            CHECK (state IN ('active', 'paused', 'cancelled', 'exhausted')),
        payload_json TEXT,
        created_by_actor TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        script_path TEXT,
        script_sha256 TEXT,
        timeout_seconds INTEGER,
        running_since TEXT,
        last_status TEXT,
        last_error TEXT,
        noted_at TEXT,
        last_measures TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_automation_schedules_due
        ON automation_schedules(state, next_run_at);
    CREATE INDEX IF NOT EXISTS idx_automation_schedules_scope
        ON automation_schedules(scope_id, next_run_at);
"""

STEP_SCRIPT_RUNS_SQL = """
    CREATE TABLE IF NOT EXISTS step_script_runs (
        run_id TEXT PRIMARY KEY,
        script_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        scope_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        attempt_id TEXT NOT NULL,
        stdin BLOB,
        state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'ended')),
        cause TEXT,
        created_at TEXT NOT NULL,
        started_at TEXT,
        ended_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_step_script_runs_state_created
        ON step_script_runs(state, created_at);
"""

CONTINUATION_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS continuation_triggers (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL CHECK (kind IN (
            't0_liveness', 't1_watchdog', 't2_watch_expiry',
            'restart_resume', 'automation_clock', 'plan_parent'
        )),
        thread_id TEXT NOT NULL REFERENCES threads(id),
        scope_id TEXT NOT NULL,
        subject_id TEXT,
        dedupe_key TEXT NOT NULL,
        idempotency_key TEXT,
        state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN (
            'pending', 'dispatched', 'delivered', 'deferred', 'suppressed',
            'stalled', 'cancelled', 'failed'
        )),
        reason TEXT,
        attempt INTEGER NOT NULL DEFAULT 0,
        deferrals INTEGER NOT NULL DEFAULT 0,
        cost_estimate_usd REAL NOT NULL DEFAULT 0.0,
        next_attempt_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        dispatched_at TEXT,
        settled_at TEXT
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_continuation_triggers_live
        ON continuation_triggers(dedupe_key)
        WHERE state IN ('pending', 'dispatched', 'deferred');
    CREATE INDEX IF NOT EXISTS idx_continuation_triggers_state
        ON continuation_triggers(state, next_attempt_at);
    CREATE INDEX IF NOT EXISTS idx_continuation_triggers_scope
        ON continuation_triggers(scope_id, created_at);
""" + AUTOMATION_SCHEDULES_SQL + STEP_SCRIPT_RUNS_SQL
