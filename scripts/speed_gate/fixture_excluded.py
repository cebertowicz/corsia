"""Tables the fixture deliberately does not fill, each with its reason.

The build seeds every table the volume census (``fixture_spec``) gives a figure for. A table in the schema
that it neither seeds nor lists here fails the build: a new table must be given a census figure or be listed
with a reason, so a read over it is never measured on an empty table by accident. Counts for the small
configuration tables are the production census of 2026-10-08.
"""

from __future__ import annotations

FTS_SHADOW = "FTS5 shadow table: SQLite maintains it from the rows of the indexed table"
DERIVED_ROLLUP = ("derived from llm_usage by the application's own rollup refresh, which the harness drains "
                  "inside the measured window")
DERIVED_NODE_GROUPS = ("derived from llm_usage by its own triggers as the fixture writes and attributes the ledger "
                       "(the state row comes from init_db); not seeded on its own")
PRESENCE_ROLLUP = ("derived from presence_visits by the application's own rollup refresh, which the harness drains "
                   "inside the measured window")
NOT_IN_CENSUS = "absent from the production census's table list, so there is no volume to reproduce"


def _small(count: int) -> str:
    return (f"{count} row(s) in production: the fixture keeps what init_db and the harness's test accounts "
            "create, not a copy of production's")


#: table -> reason it is not seeded.
EXCLUDED: dict[str, str] = {
    **{table: FTS_SHADOW for table in (
        "checkpoint_entry_search_fts_config", "checkpoint_entry_search_fts_data",
        "checkpoint_entry_search_fts_docsize", "checkpoint_entry_search_fts_idx",
        "checkpoints_fts_config", "checkpoints_fts_data", "checkpoints_fts_docsize", "checkpoints_fts_idx",
        "comment_fts_config", "comment_fts_data", "comment_fts_docsize", "comment_fts_idx",
        "messages_fts_config", "messages_fts_data", "messages_fts_docsize", "messages_fts_idx")},
    **{table: DERIVED_ROLLUP for table in (
        "llm_usage_hourly", "llm_usage_hourly_dirty", "llm_usage_hourly_state")},
    **{table: DERIVED_NODE_GROUPS for table in ("llm_usage_node_groups", "llm_usage_node_state")},
    **{table: PRESENCE_ROLLUP for table in (
        "presence_focus_rollup", "presence_focus_sets", "presence_focus_set_members", "presence_focus_rollup_state")},
    "models": _small(221),
    "settings": _small(106),
    "auth_tokens": _small(11),
    "model_pricing": _small(10),
    "network_servers": _small(7),
    "vendor_accounts": _small(7),
    "connections": _small(3),
    "provider_policies": _small(2),
    "project_policy_overrides": _small(1),
    "system_bulletin_identity": _small(1),
    "outcome_event_counters": _small(1),
    "users": _small(1),
    "feedback_recipient_migration_journal": "populated only by migration of legacy feedback; fresh fixtures have none",
    "file_cleanup_rollout": "singleton initialized by the schema; no production census for this new table",
    "file_keep_generation": "singleton initialized by the schema; no production census for this new table",
    **{table: NOT_IN_CENSUS for table in (
        "file_keep_entry_facts", "file_keep_paths", "file_keeps", "file_removal_panes", "file_removals")},
    "doc_comment_typed_places": ("new in schema 238, so no production census; one row per comment whose words people typed "
                                 "over and have not put back"),
    "checkpoint_sizes": ("new in schema 236, so no production census; one row per checkpoint installed since, read only by an "
                         "agent's restart_holds audit read, which the harness does not measure"),
    "doc_page_claims": ("new in schema 223, so no production census; at most one row per page task (node_id is "
                        "its key), only while a run of the agent has that task's page or the page is blocked after a "
                        "side run stopped at a usage limit; a run's row goes when that side run ends, the main run "
                        "moves to unrelated work, or the main run's turn ends on a settled task, and a blocked row "
                        "lasts until the thread's next break hands the page on"),
    "doc_page_news": ("new in schema 223, so no production census; a row is written only while a side run or a "
                      "blocked page keeps the main run from hearing it live, and the thread's next break that "
                      "delivers its note deletes all of that thread's rows"),

    "comment_identity_moves": ("written once by schema step 199 -> 200 and read only by its reverse script; "
                               "no request path reads it"),
    **{table: NOT_IN_CENSUS for table in (
        "action_drafts", "activity_draft_acknowledgements", "activity_rank_nudges", "activity_ranks", "artifact_approvals", "artifact_relocation_intents", "ask_places", "chat_comment_answers", "chat_comment_views", "chat_comments",
        "chat_visible_content",
        "connected_account_audit",
        "connected_account_reach", "connected_accounts",
        "connected_app_audit", "connected_app_reach", "connected_apps", "connection_rules",
        "credential_generations", "credential_item_sites", "credential_scope_removals", "credential_scopes",
        "credential_sequence", "credential_thread_removals",
        "doc_feedback_edit_items", "doc_suggestion_history", "durable_write_intents", "event_intake_records", "event_route_decisions",
        "event_rules",
        "email_screens", "held_replies", "key_store_entries", "key_write_attempts", "lesson_placement_checks",
        "limit_observations", "managed_process_retirements", "person_settings", "measure_breaks", "measure_definitions", "measure_keys",
        "plan_markdown_import_issues", "plan_markdown_imports",
        "plan_status_dirty", "project_inference_policies", "provider_availability",
        "saved_login_fill_audit", "saved_logins", "self_caused_events", "step_script_runs", "step_standards_receipts",
        "vendor_account_billing_facts", "vendor_account_billing_revisions")},
}

#: table -> (rows the fixture ends up with, why that is below its census target). The build compares every
#: table's stored rows with ``fixture_spec.target_rows``: a table below target fails the build unless it is
#: listed here with its exact actual count, so a shortfall is never an accident and a stale entry fails too.
SHORT: dict[str, tuple[int, str]] = {
    "plan_liveness_wakes": (830, "one row per thread (thread_id is UNIQUE); the fixture deliberately has 830 "
                                 "threads to match the visible sidebar list, below the census's 966 wakes"),
}
