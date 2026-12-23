-- Database written by the v0.4.1 release's own setup code (data version 166), with made-up rows.
PRAGMA foreign_keys=OFF;
BEGIN;
CREATE TABLE settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
CREATE TABLE system_bulletin_identity (
        id INTEGER PRIMARY KEY CHECK(id=1), version TEXT NOT NULL,
        digest TEXT NOT NULL, files_json TEXT NOT NULL, reconciled_at TEXT
    );
CREATE TABLE system_bulletins (
        id TEXT PRIMARY KEY,
        source TEXT NOT NULL CHECK(source IN ('system_change','live')),
        state TEXT NOT NULL CHECK(state IN ('pending','skipped','delivered','acted','not_applicable','deferred','withdrawn')),
        disposition TEXT, delivery_id TEXT, delivered_at TEXT, acted_at TEXT, withdrawn_at TEXT, updated_at TEXT NOT NULL
    );
CREATE TABLE threads (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        profile TEXT DEFAULT 'personal',
        title TEXT DEFAULT 'New Chat',
        model TEXT,
        reasoning_effort TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        last_auto_retry_at TEXT,
        project_id TEXT REFERENCES projects(id),
        lifecycle_state TEXT DEFAULT 'active',
        dormant_at TEXT,
        archived_at TEXT,
        archived_reason TEXT,
        purged_at TEXT,
        pinned INTEGER DEFAULT 0,
        parent_thread_id TEXT REFERENCES threads(id),
        spawned_by TEXT REFERENCES threads(id),
        local_only INTEGER NOT NULL DEFAULT 0,
        confinement TEXT,
        confined_read_dirs TEXT,
        bootloader_files TEXT,
        pending_compaction_trigger TEXT,
        pending_compaction_detail TEXT,
        agent_enabled INTEGER DEFAULT 0,
        agent_responsibility TEXT,
        agent_paths TEXT,
        agent_domains TEXT,
        agent_status TEXT DEFAULT 'active',
        agent_notes TEXT,
        agent_roster_updated_at TEXT NOT NULL DEFAULT '1970-01-01T00:00:00+00:00',
        history_epoch INTEGER NOT NULL DEFAULT 0,
        runtime_context_epoch INTEGER NOT NULL DEFAULT 0 CHECK (typeof(runtime_context_epoch) = 'integer' AND runtime_context_epoch >= 0),
        last_context_change_seq INTEGER NOT NULL DEFAULT 0
            CHECK (typeof(last_context_change_seq) = 'integer' AND last_context_change_seq >= 0),
        execution_epoch INTEGER NOT NULL DEFAULT 0
            CHECK (typeof(execution_epoch) = 'integer' AND execution_epoch >= 0),
        pending_model TEXT,
        pending_execution_epoch INTEGER
            CHECK (pending_execution_epoch IS NULL OR (
                typeof(pending_execution_epoch) = 'integer'
                AND pending_execution_epoch > execution_epoch
            )),
        switch_after_input_order INTEGER
            CHECK (switch_after_input_order IS NULL OR (
                typeof(switch_after_input_order) = 'integer'
                AND switch_after_input_order >= 0
            )),
        switch_operation_id TEXT,
        switch_status TEXT
            CHECK (switch_status IS NULL OR switch_status IN (
                'preparing', 'ready', 'failed'
            )),
        switch_error TEXT,
        switch_requested_at TEXT,
        switch_actor_kind TEXT,
        switch_actor_id TEXT,
        switch_reason TEXT,
        switch_checkpoint_choice TEXT
            CHECK (switch_checkpoint_choice IS NULL OR switch_checkpoint_choice IN (
                'current', 'target'
            )),
        next_input_order INTEGER NOT NULL DEFAULT 1
            CHECK (typeof(next_input_order) = 'integer' AND next_input_order > 0),
        next_message_seq INTEGER NOT NULL DEFAULT 1
    );
CREATE TABLE plans (
        id TEXT PRIMARY KEY,
        owner_kind TEXT NOT NULL
            CHECK (owner_kind IN ('thread', 'project_scope', 'workspace_scope')),
        owner_id TEXT NOT NULL CHECK (length(trim(owner_id)) > 0),
        parent_plan_id TEXT REFERENCES plans(id),
        state TEXT NOT NULL DEFAULT 'active'
            CHECK (state IN ('active', 'paused', 'complete', 'archived')),
        revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        archived_at TEXT,
        top_open INTEGER NOT NULL DEFAULT 0,
        top_done INTEGER NOT NULL DEFAULT 0,
        top_failed INTEGER NOT NULL DEFAULT 0,
        top_closed INTEGER NOT NULL DEFAULT 0,
        top_in_work INTEGER NOT NULL DEFAULT 0,
        top_roots INTEGER NOT NULL DEFAULT 0,
        top_folded_done INTEGER NOT NULL DEFAULT 0,
        top_folded_failed INTEGER NOT NULL DEFAULT 0,
        top_folded_closed INTEGER NOT NULL DEFAULT 0,
        settled_events INTEGER NOT NULL DEFAULT 0,
        UNIQUE(owner_kind, owner_id)
    );
CREATE TABLE plan_nodes (
        id TEXT PRIMARY KEY,
        plan_id TEXT NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
        parent_id TEXT REFERENCES plan_nodes(id) ON DELETE CASCADE,
        order_key INTEGER NOT NULL CHECK (order_key >= 0),
        kind TEXT NOT NULL CHECK (kind IN ('phase', 'track', 'task')),
        title TEXT NOT NULL CHECK (length(trim(title)) > 0),
        description TEXT,
        intent TEXT,
        intent_node_id TEXT REFERENCES plan_nodes(id),
        workflow_ref TEXT,
        workflow_version TEXT,
        workflow_step TEXT,
        difficulty TEXT CHECK (
            difficulty IS NULL OR difficulty IN ('routine', 'standard', 'hard')
        ),
        size TEXT CHECK (
            size IS NULL OR size IN ('XS', 'S', 'M', 'L', 'XL', 'XXL', 'unknown')
        ),
        acceptance_criteria TEXT NOT NULL
            CHECK (length(trim(acceptance_criteria)) > 0),
        checkpoint_exception INTEGER NOT NULL DEFAULT 0
            CHECK (checkpoint_exception IN (0, 1)),
        state TEXT NOT NULL DEFAULT 'pending'
            CHECK (state IN (
                'pending', 'active', 'review_requested', 'accepted',
                'accepted_with_followup', 'failed', 'closed'
            )),
        assignee TEXT,
        spawn_kind TEXT,
        owner_thread_id TEXT REFERENCES threads(id),
        executor_thread_id TEXT REFERENCES threads(id),
        spawned_thread_id TEXT REFERENCES threads(id),
        follow_up_of TEXT REFERENCES plan_nodes(id),
        requirements_revision INTEGER NOT NULL DEFAULT 1
            CHECK (requirements_revision > 0),
        commitment_id TEXT NOT NULL REFERENCES plan_nodes(id),
        watchdog_budget_seconds INTEGER
            CHECK (watchdog_budget_seconds IS NULL OR watchdog_budget_seconds > 0),
        revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        archived_at TEXT,
        sent_back INTEGER NOT NULL DEFAULT 0 CHECK (sent_back IN (0, 1)),
        own_last_changed TEXT,
        listed INTEGER NOT NULL DEFAULT 0 CHECK (listed IN (0, 1)),
        child_in_work INTEGER NOT NULL DEFAULT 0,
        own_in_work INTEGER NOT NULL DEFAULT 0,
        sub_open INTEGER NOT NULL DEFAULT 0,
        sub_done INTEGER NOT NULL DEFAULT 0,
        sub_failed INTEGER NOT NULL DEFAULT 0,
        sub_closed INTEGER NOT NULL DEFAULT 0,
        sub_in_work INTEGER NOT NULL DEFAULT 0,
        prop_open INTEGER NOT NULL DEFAULT 0,
        prop_done INTEGER NOT NULL DEFAULT 0,
        prop_failed INTEGER NOT NULL DEFAULT 0,
        prop_closed INTEGER NOT NULL DEFAULT 0,
        prop_in_work INTEGER NOT NULL DEFAULT 0,
        folded INTEGER NOT NULL DEFAULT 0 CHECK (folded IN (0, 1)),
        folded_at TEXT,
        fold_bucket TEXT CHECK (fold_bucket IS NULL OR fold_bucket IN ('done', 'failed', 'closed')),
        child_folded_done INTEGER NOT NULL DEFAULT 0,
        child_folded_failed INTEGER NOT NULL DEFAULT 0,
        child_folded_closed INTEGER NOT NULL DEFAULT 0
    );
CREATE TABLE plan_node_intent_words (
        node_id TEXT NOT NULL REFERENCES plan_nodes(id) ON DELETE CASCADE,
        author TEXT NOT NULL CHECK (author IN ('person', 'agent')),
        source_kind TEXT NOT NULL CHECK (
            source_kind IN ('message', 'doc_comment', 'plan_decision_answer', 'plan_edit')
        ),
        source_id TEXT NOT NULL,
        quote TEXT NOT NULL CHECK (length(trim(quote)) > 0),
        role TEXT NOT NULL CHECK (role IN ('origin', 'bears_on', 'authority')),
        requirements_revision INTEGER NOT NULL CHECK (requirements_revision > 0),
        added_at TEXT NOT NULL
    );
CREATE TABLE plan_node_dependencies (
        node_id TEXT NOT NULL REFERENCES plan_nodes(id) ON DELETE CASCADE,
        depends_on_node_id TEXT NOT NULL
            REFERENCES plan_nodes(id) ON DELETE CASCADE,
        created_at TEXT NOT NULL,
        PRIMARY KEY (node_id, depends_on_node_id),
        CHECK (node_id <> depends_on_node_id)
    ) WITHOUT ROWID;
CREATE TABLE plan_node_attempts (
        id TEXT PRIMARY KEY,
        plan_id TEXT NOT NULL REFERENCES plans(id),
        node_id TEXT NOT NULL REFERENCES plan_nodes(id),
        executor_thread_id TEXT NOT NULL REFERENCES threads(id),
        requirements_revision INTEGER NOT NULL CHECK (requirements_revision > 0),
        attempt_ordinal INTEGER NOT NULL CHECK (attempt_ordinal > 0),
        selected_by_actor_id TEXT,
        provenance TEXT NOT NULL CHECK (length(trim(provenance)) > 0),
        selected_at TEXT NOT NULL,
        released_at TEXT,
        release_reason TEXT,
        UNIQUE(node_id, attempt_ordinal),
        CHECK ((released_at IS NULL) = (release_reason IS NULL))
    );
CREATE TABLE plan_tool_dispatches (
        id TEXT PRIMARY KEY,
        attempt_id TEXT NOT NULL REFERENCES plan_node_attempts(id),
        turn_id TEXT NOT NULL CHECK (length(trim(turn_id)) > 0),
        tool_name TEXT NOT NULL CHECK (length(trim(tool_name)) > 0),
        started_at TEXT NOT NULL,
        settled_at TEXT,
        outcome TEXT CHECK (
            outcome IS NULL OR outcome IN ('succeeded','refused','failed','unknown')
        ),
        result_message_id TEXT,
        CHECK ((settled_at IS NULL) = (outcome IS NULL))
    );
CREATE TABLE plan_node_events (
        id TEXT PRIMARY KEY,
        node_id TEXT NOT NULL REFERENCES plan_nodes(id),
        actor_id TEXT,
        provenance TEXT NOT NULL CHECK (length(trim(provenance)) > 0),
        event TEXT NOT NULL CHECK (length(trim(event)) > 0),
        prior_state TEXT,
        new_state TEXT,
        verification_result TEXT,
        causal_event_id TEXT REFERENCES plan_node_events(id),
        payload_json TEXT,
        created_at TEXT NOT NULL
    );
CREATE TABLE plan_node_holds (
        id TEXT PRIMARY KEY,
        node_id TEXT NOT NULL REFERENCES plan_nodes(id),
        kind TEXT NOT NULL CHECK (kind IN ('paused','blocked')),
        reason_key TEXT NOT NULL CHECK (length(trim(reason_key)) > 0),
        reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
        owner_kind TEXT NOT NULL CHECK (
            owner_kind IN ('user','thread','external','system')
        ),
        owner_id TEXT,
        created_by_actor_id TEXT,
        provenance TEXT NOT NULL CHECK (length(trim(provenance)) > 0),
        created_at TEXT NOT NULL,
        cleared_by_actor_id TEXT,
        cleared_at TEXT,
        clearance_event_id TEXT REFERENCES plan_node_events(id),
        CHECK (
            (cleared_by_actor_id IS NULL AND cleared_at IS NULL
             AND clearance_event_id IS NULL)
            OR
            (cleared_by_actor_id IS NOT NULL AND cleared_at IS NOT NULL
             AND clearance_event_id IS NOT NULL)
        )
    );
CREATE TABLE plan_ask_deferrals (
        hold_id TEXT PRIMARY KEY REFERENCES plan_node_holds(id),
        deferred_at TEXT NOT NULL
    );
CREATE TABLE plan_status_dirty (
        dirty_seq INTEGER PRIMARY KEY AUTOINCREMENT,
        plan_id TEXT NOT NULL UNIQUE
    );
CREATE TABLE plan_node_artifact_links (
        node_id TEXT NOT NULL REFERENCES plan_nodes(id) ON DELETE CASCADE,
        artifact_id TEXT NOT NULL REFERENCES artifact_identities(id),
        role TEXT NOT NULL CHECK (role IN ('input','result','attention','discussion')),
        actor_id TEXT,
        provenance TEXT NOT NULL CHECK (length(trim(provenance)) > 0),
        source_event_id TEXT,
        created_at TEXT NOT NULL,
        PRIMARY KEY (node_id, artifact_id, role)
    ) WITHOUT ROWID;
CREATE TABLE plan_mutation_receipts (
        plan_id TEXT NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
        mutation_id TEXT NOT NULL CHECK (length(trim(mutation_id)) > 0),
        actor_id TEXT NOT NULL CHECK (length(trim(actor_id)) > 0),
        operation TEXT NOT NULL CHECK (length(trim(operation)) > 0),
        request_fingerprint TEXT NOT NULL CHECK (length(request_fingerprint) = 64),
        result_json TEXT NOT NULL CHECK (length(trim(result_json)) > 0),
        created_at TEXT NOT NULL,
        PRIMARY KEY (plan_id, mutation_id)
    ) WITHOUT ROWID;
CREATE TABLE plan_markdown_imports (
        id TEXT PRIMARY KEY,
        artifact_id TEXT NOT NULL UNIQUE REFERENCES artifact_identities(id),
        observed_owner_thread_id TEXT,
        owner_thread_id TEXT REFERENCES threads(id),
        registration_id TEXT,
        plan_id TEXT UNIQUE,
        integration TEXT NOT NULL,
        artifact_type TEXT NOT NULL,
        external_id TEXT NOT NULL,
        source_path TEXT NOT NULL,
        artifact_updated_at TEXT NOT NULL,
        registration_updated_at TEXT,
        registration_state TEXT,
        source_sha256 TEXT CHECK (
            source_sha256 IS NULL OR length(source_sha256) = 64
        ),
        parser_version TEXT,
        manifest_json TEXT,
        source_map_json TEXT,
        status TEXT NOT NULL CHECK (
            status IN (
                'discovered', 'repair_required', 'ready',
                'imported', 'rolled_back'
            )
        ),
        applied_plan_hash TEXT,
        wake_snapshot_json TEXT,
        discovered_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        imported_at TEXT,
        rolled_back_at TEXT
    );
CREATE TABLE plan_markdown_import_issues (
        id TEXT PRIMARY KEY,
        import_id TEXT NOT NULL
            REFERENCES plan_markdown_imports(id) ON DELETE CASCADE,
        issue_order INTEGER NOT NULL CHECK (issue_order >= 0),
        code TEXT NOT NULL CHECK (length(trim(code)) > 0),
        message TEXT NOT NULL CHECK (length(trim(message)) > 0),
        source_line INTEGER CHECK (source_line IS NULL OR source_line > 0),
        detail_json TEXT,
        created_at TEXT NOT NULL,
        UNIQUE(import_id, issue_order)
    );
CREATE TABLE plan_events (
        id TEXT PRIMARY KEY,
        plan_id TEXT NOT NULL REFERENCES plans(id),
        actor_id TEXT,
        provenance TEXT NOT NULL CHECK (length(trim(provenance)) > 0),
        event TEXT NOT NULL CHECK (length(trim(event)) > 0),
        prior_state TEXT,
        new_state TEXT,
        payload_json TEXT,
        created_at TEXT NOT NULL
    );
CREATE TABLE plan_unattributed_dispatches (
        turn_id TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL,
        call_count INTEGER NOT NULL CHECK (call_count > 0),
        plan_state TEXT NOT NULL CHECK (plan_state IN ('active', 'paused', 'none')),
        created_at TEXT NOT NULL
    );
CREATE TABLE plan_pane_views (
        user_id TEXT NOT NULL,
        thread_id TEXT NOT NULL REFERENCES threads(id),
        seen_through TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (user_id, thread_id)
    );
CREATE TABLE continuation_triggers (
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
CREATE TABLE automation_schedules (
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
CREATE TABLE messages (
        id TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL REFERENCES threads(id),
        role TEXT NOT NULL,
        content TEXT NOT NULL,
        metadata TEXT,
        created_at TEXT NOT NULL,
        delivery_state TEXT NOT NULL DEFAULT 'delivered'
            CHECK (delivery_state IN ('queued', 'delivered', 'ambiguous', 'cancelled', 'failed')),
        delivery_error TEXT,
        delivery_revision INTEGER NOT NULL DEFAULT 1
            CHECK (typeof(delivery_revision) = 'integer' AND delivery_revision > 0),
        input_order INTEGER
            CHECK (input_order IS NULL OR (
                typeof(input_order) = 'integer' AND input_order > 0
            )),
        delivery_intent TEXT
            CHECK (delivery_intent IS NULL OR delivery_intent IN (
                'apply_now', 'queue_after_turn'
            )),
        target_execution_epoch INTEGER
            CHECK (target_execution_epoch IS NULL OR (
                typeof(target_execution_epoch) = 'integer'
                AND target_execution_epoch >= 0
            )),
        target_model TEXT,
        -- The condition a queued plan wake was collected for, judged again when
        -- a Turn would claim it. Outside the payload FIFO admission compares
        -- for duplicate identity, so a redelivery is still the same input.
        continuation_condition TEXT CHECK (continuation_condition IS NULL
            OR json_type(continuation_condition) = 'object'),
        delivery_options TEXT
            CHECK (delivery_options IS NULL OR (
                json_valid(delivery_options)
                AND json_type(delivery_options) = 'object'
            )),
        delivery_attempt_id TEXT,
        write_started_at TEXT,
        write_outcome TEXT
            CHECK (write_outcome IS NULL OR write_outcome IN (
                'accepted', 'proved_no_write', 'ambiguous'
            )),
        active_turn_id TEXT,
        next_attempt_at TEXT,
        seq INTEGER
    );
CREATE TABLE chat_comments (
    thread_id TEXT NOT NULL,
    target_message_id TEXT NOT NULL,
    user_message_id TEXT NOT NULL,
    cid TEXT NOT NULL,
    created_at TEXT NOT NULL,
    root_user_message_id TEXT,
    root_cid TEXT,
    PRIMARY KEY (user_message_id, cid)
);
CREATE TABLE chat_comment_views (
    user_id TEXT NOT NULL,
    user_message_id TEXT NOT NULL,
    cid TEXT NOT NULL,
    seen_at TEXT NOT NULL,
    PRIMARY KEY (user_message_id, cid, user_id)
);
CREATE TABLE chat_comment_answers (
    thread_id TEXT NOT NULL,
    user_message_id TEXT NOT NULL,
    cid TEXT NOT NULL,
    assistant_message_id TEXT NOT NULL,
    answered_at TEXT NOT NULL,
    PRIMARY KEY (assistant_message_id, cid)
);
CREATE TABLE checkpoints (
    generation_order INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    -- The cascade never fires at runtime: connections do not enable PRAGMA
    -- foreign_keys. Thread delete and purge remove these rows through
    -- infra.checkpoints.delete_thread_checkpoints (#2291). Migration 65 -> 66
    -- removed the rows earlier deletes left behind.
    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    history_epoch INTEGER NOT NULL,
    previous_generation_id TEXT,
    through_seq INTEGER NOT NULL,
    through_message_id TEXT NOT NULL,
    trigger TEXT NOT NULL CHECK (trigger IN ('manual','pressure','model_switch','idle','agent')),
    mode TEXT NOT NULL CHECK (mode IN ('warm','cold')),
    status TEXT NOT NULL CHECK (
        status IN ('running','captured','installed','overtaken','failed','cancelled')
    ),
    source_harness TEXT NOT NULL,
    source_model TEXT NOT NULL,
    writer_harness TEXT NOT NULL,
    writer_model TEXT NOT NULL,
    originating_turn_id TEXT,
    first_included_seq INTEGER,
    continuity_base_revision INTEGER NOT NULL,
    continuity_base_snapshot_json TEXT NOT NULL,
    raw_result TEXT,
    continuity_snapshot_json TEXT,
    usage_json TEXT,
    error TEXT,
    started_at TEXT NOT NULL,
    captured_at TEXT,
    installed_at TEXT,
    ended_at TEXT,
    artifact_snapshot_json TEXT,
    plan_status_snapshot_json TEXT,
    -- The creation time of the boundary message this checkpoint's narrative
    -- covers (#3196): the rendered checkpoint dates its own history from it.
    -- NULL on rows installed before this column existed; never backfilled.
    through_at TEXT
);
CREATE TABLE checkpoint_entry_search (
    -- The cascade never fires at runtime: connections do not enable PRAGMA
    -- foreign_keys. Thread delete and purge remove these rows through
    -- infra.checkpoints.delete_thread_checkpoints (#2291). Migration 65 -> 66
    -- removed the rows earlier deletes left behind.
    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    history_epoch INTEGER NOT NULL,
    entry_id INTEGER NOT NULL CHECK (entry_id > 0),
    revision INTEGER NOT NULL CHECK (revision >= 0),  -- 0: entry carried none
    field TEXT NOT NULL,
    search_text TEXT NOT NULL,
    first_generation_order INTEGER NOT NULL
        REFERENCES checkpoints(generation_order) ON DELETE CASCADE,
    last_generation_order INTEGER NOT NULL
        REFERENCES checkpoints(generation_order) ON DELETE CASCADE,
    PRIMARY KEY (thread_id, history_epoch, entry_id, revision)
);
CREATE TABLE checkpoint_staged_edits (
    checkpoint_id TEXT NOT NULL REFERENCES checkpoints(id) ON DELETE CASCADE,
    edit_order INTEGER NOT NULL,
    operation TEXT NOT NULL CHECK (operation IN ('add','replace','drop','review')),
    entry_id INTEGER NOT NULL CHECK (entry_id > 0),
    field TEXT NOT NULL,
    body TEXT CHECK (body IS NULL OR json_valid(body)),
    reason TEXT,
    source_ref TEXT,
    base_entry_revision INTEGER,
    outcome TEXT NOT NULL DEFAULT 'pending'
        CHECK (outcome IN ('pending','applied','conflict')),
    outcome_detail TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    resolved_at TEXT,
    PRIMARY KEY (checkpoint_id, edit_order)
);
CREATE TABLE continuity_store (
        thread_id TEXT NOT NULL
            REFERENCES threads(id) ON DELETE CASCADE,
        history_epoch INTEGER NOT NULL,
        -- What a staged fold patch is compared against. Bumped on every write,
        -- so a fold that read revision N cannot land after someone else wrote.
        revision INTEGER NOT NULL DEFAULT 0,
        -- Ids are small integers so a model can address them in a tool call.
        next_entry_id INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (thread_id, history_epoch)
    );
CREATE TABLE continuity_entries (
        thread_id TEXT NOT NULL
            REFERENCES threads(id) ON DELETE CASCADE,
        history_epoch INTEGER NOT NULL,
        entry_id INTEGER NOT NULL CHECK (entry_id > 0),
        field TEXT NOT NULL,
        body TEXT NOT NULL CHECK (json_valid(body)),
        revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0),
        state TEXT NOT NULL DEFAULT 'active'
            CHECK (state IN ('active', 'retired')),
        -- A retirement carries why, and the evidence for why. Both or neither.
        retired_reason TEXT,
        retired_source_ref TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        -- The checkpoint placement mark (core/placement_marks.py). A mark
        -- applies to one entry revision; a later revision is unmarked again.
        placement_state TEXT CHECK (placement_state IS NULL OR placement_state IN (
            'reaffirmed','selected','written','already','proposed','stays',
            'refused'
        )),
        placement_revision INTEGER,
        placement_detail TEXT,
        -- When the checkpoint review last gave a verdict on this entry; the
        -- rotating review queue orders by it (core/placement_review.py).
        reviewed_at TEXT,
        PRIMARY KEY (thread_id, history_epoch, entry_id),
        CHECK (
            (state = 'active' AND retired_reason IS NULL)
            OR (state = 'retired' AND length(trim(retired_reason)) > 0)
        )
    );
CREATE TABLE thread_presence (
        user_id TEXT NOT NULL,
        thread_id TEXT NOT NULL REFERENCES threads(id),
        present INTEGER NOT NULL DEFAULT 0 CHECK (present IN (0, 1)),
        last_entered_at TEXT NOT NULL,
        last_exited_at TEXT,
        previous_entered_at TEXT,
        -- The exit time this visit will record: back-dated to the moment the
        -- user stopped being here (hidden, last input, last confirmation).
        exit_pending_at TEXT,
        -- When the server detected that exit. The merge window runs from here,
        -- never from the back-dated exit_pending_at.
        exit_pending_since TEXT,
        exit_pending_reason TEXT CHECK (exit_pending_reason IS NULL
            OR exit_pending_reason IN (
                'navigated', 'hidden', 'idle', 'disconnected', 'restart'
            )),
        last_confirmed_at TEXT NOT NULL,
        turn_order_at_exit INTEGER,
        away_seconds INTEGER,
        turns_while_away INTEGER,
        updated_at TEXT NOT NULL,
        -- Seen state for the update dot: Mark read raises the seen boundary
        -- to this time; Mark unread keeps the dot on until a visit opens.
        marked_read_at TEXT,
        marked_unread_at TEXT,
        -- The visit's closed focus spans, a JSON array of [start, end] pairs,
        -- and the start of the open one. NULL spans: the visit predates focus
        -- tracking and counts whole.
        focus_spans TEXT,
        focus_since TEXT,
        PRIMARY KEY (user_id, thread_id)
    );
CREATE TABLE presence_visits (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        surface TEXT NOT NULL CHECK (length(trim(surface)) > 0),
        thread_id TEXT,
        project_id TEXT,
        object_id TEXT,
        entered_at TEXT NOT NULL,
        exited_at TEXT NOT NULL,
        seconds INTEGER NOT NULL CHECK (seconds >= 0),
        sessions INTEGER NOT NULL CHECK (sessions > 0),
        exit_reason TEXT NOT NULL CHECK (exit_reason IN (
            'navigated', 'hidden', 'idle', 'disconnected', 'restart'
        )),
        focus_spans TEXT
    );
CREATE TABLE presence_focus_rollup (
        user_id TEXT NOT NULL, bucket TEXT NOT NULL, set_id INTEGER NOT NULL, seconds REAL NOT NULL,
        PRIMARY KEY (user_id, bucket, set_id)
    ) WITHOUT ROWID;
CREATE TABLE presence_focus_sets (
        id INTEGER PRIMARY KEY, signature TEXT NOT NULL UNIQUE
    );
CREATE TABLE presence_focus_set_members (
        set_id INTEGER NOT NULL, thread_id TEXT, project_id TEXT
    );
CREATE TABLE presence_focus_rollup_state (
        id INTEGER PRIMARY KEY CHECK (id = 1), definition TEXT NOT NULL, built_through TEXT NOT NULL
    );
CREATE TABLE thread_updates (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        thread_id   TEXT NOT NULL REFERENCES threads(id),
        kind        TEXT NOT NULL CHECK (kind IN (
                      'marked',
                      'done', 'done_follow_up', 'failed', 'closed', 'blocked', 'person_step')),
        source_kind TEXT NOT NULL CHECK (source_kind IN ('message', 'plan_event')),
        source_id   TEXT NOT NULL,
        -- Navigation only: no foreign key, so the card outlives its node.
        node_id     TEXT,
        title       TEXT,
        after_seq   INTEGER NOT NULL CHECK (after_seq >= 0),
        created_at  TEXT NOT NULL,
        UNIQUE (source_kind, source_id),
        CHECK ((kind = 'marked' AND source_kind = 'message') OR
               (kind != 'marked' AND source_kind = 'plan_event')),
        CHECK ((kind = 'marked' AND title IS NULL) OR
               (kind != 'marked' AND title IS NOT NULL AND length(trim(title)) > 0)),
        CHECK (kind = 'marked' OR node_id IS NOT NULL)
    );
CREATE TABLE action_drafts (
        id                TEXT PRIMARY KEY,
        thread_id         TEXT NOT NULL REFERENCES threads(id),
        kind              TEXT NOT NULL CHECK (kind IN ('email', 'invite')),
        path              TEXT NOT NULL,
        target_json       TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(target_json)),
        state             TEXT NOT NULL DEFAULT 'open'
                          CHECK (state IN ('open', 'sending', 'sent', 'discarded')),
        recorded_revision TEXT NOT NULL,
        recorded_at       TEXT NOT NULL,
        created_at        TEXT NOT NULL,
        sent_at           TEXT,
        external_id       TEXT
    );
CREATE TABLE email_screens (
        account        TEXT NOT NULL,
        message_id     TEXT NOT NULL,
        status         TEXT NOT NULL
                       CHECK (status IN ('screened', 'pending', 'unavailable', 'failed')),
        kind           TEXT,
        needs_person   TEXT CHECK (needs_person IN ('now', 'today', 'no')),
        injection      INTEGER CHECK (injection IN (0, 1)),
        injection_rule TEXT,
        model_id       TEXT,
        screened_at    TEXT NOT NULL,
        attempts       INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY (account, message_id)
    );
CREATE TABLE outcome_events (
        id              TEXT PRIMARY KEY,
        dedupe_key      TEXT NOT NULL UNIQUE CHECK (length(trim(dedupe_key)) > 0),
        event_name      TEXT NOT NULL CHECK (length(trim(event_name)) > 0),
        source          TEXT NOT NULL
                          CHECK (source IN ('github', 'corsia', 'agent', 'otlp')),
        provenance      TEXT NOT NULL
                          CHECK (provenance IN (
                            'observed', 'imported', 'instrumented', 'agent_recorded')),
        ts              TEXT NOT NULL,
        observed_ts     TEXT NOT NULL,
        subject_key     TEXT,
        project_id      TEXT,
        agent_thread_id TEXT,
        attribution     TEXT CHECK (attribution IS NULL OR attribution IN (
                          'title_prefix', 'body_owner', 'branch', 'caller', 'none')),
        corroborated_by TEXT,
        attributes      TEXT NOT NULL
                          CHECK (json_valid(attributes)
                                 AND json_type(attributes) = 'object'),
        retracted_at    TEXT
    );
CREATE TABLE outcome_event_counters (
        counter TEXT NOT NULL CHECK (counter IN (
            'duplicate_ignored', 'attribute_dropped', 'mapping_failed',
            'name_undeclared', 'namespace_not_owned',
            'record_refused', 'unversioned')),
        event_name TEXT NOT NULL,
        agent_thread_id TEXT NOT NULL DEFAULT '',
        day TEXT NOT NULL DEFAULT '0000-00-00',
        n INTEGER NOT NULL DEFAULT 0 CHECK (n >= 0),
        PRIMARY KEY (agent_thread_id, day, event_name, counter)
    );
CREATE TABLE measure_definitions (
        owner_thread_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('event', 'kpi', 'view')),
        name TEXT NOT NULL,
        version INTEGER NOT NULL CHECK (version > 0),
        spec_json TEXT NOT NULL CHECK (json_valid(spec_json)),
        file_path TEXT NOT NULL,
        file_sha256 TEXT NOT NULL,
        synced_at TEXT NOT NULL,
        removed INTEGER NOT NULL DEFAULT 0 CHECK (removed IN (0, 1)),
        version_attr TEXT,
        PRIMARY KEY (owner_thread_id, kind, name, version)
    );
CREATE TABLE lesson_placement_checks (
        thread_id TEXT NOT NULL REFERENCES threads(id),
        history_epoch INTEGER NOT NULL,
        entry_id INTEGER NOT NULL,
        revision INTEGER NOT NULL,
        check_name TEXT NOT NULL,
        flag TEXT NOT NULL,
        override_reason TEXT,
        created_at TEXT NOT NULL,
        PRIMARY KEY (thread_id, history_epoch, entry_id, revision, check_name, flag)
    );
CREATE TABLE provider_availability (
        harness TEXT NOT NULL CHECK (length(trim(harness)) > 0),
        provider TEXT NOT NULL CHECK (length(trim(provider)) > 0),
        account_scope TEXT NOT NULL CHECK (length(trim(account_scope)) > 0),
        -- 'available' is deleted. A positive latch is the same bug mirrored,
        -- and absence of a live row already means "no observed block".
        status TEXT NOT NULL
            CHECK (status IN ('transient_backoff','quota_exhausted')),
        observed_at TEXT NOT NULL CHECK (length(trim(observed_at)) > 0),
        reset_at TEXT CHECK (reset_at IS NULL OR length(trim(reset_at)) > 0),
        source TEXT NOT NULL CHECK (length(trim(source)) > 0),
        -- Rank so a transport guess cannot erase live provider evidence.
        -- provider_contract* = 2, transport:* = 1.
        evidence_rank INTEGER NOT NULL CHECK (evidence_rank IN (1, 2)),
        evidence_json TEXT NOT NULL
            CHECK (json_valid(evidence_json) AND json_type(evidence_json)='object'),
        -- Renamed from refresh_not_before, and the rename is load-bearing:
        -- "refresh_not_before" semantically licenses extension, which is how
        -- the read path legally pushed the block forward forever. "expires_at"
        -- means after this the row is not evidence, and nothing may extend it.
        expires_at TEXT NOT NULL CHECK (length(trim(expires_at)) > 0),
        updated_at TEXT NOT NULL CHECK (length(trim(updated_at)) > 0),
        PRIMARY KEY (harness, provider, account_scope),
        CHECK (
            (status='quota_exhausted' AND reset_at IS NOT NULL)
            OR (status!='quota_exhausted' AND reset_at IS NULL)
        ),
        CHECK (expires_at > observed_at),
        -- Bounded horizon per status: 6h quota, 15min transient.
        CHECK (
            julianday(expires_at) - julianday(observed_at)
            <= CASE status WHEN 'quota_exhausted' THEN 0.25 ELSE 0.0104166 END
        ),
        CHECK (status <> 'quota_exhausted' OR expires_at <= reset_at),
        CHECK (evidence_rank <> 2 OR source LIKE 'provider_contract%')
    );
CREATE TABLE model_profiles (
        model_id TEXT PRIMARY KEY,
        context_window INTEGER,
        temperature REAL,
        parallel_slots INTEGER DEFAULT 1,
        reasoning_budget INTEGER DEFAULT -1,
        flash_attention INTEGER DEFAULT 1,
        custom_args TEXT,
        max_tokens INTEGER,
        updated_at TEXT
    );
CREATE TABLE active_turns (
        turn_order INTEGER PRIMARY KEY AUTOINCREMENT,
        id TEXT NOT NULL UNIQUE,
        thread_id TEXT NOT NULL REFERENCES threads(id),
        execution_epoch INTEGER NOT NULL
            CHECK (typeof(execution_epoch) = 'integer' AND execution_epoch >= 0),
        model TEXT NOT NULL CHECK (length(trim(model)) > 0),
        status TEXT NOT NULL DEFAULT 'running'
            CHECK (status IN (
                'running', 'waiting_retry', 'completed', 'cancelled', 'error'
            )),
        started_at TEXT NOT NULL,
        ended_at TEXT,
        error TEXT,
        boot_epoch TEXT NOT NULL CHECK (length(trim(boot_epoch)) > 0),
        retry_at TEXT,
        idle_checkpoint_pending INTEGER NOT NULL DEFAULT 0
            CHECK (typeof(idle_checkpoint_pending)='integer' AND idle_checkpoint_pending IN (0,1)),
        usage_receipts_json TEXT NOT NULL DEFAULT '{}'
            CHECK (
                json_valid(usage_receipts_json)
                AND json_type(usage_receipts_json)='object'
            ),
        plan_id TEXT,
        plan_node_id TEXT,
        plan_attempt_id TEXT,
        plan_commitment_id TEXT,
        plan_usage_role TEXT CHECK (
            plan_usage_role IS NULL OR plan_usage_role IN (
                'execution','delegation','verification','correction'
            )
        ),
        vendor_account_id TEXT REFERENCES vendor_accounts(id),
        context_manifest_id TEXT, guidance_load_status TEXT,
        context_manifest_status TEXT DEFAULT 'unbound',
        CHECK (status != 'waiting_retry' OR retry_at IS NOT NULL),
        CHECK (
            (plan_id IS NULL AND plan_node_id IS NULL AND plan_attempt_id IS NULL
             AND plan_commitment_id IS NULL AND plan_usage_role IS NULL)
            OR
            (plan_id IS NOT NULL AND plan_node_id IS NOT NULL
             AND plan_attempt_id IS NOT NULL AND plan_commitment_id IS NOT NULL
             AND plan_usage_role IS NOT NULL)
        )
    );
CREATE TABLE context_bootloader_events (
        id TEXT PRIMARY KEY,
        actor_user_id TEXT,
        actor_thread_id TEXT REFERENCES threads(id),
        scope TEXT NOT NULL,
        target_id TEXT NOT NULL,
        action TEXT NOT NULL,
        files_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
CREATE TABLE projects (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        path TEXT,
        description TEXT,
        status TEXT DEFAULT 'active',
        accent_color TEXT,
        doc_roots TEXT,
        bootloader_files TEXT,
        conductor_thread_id TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
CREATE TABLE project_inference_policies (
        project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
        cloud_models_off INTEGER NOT NULL DEFAULT 0 CHECK (cloud_models_off IN (0,1))
    );
CREATE TABLE project_repo_policies (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        repo_name TEXT NOT NULL,
        repo_path TEXT NOT NULL,
        pinned_branch TEXT
            CHECK (pinned_branch IS NULL OR length(trim(pinned_branch)) > 0),
        protect_base_checkout INTEGER NOT NULL DEFAULT 1
            CHECK (protect_base_checkout IN (0, 1)),
        PRIMARY KEY (project_id, repo_name)
    );
CREATE TABLE host_access_leases (
        id TEXT PRIMARY KEY,
        root_thread_id TEXT NOT NULL REFERENCES threads(id),
        user_id TEXT NOT NULL,
        state TEXT NOT NULL
            CHECK (
                state IN (
                    'reviewing',
                    'awaiting_user',
                    'activating',
                    'active',
                    'expired',
                    'revoked',
                    'blocked',
                    'rejected'
                )
            ),
        purpose TEXT NOT NULL CHECK (length(trim(purpose)) > 0),
        plan TEXT NOT NULL CHECK (length(trim(plan)) > 0),
        requested_duration_seconds INTEGER NOT NULL
            CHECK (
                requested_duration_seconds >= 1
                AND requested_duration_seconds <= 1800
            ),
        expected_resources TEXT,
        persistent_effects TEXT,
        rollback_plan TEXT,
        forbidden_effects TEXT,
        requesting_project_id TEXT,
        repo_policy_snapshot TEXT NOT NULL DEFAULT '[]',
        repo_policy_hash TEXT NOT NULL DEFAULT
            'ae3e2aca0c674a9150813698f7e5f14cd135a0dcd9324ead8044b85cd95ec70e',
        requested_policy_exceptions TEXT NOT NULL DEFAULT '[]',
        application_hash TEXT NOT NULL,
        revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0),
        reviewer_model TEXT,
        application_review_result TEXT,
        application_reviewed_at TEXT,
        user_decision TEXT
            CHECK (
                user_decision IS NULL
                OR user_decision IN ('approved', 'rejected')
            ),
        user_decided_at TEXT,
        activated_at TEXT,
        activation_wake_delivered_at TEXT,
        expires_at TEXT,
        terminal_reason TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
CREATE TABLE host_access_action_reviews (
        id TEXT PRIMARY KEY,
        lease_id TEXT NOT NULL
            REFERENCES host_access_leases(id) ON DELETE CASCADE,
        lease_revision INTEGER NOT NULL CHECK (lease_revision > 0),
        thread_id TEXT NOT NULL REFERENCES threads(id),
        tool_name TEXT NOT NULL CHECK (length(trim(tool_name)) > 0),
        action_hash TEXT NOT NULL,
        redacted_descriptor TEXT NOT NULL,
        reviewer_model TEXT NOT NULL,
        verdict TEXT NOT NULL CHECK (verdict IN ('allow', 'block', 'revoke')),
        reason TEXT NOT NULL,
        permit_id TEXT,
        permit_expires_at TEXT,
        permit_consumed_at TEXT,
        created_at TEXT NOT NULL
    );
CREATE TABLE managed_process_handles (
        handle TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL,
        turn_id TEXT NOT NULL,
        lease_id TEXT,
        description TEXT,
        long_running INTEGER NOT NULL DEFAULT 0 CHECK (long_running IN (0, 1)),
        pid INTEGER NOT NULL,
        pgid INTEGER NOT NULL,
        creation_fingerprint TEXT NOT NULL,
        log_path TEXT NOT NULL,
        state TEXT NOT NULL,
        outcome TEXT,
        reason TEXT,
        exit_code INTEGER,
        started_at TEXT NOT NULL,
        last_output_at TEXT,
        stalled_since TEXT,
        stall_after_seconds INTEGER,
        max_lifetime_seconds INTEGER,
        ended_at TEXT,
        log_truncated INTEGER NOT NULL DEFAULT 0 CHECK (log_truncated IN (0, 1)),
        event_message_id TEXT
    );
CREATE TABLE managed_process_retirements (
        handle TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL,
        head_log_name TEXT NOT NULL,
        tail_log_name TEXT,
        staged_at TEXT NOT NULL
    );
CREATE TABLE model_pricing (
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
CREATE TABLE llm_usage (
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
        CHECK (
            (plan_id IS NULL AND plan_node_id IS NULL AND plan_attempt_id IS NULL
             AND plan_commitment_id IS NULL AND plan_usage_role IS NULL)
            OR
            (plan_id IS NOT NULL AND plan_node_id IS NOT NULL
             AND plan_attempt_id IS NOT NULL AND plan_commitment_id IS NOT NULL
             AND plan_usage_role IS NOT NULL)
        )
    );
CREATE TABLE context_manifests (
        id TEXT PRIMARY KEY,
        harness TEXT NOT NULL,
        selector TEXT,
        resolved_model TEXT,
        resolved_model_source TEXT,
        entries_json TEXT NOT NULL CHECK (json_valid(entries_json)),
        entry_count INTEGER NOT NULL,
        created_at TEXT NOT NULL
    );
CREATE TABLE guidance_loads (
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
CREATE TABLE limit_observations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id TEXT NOT NULL REFERENCES vendor_accounts(id),
        window_key TEXT NOT NULL,
        window_kind TEXT NOT NULL,
        used_percent REAL,
        resets_at TEXT,
        source TEXT NOT NULL,
        observed_at TEXT NOT NULL
    );
CREATE TABLE llm_usage_hourly (
        hour TEXT NOT NULL, thread_id TEXT, model TEXT, source TEXT,
        context_manifest_id TEXT, vendor_account_id TEXT,
        admission TEXT NOT NULL, input_tier TEXT NOT NULL, idle_hours INTEGER NOT NULL,
        records INTEGER NOT NULL, prompt_tokens INTEGER, completion_tokens INTEGER,
        cache_creation_tokens INTEGER, cache_read_tokens INTEGER, total_tokens INTEGER,
        fresh_tokens INTEGER, fresh_unknown_records INTEGER,
        cost_usd REAL, cost_records INTEGER NOT NULL, first_at TEXT NOT NULL
    );
CREATE TABLE llm_usage_hourly_dirty (
        hour TEXT PRIMARY KEY, seq INTEGER NOT NULL DEFAULT 1
    );
CREATE TABLE llm_usage_hourly_state (
        id INTEGER PRIMARY KEY CHECK (id = 1), definition TEXT NOT NULL, built_through TEXT NOT NULL
    );
CREATE TABLE users (
        id TEXT PRIMARY KEY,
        password_hash TEXT NOT NULL,
        created_at TEXT NOT NULL,
        password_changed_at TEXT NOT NULL
    );
CREATE TABLE auth_tokens (
        token_hash TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK (kind IN ('session', 'api', 'service')),
        label TEXT,
        created_at TEXT NOT NULL,
        expires_at TEXT
    );
CREATE TABLE key_store_entries (
        name TEXT PRIMARY KEY,
        label TEXT,
        description TEXT,
        added_by_thread_id TEXT,
        added_by_name TEXT,
        created_at TEXT NOT NULL,
        set_at TEXT,
        value_ref TEXT
    );
CREATE TABLE key_write_attempts (
        token_hash TEXT PRIMARY KEY
            REFERENCES auth_tokens(token_hash) ON DELETE CASCADE,
        failures INTEGER NOT NULL DEFAULT 0 CHECK (failures >= 0),
        updated_at TEXT NOT NULL
    );
CREATE TABLE connected_apps (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL CHECK(length(trim(name)) > 0),
        config_json TEXT NOT NULL CHECK(json_valid(config_json)),
        state TEXT NOT NULL DEFAULT 'disconnected' CHECK(state IN (
            'awaiting_approval', 'connecting', 'working', 'needs_token',
            'token_rejected', 'needs_sign_in', 'failed', 'disconnected'
        )),
        state_since TEXT NOT NULL,
        reach_mode TEXT NOT NULL CHECK(reach_mode IN ('all', 'selected')),
        outside_projects INTEGER NOT NULL DEFAULT 0
            CHECK(outside_projects IN (0, 1)),
        revision INTEGER NOT NULL DEFAULT 1
            CHECK(typeof(revision) = 'integer' AND revision > 0),
        created_by_thread_id TEXT,
        pending_config_json TEXT CHECK(
            pending_config_json IS NULL OR json_valid(pending_config_json)
        ),
        pending_previous_state TEXT,
        pending_actor_thread_id TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
CREATE TABLE connected_app_reach (
        app_id TEXT NOT NULL REFERENCES connected_apps(id) ON DELETE CASCADE,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        PRIMARY KEY(app_id, project_id)
    );
CREATE TABLE connected_app_audit (
        id INTEGER PRIMARY KEY,
        created_at TEXT NOT NULL,
        actor_kind TEXT NOT NULL CHECK(actor_kind IN ('person', 'agent', 'system')),
        actor_id TEXT NOT NULL,
        app_id TEXT NOT NULL,
        action TEXT NOT NULL,
        reach_from_json TEXT CHECK(reach_from_json IS NULL OR json_valid(reach_from_json)),
        reach_to_json TEXT CHECK(reach_to_json IS NULL OR json_valid(reach_to_json))
    );
CREATE TABLE connected_accounts (
        id TEXT PRIMARY KEY,
        provider TEXT NOT NULL,
        provider_subject TEXT,
        account_kind TEXT CHECK(account_kind IS NULL OR account_kind IN ('personal', 'work')),
        state_cause TEXT CHECK(state_cause IS NULL OR state_cause IN ('admin_approval_required', 'consent_cancelled', 'provider_unavailable', 'refresh_token_invalid', 'registration_misconfigured')),
        address TEXT NOT NULL,
        capabilities_json TEXT NOT NULL CHECK(json_valid(capabilities_json)),
        state TEXT NOT NULL CHECK(state IN ('connected', 'needs_sign_in', 'signed_out')),
        reach_mode TEXT NOT NULL CHECK(reach_mode IN ('all', 'selected', 'corsia')),
        outside_projects INTEGER NOT NULL DEFAULT 0
            CHECK(outside_projects IN (0, 1)),
        credential_key TEXT NOT NULL UNIQUE,
        cursor_json TEXT,
        created_by_kind TEXT NOT NULL CHECK(created_by_kind IN ('person', 'agent', 'system')),
        created_by_id TEXT NOT NULL,
        signed_in_by_kind TEXT CHECK(signed_in_by_kind IN ('person', 'agent', 'system')),
        signed_in_by_id TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        endpoints_json TEXT CHECK(endpoints_json IS NULL OR json_valid(endpoints_json)),
        CHECK((signed_in_by_kind IS NULL) = (signed_in_by_id IS NULL)),
        UNIQUE(provider, provider_subject)
    );
CREATE TABLE connected_account_reach (
        account_id TEXT NOT NULL REFERENCES connected_accounts(id) ON DELETE CASCADE,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        PRIMARY KEY(account_id, project_id)
    );
CREATE TABLE connected_account_audit (
        id INTEGER PRIMARY KEY,
        created_at TEXT NOT NULL,
        account_id TEXT NOT NULL,
        actor_kind TEXT NOT NULL CHECK(actor_kind IN ('person', 'agent', 'system')),
        actor_id TEXT NOT NULL,
        action TEXT NOT NULL CHECK(action IN ('connect', 'sign_in', 'sign_out', 'remove')),
        revocation_cause TEXT CHECK(revocation_cause IS NULL OR revocation_cause IN ('manual_only', 'not_signed_in', 'provider_rejected', 'provider_timeout', 'provider_unexpected', 'provider_unreachable', 'revoked'))
    );
CREATE TABLE fact_extraction_runs (
        run_date TEXT PRIMARY KEY,
        status TEXT NOT NULL DEFAULT 'ok',
        result_json TEXT,
        ran_at TEXT NOT NULL
    );
CREATE TABLE network_servers (
        id TEXT PRIMARY KEY,
        provider TEXT NOT NULL DEFAULT 'omlx',
        kind TEXT NOT NULL DEFAULT 'managed',
        dialect TEXT,
        instance_id TEXT NOT NULL,
        machine_id TEXT,
        instance_name TEXT NOT NULL,
        port INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'offline',
        source TEXT DEFAULT 'manual',
        latency_ms INTEGER,
        memory_total_mb INTEGER,
        memory_used_mb INTEGER,
        gpu_info TEXT,
        metadata_json TEXT,
        last_seen_at TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(provider, instance_id)
    );
CREATE TABLE network_server_endpoints (
        id TEXT PRIMARY KEY,
        server_id TEXT NOT NULL REFERENCES network_servers(id) ON DELETE CASCADE,
        host TEXT NOT NULL,
        kind TEXT NOT NULL,
        last_ok_at TEXT,
        last_latency_ms INTEGER,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(server_id, host)
    );
CREATE TABLE models (
        id TEXT PRIMARY KEY,
        harness TEXT NOT NULL DEFAULT 'native',
        provider TEXT NOT NULL,
        provider_model_id TEXT NOT NULL,
        litellm_model TEXT NOT NULL,
        display_name TEXT NOT NULL,
        alias TEXT,
        description TEXT,
        backend TEXT NOT NULL DEFAULT 'api',
        source TEXT NOT NULL DEFAULT 'seed',
        enabled INTEGER NOT NULL DEFAULT 1,
        available INTEGER NOT NULL DEFAULT 1,
        context_window INTEGER,
        supports_vision INTEGER DEFAULT 0,
        supports_tools INTEGER DEFAULT 1,
        supports_reasoning INTEGER DEFAULT 0,
        default_temperature REAL DEFAULT 0.3,
        default_max_tokens INTEGER DEFAULT 8192,
        metadata_json TEXT,
        last_used_at TEXT,
        runtime_state TEXT DEFAULT 'idle',
        last_error TEXT,
        load_started_at TEXT,
        load_completed_at TEXT,
        inference_overrides TEXT,
        load_overrides TEXT,
        estimated_memory_gb REAL,
        discovered_at TEXT,
        last_seen_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(provider, provider_model_id)
    );
CREATE TABLE webhook_deliveries (
        id TEXT PRIMARY KEY,
        event_type TEXT NOT NULL,
        action TEXT,
        delivery_id TEXT NOT NULL UNIQUE,
        repo TEXT,
        payload_hash TEXT NOT NULL,
        payload_json TEXT,
        status TEXT NOT NULL DEFAULT 'received',
        error TEXT,
        created_at TEXT NOT NULL,
        object_key TEXT,
        check_suite_id INTEGER
    );
CREATE TABLE dead_letter_events (
        id TEXT PRIMARY KEY,
        internal_event TEXT NOT NULL,
        external_id TEXT,
        reason TEXT NOT NULL,
        payload_json TEXT,
        status TEXT NOT NULL DEFAULT 'parked',
        created_at TEXT NOT NULL
    );
CREATE TABLE connections (
        id TEXT PRIMARY KEY,
        type TEXT NOT NULL,
        provider TEXT NOT NULL,
        config TEXT,
        status TEXT NOT NULL DEFAULT 'available',
        scope TEXT NOT NULL DEFAULT 'global',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(provider)
    );
CREATE TABLE connection_rules (
        id TEXT PRIMARY KEY,
        scope TEXT NOT NULL DEFAULT 'global',
        connector TEXT NOT NULL,
        fact TEXT NOT NULL,
        value TEXT NOT NULL,
        destination_thread_id TEXT NOT NULL,
        precedence INTEGER NOT NULL DEFAULT 100,
        enabled INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
CREATE TABLE event_intake_records (
        id INTEGER PRIMARY KEY,
        event_id TEXT NOT NULL,
        outcome TEXT NOT NULL CHECK(outcome IN ('accepted','refused')),
        rules_matched INTEGER NOT NULL,
        refusal_code TEXT,
        producer TEXT,
        origin TEXT,
        event_type TEXT,
        at TEXT NOT NULL
    );
CREATE TABLE vendor_accounts (
        id TEXT PRIMARY KEY,
        connection_id TEXT NOT NULL REFERENCES connections(id),
        name TEXT NOT NULL CHECK (length(trim(name)) > 0),
        source_home TEXT,
        runtime_home TEXT,
        is_default INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0,1)),
        state TEXT NOT NULL DEFAULT 'signed_out'
            CHECK (state IN ('legacy','signed_in','signed_out','removed')),
        revision INTEGER NOT NULL DEFAULT 0,
        identity_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(identity_json)),
        auth_cleanup_json TEXT CHECK (auth_cleanup_json IS NULL OR
            (json_valid(auth_cleanup_json) AND json_type(auth_cleanup_json)='object')),
        discovery_json TEXT CHECK (discovery_json IS NULL OR json_valid(discovery_json)),
        usage_json TEXT CHECK (usage_json IS NULL OR json_valid(usage_json)),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        removed_at TEXT,
        CHECK ((source_home IS NULL AND runtime_home IS NULL) OR
               (source_home IS NOT NULL AND runtime_home IS NOT NULL AND source_home != runtime_home))
    );
CREATE TABLE thread_vendor_accounts (
        thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
        provider TEXT NOT NULL CHECK (provider IN ('claude-code','codex')),
        account_id TEXT NOT NULL REFERENCES vendor_accounts(id),
        pending_account_id TEXT REFERENCES vendor_accounts(id),
        deferred_move TEXT CHECK (deferred_move IS NULL OR json_valid(deferred_move)),
        PRIMARY KEY(thread_id,provider)
    );
CREATE TABLE vendor_account_billing_revisions (
        account_id TEXT REFERENCES vendor_accounts(id) ON DELETE RESTRICT,
        network_server_id TEXT REFERENCES network_servers(id) ON DELETE RESTRICT,
        revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
        CHECK ((account_id IS NULL) != (network_server_id IS NULL))
    );
CREATE TABLE vendor_account_billing_facts (
        id TEXT PRIMARY KEY,
        account_id TEXT REFERENCES vendor_accounts(id) ON DELETE RESTRICT,
        network_server_id TEXT REFERENCES network_servers(id) ON DELETE RESTRICT,
        kind TEXT NOT NULL CHECK (kind IN ('subscription_rate','overage_paid','pay_per_use','price_cleared')),
        amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
        start_date TEXT NOT NULL,
        end_date TEXT NOT NULL,
        charge_day INTEGER CHECK (charge_day IS NULL OR charge_day BETWEEN 1 AND 31),
        provenance TEXT NOT NULL DEFAULT 'user_recorded' CHECK (provenance='user_recorded'),
        account_revision INTEGER CHECK (account_revision IS NULL OR account_revision >= 0),
        receipt_revision INTEGER,
        receipt_login_seq INTEGER,
        supersedes_id TEXT REFERENCES vendor_account_billing_facts(id),
        created_at TEXT NOT NULL,
        CHECK ((account_id IS NULL) != (network_server_id IS NULL)),
        CHECK ((kind = 'subscription_rate') = (charge_day IS NOT NULL)),
        CHECK (start_date < end_date),
        CHECK ((receipt_revision IS NULL AND receipt_login_seq IS NULL)
            OR (receipt_revision >= 0 AND receipt_login_seq >= 0))
    );
CREATE TABLE provider_policies (
    project_id TEXT REFERENCES projects(id) ON DELETE CASCADE,
    provider_key TEXT NOT NULL CHECK (length(trim(provider_key)) > 0),
    rollover INTEGER NOT NULL DEFAULT 0 CHECK (rollover IN (0,1)),
    order_json TEXT CHECK (order_json IS NULL OR (json_valid(order_json) AND json_type(order_json)='array')),
    disabled_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(disabled_json) AND json_type(disabled_json)='array'),
    revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE project_policy_overrides (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE thread_vendor_account_holds (
    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    provider TEXT NOT NULL CHECK (provider IN ('claude-code','codex')),
    account_id TEXT REFERENCES vendor_accounts(id),
    reason TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(thread_id,provider)
);
CREATE TABLE expected_event_watches (
        id TEXT PRIMARY KEY,
        artifact_integration TEXT,
        artifact_type TEXT,
        artifact_external_id TEXT,
        owner_thread_id TEXT,
        plan_id TEXT REFERENCES plans(id),
        plan_node_id TEXT REFERENCES plan_nodes(id),
        armed_by_actor_id TEXT,
        expected_event TEXT,
        condition_type TEXT NOT NULL,
        condition_value TEXT,
        status TEXT NOT NULL DEFAULT 'armed',
        armed_at TEXT NOT NULL,
        resolved_at TEXT,
        expired_at TEXT,
        routed_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
CREATE TABLE event_rules (
        id TEXT PRIMARY KEY NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
        -- route: act on events. observe: register what a tool result names to its caller.
        kind TEXT NOT NULL DEFAULT 'route' CHECK (kind IN ('route', 'observe')),
        -- Only a shipped rule set's observe row applies to every project, as global.
        scope TEXT NOT NULL CHECK (scope LIKE 'project:_%'
                                   OR (scope = 'global' AND kind = 'observe' AND origin LIKE 'rule_set:_%')),
        connector TEXT NOT NULL,
        event_type TEXT,
        "match" TEXT NOT NULL DEFAULT '[]'
            CHECK (json_valid("match") AND json_type("match") = 'array'
                   AND json_array_length("match") <= 4)
            CHECK ((json_array_length("match") <= 0 OR COALESCE((json_type("match", '$[0]') = 'object' AND json_type("match", '$[0].field') = 'text' AND length(json_extract("match", '$[0].field')) > 0 AND json_extract("match", '$[0].op') IN ('eq','not_eq','in','prefix','present') AND (json_extract("match", '$[0].op') != 'in' OR json_type("match", '$[0].value') = 'array') AND (json_extract("match", '$[0].op') != 'prefix' OR json_type("match", '$[0].value') = 'text') AND (json_extract("match", '$[0].op') = 'present' OR json_type("match", '$[0].value') IS NOT NULL)), 0)) AND (json_array_length("match") <= 1 OR COALESCE((json_type("match", '$[1]') = 'object' AND json_type("match", '$[1].field') = 'text' AND length(json_extract("match", '$[1].field')) > 0 AND json_extract("match", '$[1].op') IN ('eq','not_eq','in','prefix','present') AND (json_extract("match", '$[1].op') != 'in' OR json_type("match", '$[1].value') = 'array') AND (json_extract("match", '$[1].op') != 'prefix' OR json_type("match", '$[1].value') = 'text') AND (json_extract("match", '$[1].op') = 'present' OR json_type("match", '$[1].value') IS NOT NULL)), 0)) AND (json_array_length("match") <= 2 OR COALESCE((json_type("match", '$[2]') = 'object' AND json_type("match", '$[2].field') = 'text' AND length(json_extract("match", '$[2].field')) > 0 AND json_extract("match", '$[2].op') IN ('eq','not_eq','in','prefix','present') AND (json_extract("match", '$[2].op') != 'in' OR json_type("match", '$[2].value') = 'array') AND (json_extract("match", '$[2].op') != 'prefix' OR json_type("match", '$[2].value') = 'text') AND (json_extract("match", '$[2].op') = 'present' OR json_type("match", '$[2].value') IS NOT NULL)), 0)) AND (json_array_length("match") <= 3 OR COALESCE((json_type("match", '$[3]') = 'object' AND json_type("match", '$[3].field') = 'text' AND length(json_extract("match", '$[3].field')) > 0 AND json_extract("match", '$[3].op') IN ('eq','not_eq','in','prefix','present') AND (json_extract("match", '$[3].op') != 'in' OR json_type("match", '$[3].value') = 'array') AND (json_extract("match", '$[3].op') != 'prefix' OR json_type("match", '$[3].value') = 'text') AND (json_extract("match", '$[3].op') = 'present' OR json_type("match", '$[3].value') IS NOT NULL)), 0))),
        action TEXT CHECK (action IN ('deliver', 'drop', 'run_script', 'start_worker')),
        "to" TEXT CHECK ("to" = 'registered_owner' OR "to" LIKE 'thread:_%'),
        mode TEXT CHECK (COALESCE((action = 'deliver' AND mode IN ('wake', 'digest'))
                                  OR (action != 'deliver' AND mode IS NULL)
                                  OR (kind = 'observe' AND mode IS NULL), 0)),
        note TEXT CHECK (note IS NULL OR (action = 'deliver' AND length(note) <= 500)),
        origin TEXT NOT NULL,
        created_by TEXT NOT NULL,
        authority_ref TEXT NOT NULL,
        -- run_script: the writer's own script schedule, which it runs with the event's facts.
        script_id TEXT CHECK (COALESCE(action = 'run_script', 0) = (script_id IS NOT NULL)),
        -- start_worker: the workflow its worker runs, and the event fact naming one request.
        workflow_id TEXT CHECK (COALESCE(action = 'start_worker', 0) = (workflow_id IS NOT NULL)),
        request_identity_fact TEXT
            CHECK (COALESCE(action = 'start_worker', 0) = (request_identity_fact IS NOT NULL)),
        -- observe: the tool, shell command's leading arguments, and artifact type.
        tool TEXT,
        argv_prefix TEXT CHECK (argv_prefix IS NULL OR (json_valid(argv_prefix)
                                AND json_type(argv_prefix) = 'array'
                                AND json_array_length(argv_prefix) > 0)),
        item_type TEXT,
        -- A route rule names its event type, action and recipient and an observe rule names its tool
        -- and artifact type, never both. (No semicolon in these comments: migration 139 runs this
        -- text statement by statement.)
        CHECK ((kind = 'route' AND event_type IS NOT NULL AND action IS NOT NULL AND "to" IS NOT NULL
                AND tool IS NULL AND argv_prefix IS NULL AND item_type IS NULL)
            OR (kind = 'observe' AND tool IS NOT NULL AND item_type IS NOT NULL
                AND ((tool = 'bash' AND argv_prefix IS NOT NULL) OR (tool != 'bash' AND argv_prefix IS NULL))
                AND event_type IS NULL AND action IS NULL AND "to" IS NULL AND mode IS NULL
                AND note IS NULL AND script_id IS NULL AND workflow_id IS NULL
                AND request_identity_fact IS NULL AND "match" = '[]')),
        -- A drop removes only its writer's own deliveries, and a script run or worker is the writer's own.
        CHECK (kind = 'observe' OR action = 'deliver' OR "to" = 'thread:' || created_by)
    );
CREATE TABLE self_caused_events (
        connector TEXT NOT NULL,
        event_key TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        at TEXT NOT NULL,
        PRIMARY KEY (connector, event_key, thread_id)
    );
CREATE TABLE event_route_decisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        event_id TEXT NOT NULL,
        connector TEXT NOT NULL,
        event_type TEXT NOT NULL,
        watch_event TEXT NOT NULL,
        artifact_integration TEXT,
        artifact_type TEXT,
        artifact_external_id TEXT,
        rule_id TEXT NOT NULL,
        thread_id TEXT,
        outcome TEXT NOT NULL CHECK (outcome IN (
            'woke', 'digested', 'dropped', 'held', 'dead_lettered', 'ended', 'duplicate',
            'queued', 'running', 'ran', 'failed', 'skipped',
            'started', 'returned', 'invalid', 'no_result', 'refused',
            'registered', 'not_registered')),
        -- 'routed': the rule rode a delivery today's routing already made.
        via TEXT NOT NULL CHECK (via IN ('rule', 'routed')),
        reason TEXT,
        -- A queued run's input (the event and its rule chain), cleared when it is claimed. A
        -- start's input stays until its worker is made, then holds the worker's result check
        -- until the start settles.
        run_input TEXT CHECK (run_input IS NULL OR (outcome IN ('queued', 'started')
                                                    AND json_valid(run_input))),
        -- A worker start's request identity (R24) and, once started, its worker thread.
        request_identity TEXT,
        worker_thread_id TEXT
    );
CREATE TABLE restart_wake_registrations (
        id TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL,
        reason TEXT,
        status TEXT NOT NULL DEFAULT 'pending',
        registered_at TEXT NOT NULL,
        drained_at TEXT,
        operation_id TEXT,
        turn_id TEXT
    );
CREATE TABLE self_restart_requests (
        id TEXT PRIMARY KEY,
        requester_thread_id TEXT,
        requester_user TEXT,
        from_sha TEXT,
        deployed_sha TEXT,
        branch TEXT,
        reason TEXT,
        status TEXT NOT NULL DEFAULT 'in_flight',
        requested_at TEXT NOT NULL,
        settled_at TEXT,
        phase TEXT,
        cutoff_at TEXT,
        updated_at TEXT,
        error TEXT,
        kind TEXT, trigger TEXT, target_version TEXT, drain_total INTEGER,
        changes TEXT, outcome_seen_at TEXT, failure_code TEXT, failure_detail TEXT,
        conductor_told_at TEXT
    );
CREATE TABLE plan_liveness_wakes (
        id TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL UNIQUE,
        status TEXT NOT NULL DEFAULT 'armed',
        deadline TEXT NOT NULL,
        provider_reset_at TEXT,
        provider_reset_turn_id TEXT,
        cycle INTEGER NOT NULL DEFAULT 0,
        last_open_count INTEGER NOT NULL DEFAULT 0,
        last_signal_hash TEXT NOT NULL DEFAULT '',
        last_settled_events INTEGER NOT NULL DEFAULT 0,
        wakes_in_window INTEGER NOT NULL DEFAULT 0,
        window_started_at TEXT,
        armed_at TEXT NOT NULL,
        fired_at TEXT,
        updated_at TEXT NOT NULL
    );
CREATE TABLE artifact_identities (
        id TEXT PRIMARY KEY,
        integration TEXT NOT NULL,
        type TEXT NOT NULL,
        external_id TEXT NOT NULL,
        title TEXT,
        description TEXT,
        path TEXT,
        state TEXT NOT NULL DEFAULT 'active',
        retention TEXT NOT NULL DEFAULT 'durable'
            CHECK (retention IN ('ephemeral', 'durable')),
        metadata TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(integration, type, external_id)
    );
CREATE TABLE artifact_registrations (
        id TEXT PRIMARY KEY,
        artifact_id TEXT NOT NULL REFERENCES artifact_identities(id),
        parent_thread_id TEXT NOT NULL,
        relationship_state TEXT NOT NULL DEFAULT 'owner-active',
        tmp INTEGER NOT NULL DEFAULT 0,
        surfacing TEXT NOT NULL DEFAULT 'visible' CHECK (surfacing IN ('visible', 'quiet', 'settled')),
        origin_plan_node_id TEXT, retired_at TEXT,
        metadata TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(artifact_id, parent_thread_id)
    );
CREATE TABLE durable_write_intents (
        id TEXT PRIMARY KEY,
        operation TEXT NOT NULL CHECK (operation IN ('write', 'promote')),
        phase TEXT NOT NULL CHECK (phase IN ('staged', 'file_applied')),
        actor_thread_id TEXT NOT NULL,
        artifact_type TEXT NOT NULL,
        external_id TEXT NOT NULL,
        target_path TEXT NOT NULL UNIQUE,
        stage_path TEXT NOT NULL,
        backup_path TEXT,
        source_path TEXT,
        description TEXT,
        content_sha256 TEXT NOT NULL,
        created_parent INTEGER NOT NULL DEFAULT 0 CHECK (created_parent IN (0,1)),
        -- 0=normal, 1=undo pending/applying, 2=undo applied/cleanup pending.
        undoing INTEGER NOT NULL DEFAULT 0 CHECK (undoing IN (0,1,2)),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
CREATE TABLE context_change_journal (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        object_kind TEXT NOT NULL,
        object_id TEXT NOT NULL,
        change_kind TEXT NOT NULL,
        summary TEXT NOT NULL,
        details_json TEXT,
        actor_thread_id TEXT,
        created_at TEXT NOT NULL
    );
CREATE TABLE artifact_registration_events (
        id TEXT PRIMARY KEY,
        artifact_id TEXT NOT NULL REFERENCES artifact_identities(id),
        event_type TEXT NOT NULL,
        actor_thread_id TEXT,
        authority TEXT,
        reason TEXT,
        source_path TEXT,
        causal_event_id TEXT,
        affected_thread_id TEXT,
        old_owner_thread_id TEXT,
        new_owner_thread_id TEXT,
        old_relationship_state TEXT,
        new_relationship_state TEXT,
        metadata TEXT,
        created_at TEXT NOT NULL
    );
CREATE TABLE artifact_reconcile_receipts (
        id TEXT PRIMARY KEY,
        artifact_id TEXT NOT NULL REFERENCES artifact_identities(id),
        identity_version TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        action TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('applied', 'skipped', 'failed')),
        reason TEXT,
        created_at TEXT NOT NULL,
        UNIQUE(artifact_id, identity_version, thread_id)
    );
CREATE TABLE artifact_relocation_intents (
        id TEXT PRIMARY KEY,
        artifact_id TEXT NOT NULL REFERENCES artifact_identities(id),
        actor_thread_id TEXT NOT NULL,
        source_path TEXT NOT NULL,
        target_path TEXT NOT NULL,
        source_external_id TEXT NOT NULL,
        target_external_id TEXT NOT NULL,
        target_type TEXT,
        target_title TEXT,
        phase TEXT NOT NULL CHECK (phase IN ('recorded', 'file_moved', 'identity_updated')),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
CREATE TABLE reviewer_gate_state (
        pr_key       TEXT PRIMARY KEY,
        reviewed_sha TEXT NOT NULL
    );
CREATE TABLE reviewer_gate_approval (
        pr_key       TEXT PRIMARY KEY,
        approved_sha TEXT NOT NULL
    );
CREATE TABLE doc_comments (
        id TEXT PRIMARY KEY,
        artifact_id TEXT NOT NULL,
        parent_id TEXT REFERENCES doc_comments(id),
        author TEXT NOT NULL,
        author_kind TEXT NOT NULL DEFAULT 'user',
        author_thread_id TEXT,
        body TEXT NOT NULL,
        anchor_text TEXT,
        from_off INTEGER,
        to_off INTEGER,
        anchor_prefix TEXT,
        anchor_suffix TEXT,
        review INTEGER NOT NULL DEFAULT 0,
        resolved INTEGER NOT NULL DEFAULT 0,
        acked INTEGER NOT NULL DEFAULT 0,
        replacement TEXT,
        decision TEXT,
        decided_by TEXT,
        decided_by_thread_id TEXT,
        decided_at TEXT,
        decision_event_id TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        -- An image region in fractions of the image (w = h = 0 is a point), numbered
        -- per image; image_src names the image inside a document, NULL when the
        -- artifact is the image. image_rev is the image's sha256 when placed.
        region_x REAL,
        region_y REAL,
        region_w REAL,
        region_h REAL,
        region_number INTEGER,
        image_rev TEXT,
        image_src TEXT,
        -- When the suggestion's author was told its text was changed; NULL while it can be applied.
        stranded_notified_at TEXT,
        -- 1 when the decision settled several suggestions at once, 0 for a single decision; NULL until decided.
        decided_in_bulk INTEGER,
        insert_after INTEGER NOT NULL DEFAULT 0
    );
CREATE TABLE doc_feedback_batches (
        id TEXT PRIMARY KEY,
        artifact_id TEXT NOT NULL REFERENCES artifact_identities(id),
        author_kind TEXT NOT NULL CHECK (author_kind IN ('agent','user')),
        author_id TEXT NOT NULL,
        recipient_id TEXT NOT NULL,
        delivery_policy TEXT NOT NULL DEFAULT 'immediate'
            CHECK (delivery_policy IN ('immediate','document-held','image-held')),
        state TEXT NOT NULL DEFAULT 'open'
            CHECK (state IN ('open','delivered','undelivered')),
        opened_at TEXT NOT NULL,
        last_item_at TEXT NOT NULL,
        closes_at TEXT NOT NULL,
        closed_reason TEXT CHECK (
            closed_reason IS NULL OR closed_reason IN (
                'submit','quiet','turn_end','send','leave','idle'
            )
        ),
        item_count INTEGER NOT NULL DEFAULT 0 CHECK (item_count >= 0),
        delivered_node_id TEXT REFERENCES plan_nodes(id),
        delivery_outcome TEXT CHECK (
            delivery_outcome IS NULL OR delivery_outcome IN ('node','ui','empty')
        ),
        undelivered_reason TEXT,
        attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        author_result_notified_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
CREATE TABLE doc_feedback_batch_items (
        batch_id TEXT NOT NULL REFERENCES doc_feedback_batches(id) ON DELETE CASCADE,
        comment_id TEXT NOT NULL REFERENCES doc_comments(id) ON DELETE CASCADE,
        event TEXT CHECK (event IS NULL OR event='reopened'),
        event_at TEXT,
        event_by TEXT,
        PRIMARY KEY (batch_id, comment_id)
    );
CREATE TABLE doc_feedback_edit_items (
        batch_id TEXT PRIMARY KEY
            REFERENCES doc_feedback_batches(id) ON DELETE CASCADE,
        actor_display TEXT NOT NULL,
        prior_segments_diff TEXT NOT NULL DEFAULT '',
        baseline_sha256 TEXT NOT NULL,
        baseline_text TEXT NOT NULL,
        latest_sha256 TEXT NOT NULL,
        latest_text TEXT NOT NULL,
        save_count INTEGER NOT NULL CHECK (save_count >= 1),
        first_at TEXT NOT NULL,
        last_at TEXT NOT NULL
    );
CREATE TABLE doc_comment_thread_views (
        user_id TEXT NOT NULL,
        root_id TEXT NOT NULL REFERENCES doc_comments(id),
        seen_at TEXT NOT NULL,
        seen_reply_id TEXT NOT NULL,
        PRIMARY KEY (user_id, root_id)
    );
CREATE TABLE doc_review_requests (
        id TEXT PRIMARY KEY,
        artifact_id TEXT NOT NULL REFERENCES artifact_identities(id),
        requester_kind TEXT NOT NULL CHECK (requester_kind IN ('user','agent')),
        requester_id TEXT NOT NULL,
        reviewer_thread_id TEXT NOT NULL REFERENCES threads(id),
        note TEXT CHECK (note IS NULL OR length(note)<=500),
        client_ids TEXT NOT NULL CHECK (json_valid(client_ids) AND json_type(client_ids)='array'),
        fork_id TEXT,
        state TEXT NOT NULL DEFAULT 'handed_back'
            CHECK (state IN ('forked','submitted','withdrawn','handed_back','failed')),
        state_changed_at TEXT,
        reason TEXT,
        node_id TEXT REFERENCES plan_nodes(id),
        requesting_node_id TEXT REFERENCES plan_nodes(id),
        created_at TEXT NOT NULL
    );
CREATE TABLE measure_breaks (
    period TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('start','world','source')),
    metric_group TEXT,
    reason TEXT NOT NULL,
    PRIMARY KEY(period, kind, metric_group)
);
CREATE VIRTUAL TABLE messages_fts USING fts5(
            content, role, content=messages, content_rowid=rowid
        );
CREATE VIRTUAL TABLE checkpoints_fts USING fts5(
            raw_result,
            content=checkpoints, content_rowid=generation_order
        );
CREATE VIRTUAL TABLE checkpoint_entry_search_fts USING fts5(
            search_text,
            content=checkpoint_entry_search,
            content_rowid=rowid
        );
INSERT INTO "settings" ("key","value","updated_at") VALUES ('tools','{"web": {"search": {"count": 3}}}','2026-01-02T00:00:00+00:00');
INSERT INTO "settings" ("key","value","updated_at") VALUES ('corsia_agent_thread_id','{"session_id": "thread-1"}','2026-01-02T00:00:00+00:00');
INSERT INTO "settings" ("key","value","updated_at") VALUES ('timezone','"America/Denver"','2026-01-02T00:00:00+00:00');
INSERT INTO "threads" ("id","user_id","profile","title","model","reasoning_effort","created_at","updated_at","last_auto_retry_at","project_id","lifecycle_state","dormant_at","archived_at","archived_reason","purged_at","pinned","parent_thread_id","spawned_by","local_only","confinement","confined_read_dirs","bootloader_files","pending_compaction_trigger","pending_compaction_detail","agent_enabled","agent_responsibility","agent_paths","agent_domains","agent_status","agent_notes","agent_roster_updated_at","history_epoch","runtime_context_epoch","last_context_change_seq","execution_epoch","pending_model","pending_execution_epoch","switch_after_input_order","switch_operation_id","switch_status","switch_error","switch_requested_at","switch_actor_kind","switch_actor_id","switch_reason","switch_checkpoint_choice","next_input_order","next_message_seq") VALUES ('thread-1','person','personal','Conversation 1','codex/default',NULL,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00',NULL,'project-1','active',NULL,NULL,NULL,NULL,0,NULL,NULL,0,NULL,NULL,NULL,NULL,NULL,0,NULL,NULL,NULL,'active',NULL,'1970-01-01T00:00:00+00:00',0,0,0,0,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,1,9);
INSERT INTO "threads" ("id","user_id","profile","title","model","reasoning_effort","created_at","updated_at","last_auto_retry_at","project_id","lifecycle_state","dormant_at","archived_at","archived_reason","purged_at","pinned","parent_thread_id","spawned_by","local_only","confinement","confined_read_dirs","bootloader_files","pending_compaction_trigger","pending_compaction_detail","agent_enabled","agent_responsibility","agent_paths","agent_domains","agent_status","agent_notes","agent_roster_updated_at","history_epoch","runtime_context_epoch","last_context_change_seq","execution_epoch","pending_model","pending_execution_epoch","switch_after_input_order","switch_operation_id","switch_status","switch_error","switch_requested_at","switch_actor_kind","switch_actor_id","switch_reason","switch_checkpoint_choice","next_input_order","next_message_seq") VALUES ('thread-2','person','personal','Conversation 2','codex/default',NULL,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00',NULL,'project-1','active',NULL,NULL,NULL,NULL,0,'thread-1',NULL,1,NULL,NULL,NULL,NULL,NULL,0,NULL,NULL,NULL,'active',NULL,'1970-01-01T00:00:00+00:00',0,0,0,0,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,1,9);
INSERT INTO "plans" ("id","owner_kind","owner_id","parent_plan_id","state","revision","created_at","updated_at","archived_at","top_open","top_done","top_failed","top_closed","top_in_work","top_roots","top_folded_done","top_folded_failed","top_folded_closed","settled_events") VALUES ('plan-1','thread','thread-1',NULL,'active',3,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00',NULL,0,0,0,0,0,0,0,0,0,0);
INSERT INTO "plan_nodes" ("id","plan_id","parent_id","order_key","kind","title","description","intent","intent_node_id","workflow_ref","workflow_version","workflow_step","difficulty","size","acceptance_criteria","checkpoint_exception","state","assignee","spawn_kind","owner_thread_id","executor_thread_id","spawned_thread_id","follow_up_of","requirements_revision","commitment_id","watchdog_budget_seconds","revision","created_at","updated_at","archived_at","sent_back","own_last_changed","listed","child_in_work","own_in_work","sub_open","sub_done","sub_failed","sub_closed","sub_in_work","prop_open","prop_done","prop_failed","prop_closed","prop_in_work","folded","folded_at","fold_bucket","child_folded_done","child_folded_failed","child_folded_closed") VALUES ('node-1','plan-1',NULL,0,'task','Task 1',NULL,NULL,NULL,'general-work',NULL,NULL,NULL,NULL,'Shown',0,'active',NULL,NULL,NULL,NULL,NULL,NULL,1,'node-1',NULL,1,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00',NULL,0,NULL,0,0,0,0,0,0,0,0,0,0,0,0,0,0,NULL,NULL,0,0,0);
INSERT INTO "plan_nodes" ("id","plan_id","parent_id","order_key","kind","title","description","intent","intent_node_id","workflow_ref","workflow_version","workflow_step","difficulty","size","acceptance_criteria","checkpoint_exception","state","assignee","spawn_kind","owner_thread_id","executor_thread_id","spawned_thread_id","follow_up_of","requirements_revision","commitment_id","watchdog_budget_seconds","revision","created_at","updated_at","archived_at","sent_back","own_last_changed","listed","child_in_work","own_in_work","sub_open","sub_done","sub_failed","sub_closed","sub_in_work","prop_open","prop_done","prop_failed","prop_closed","prop_in_work","folded","folded_at","fold_bucket","child_folded_done","child_folded_failed","child_folded_closed") VALUES ('node-2','plan-1',NULL,1,'task','Task 2',NULL,NULL,NULL,'general-work',NULL,NULL,NULL,NULL,'Shown',0,'pending',NULL,NULL,NULL,NULL,NULL,NULL,1,'node-2',NULL,1,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00',NULL,0,NULL,0,0,0,0,0,0,0,0,0,0,0,0,0,0,NULL,NULL,0,0,0);
INSERT INTO "plan_node_intent_words" ("node_id","author","source_kind","source_id","quote","role","requirements_revision","added_at") VALUES ('node-1','person','message','message-1','made-up-quote','origin',1,'2026-01-02T00:00:00+00:00');
INSERT INTO "plan_node_holds" ("id","node_id","kind","reason_key","reason","owner_kind","owner_id","created_by_actor_id","provenance","created_at","cleared_by_actor_id","cleared_at","clearance_event_id") VALUES ('hold-1','node-2','blocked','made-up-reason-key','made-up-reason','external',NULL,NULL,'made-up-provenance','2026-01-02T00:00:00+00:00',NULL,NULL,NULL);
INSERT INTO "automation_schedules" ("id","thread_id","scope_id","kind","spec","next_run_at","last_run_at","runs","max_runs","state","payload_json","created_by_actor","created_at","updated_at","script_path","script_sha256","timeout_seconds","running_since","last_status","last_error","noted_at","last_measures") VALUES ('schedule-1','thread-1','project-1','clock','{"at": "2026-01-02T00:00:00+00:00"}','2026-01-02T00:00:00+00:00',NULL,0,1,'active',NULL,'made-up-created-by-actor','2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00',NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL);
INSERT INTO "messages" ("id","thread_id","role","content","metadata","created_at","delivery_state","delivery_error","delivery_revision","input_order","delivery_intent","target_execution_epoch","target_model","continuation_condition","delivery_options","delivery_attempt_id","write_started_at","write_outcome","active_turn_id","next_attempt_at","seq") VALUES ('message-1','thread-1','user','Plan the garden.','{}','2026-01-02T00:00:00+00:00','delivered',NULL,1,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,1);
INSERT INTO "messages" ("id","thread_id","role","content","metadata","created_at","delivery_state","delivery_error","delivery_revision","input_order","delivery_intent","target_execution_epoch","target_model","continuation_condition","delivery_options","delivery_attempt_id","write_started_at","write_outcome","active_turn_id","next_attempt_at","seq") VALUES ('message-2','thread-1','assistant','Here is a plan.','{}','2026-01-02T00:00:00+00:00','delivered',NULL,1,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,2);
INSERT INTO "messages" ("id","thread_id","role","content","metadata","created_at","delivery_state","delivery_error","delivery_revision","input_order","delivery_intent","target_execution_epoch","target_model","continuation_condition","delivery_options","delivery_attempt_id","write_started_at","write_outcome","active_turn_id","next_attempt_at","seq") VALUES ('message-3','thread-1','tool','found','{"tool_name": "read_file", "tool_result_byte_count": 5}','2026-01-02T00:00:00+00:00','delivered',NULL,1,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,3);
INSERT INTO "messages" ("id","thread_id","role","content","metadata","created_at","delivery_state","delivery_error","delivery_revision","input_order","delivery_intent","target_execution_epoch","target_model","continuation_condition","delivery_options","delivery_attempt_id","write_started_at","write_outcome","active_turn_id","next_attempt_at","seq") VALUES ('message-4','thread-1','user','Two comments','{"chat_comments": [{"cid": "c1.1", "text": "Why?"}]}','2026-01-02T00:00:00+00:00','delivered',NULL,1,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,4);
INSERT INTO "messages" ("id","thread_id","role","content","metadata","created_at","delivery_state","delivery_error","delivery_revision","input_order","delivery_intent","target_execution_epoch","target_model","continuation_condition","delivery_options","delivery_attempt_id","write_started_at","write_outcome","active_turn_id","next_attempt_at","seq") VALUES ('message-5','thread-1','assistant','Because of the shade.','{}','2026-01-02T00:00:00+00:00','delivered',NULL,1,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,5);
INSERT INTO "chat_comments" ("thread_id","target_message_id","user_message_id","cid","created_at","root_user_message_id","root_cid") VALUES ('thread-1','message-2','message-4','c1.1','2026-01-02T00:00:00+00:00',NULL,NULL);
INSERT INTO "chat_comment_answers" ("thread_id","user_message_id","cid","assistant_message_id","answered_at") VALUES ('thread-1','message-4','c1.1','message-5','2026-01-02T00:00:00+00:00');
INSERT INTO "checkpoints" ("generation_order","id","thread_id","history_epoch","previous_generation_id","through_seq","through_message_id","trigger","mode","status","source_harness","source_model","writer_harness","writer_model","originating_turn_id","first_included_seq","continuity_base_revision","continuity_base_snapshot_json","raw_result","continuity_snapshot_json","usage_json","error","started_at","captured_at","installed_at","ended_at","artifact_snapshot_json","plan_status_snapshot_json","through_at") VALUES (1,'checkpoint-1','thread-1',0,NULL,2,'message-2','idle','cold','installed','made-up-source-harness','made-up-source-model','made-up-writer-harness','made-up-writer-model',NULL,NULL,0,'[]',NULL,NULL,NULL,NULL,'2026-01-02T00:00:00+00:00',NULL,NULL,NULL,NULL,NULL,NULL);
INSERT INTO "thread_updates" ("id","thread_id","kind","source_kind","source_id","node_id","title","after_seq","created_at") VALUES (1,'thread-1','marked','message','message-2',NULL,NULL,2,'2026-01-02T00:00:00+00:00');
INSERT INTO "action_drafts" ("id","thread_id","kind","path","target_json","state","recorded_revision","recorded_at","created_at","sent_at","external_id") VALUES ('draft-1','thread-1','email','made-up-path','{}','discarded','made-up-recorded-revision','2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00',NULL,NULL);
INSERT INTO "outcome_event_counters" ("counter","event_name","agent_thread_id","day","n") VALUES ('duplicate_ignored','example.done','thread-1','2026-01-02',2);
INSERT INTO "active_turns" ("turn_order","id","thread_id","execution_epoch","model","status","started_at","ended_at","error","boot_epoch","retry_at","idle_checkpoint_pending","usage_receipts_json","plan_id","plan_node_id","plan_attempt_id","plan_commitment_id","plan_usage_role","vendor_account_id","context_manifest_id","guidance_load_status","context_manifest_status") VALUES (1,'turn-1','thread-1',0,'codex/default','completed','2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00',NULL,'boot-1',NULL,0,'{}',NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,'unbound');
INSERT INTO "projects" ("id","name","path","description","status","accent_color","doc_roots","bootloader_files","conductor_thread_id","created_at","updated_at") VALUES ('project-1','Garden',NULL,NULL,'active',NULL,NULL,NULL,'thread-1','2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00');
INSERT INTO "host_access_leases" ("id","root_thread_id","user_id","state","purpose","plan","requested_duration_seconds","expected_resources","persistent_effects","rollback_plan","forbidden_effects","requesting_project_id","repo_policy_snapshot","repo_policy_hash","requested_policy_exceptions","application_hash","revision","reviewer_model","application_review_result","application_reviewed_at","user_decision","user_decided_at","activated_at","activation_wake_delivered_at","expires_at","terminal_reason","created_at","updated_at") VALUES ('lease-1','thread-1','person','expired','made-up-purpose','made-up-plan',60,NULL,NULL,NULL,NULL,NULL,'[]','ae3e2aca0c674a9150813698f7e5f14cd135a0dcd9324ead8044b85cd95ec70e','[]','made-up-application-hash',1,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00');
INSERT INTO "llm_usage" ("id","thread_id","turn_id","vendor_account_id","model","prompt_tokens","completion_tokens","cache_creation_tokens","cache_read_tokens","total_tokens","cost_usd","ttft_ms","plan_id","plan_node_id","plan_attempt_id","plan_commitment_id","plan_usage_role","source","created_at","context_manifest_id","reasoning_effort") VALUES ('usage-1','thread-1','turn-1',NULL,'codex/default',0,0,0,0,10,0.0,NULL,NULL,NULL,NULL,NULL,NULL,'turn','2026-01-02T00:00:00+00:00',NULL,NULL);
INSERT INTO "guidance_loads" ("id","thread_id","turn_id","path","raw_sha256","git_blob_oid","delivered_sha256","byte_count","partial","created_at","node_id","variant","checkpoint_generation_id","lesson_id","lesson_behavioral_sha256","omission_reason") VALUES ('made-up-id','thread-1',NULL,'made-up-path','made-up-raw-sha256','made-up-git-blob-oid','made-up-delivered-sha256',1,0,'2026-01-02T00:00:00+00:00',NULL,'with',NULL,NULL,NULL,NULL);
INSERT INTO "users" ("id","password_hash","created_at","password_changed_at") VALUES ('person','made-up-password-hash','2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00');
INSERT INTO "models" ("id","harness","provider","provider_model_id","litellm_model","display_name","alias","description","backend","source","enabled","available","context_window","supports_vision","supports_tools","supports_reasoning","default_temperature","default_max_tokens","metadata_json","last_used_at","runtime_state","last_error","load_started_at","load_completed_at","inference_overrides","load_overrides","estimated_memory_gb","discovered_at","last_seen_at","created_at","updated_at") VALUES ('codex/default','codex','codex','default','codex/default','Default',NULL,NULL,'api','seed',1,1,NULL,0,1,0,0.3,8192,NULL,NULL,'idle',NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00');
INSERT INTO "models" ("id","harness","provider","provider_model_id","litellm_model","display_name","alias","description","backend","source","enabled","available","context_window","supports_vision","supports_tools","supports_reasoning","default_temperature","default_max_tokens","metadata_json","last_used_at","runtime_state","last_error","load_started_at","load_completed_at","inference_overrides","load_overrides","estimated_memory_gb","discovered_at","last_seen_at","created_at","updated_at") VALUES ('claude-code/default','claude-code','claude-code','default','claude-code/default','Default',NULL,NULL,'api','seed',1,1,NULL,0,1,0,0.3,8192,NULL,NULL,'idle',NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00');
INSERT INTO "dead_letter_events" ("id","internal_event","external_id","reason","payload_json","status","created_at") VALUES ('dead-1','made-up-internal-event',NULL,'made-up-reason',NULL,'parked','2026-01-02T00:00:00+00:00');
INSERT INTO "connections" ("id","type","provider","config","status","scope","created_at","updated_at") VALUES ('c-codex','harness','codex',NULL,'available','global','2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00');
INSERT INTO "connections" ("id","type","provider","config","status","scope","created_at","updated_at") VALUES ('c-claude-code','harness','claude-code',NULL,'available','global','2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00');
INSERT INTO "vendor_accounts" ("id","connection_id","name","source_home","runtime_home","is_default","state","revision","identity_json","auth_cleanup_json","discovery_json","usage_json","created_at","updated_at","removed_at") VALUES ('account-codex','c-codex','Default',NULL,NULL,1,'signed_in',0,'{}',NULL,NULL,NULL,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00',NULL);
INSERT INTO "vendor_accounts" ("id","connection_id","name","source_home","runtime_home","is_default","state","revision","identity_json","auth_cleanup_json","discovery_json","usage_json","created_at","updated_at","removed_at") VALUES ('account-claude-code','c-claude-code','Default',NULL,NULL,1,'signed_in',0,'{}',NULL,NULL,NULL,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00',NULL);
INSERT INTO "thread_vendor_accounts" ("thread_id","provider","account_id","pending_account_id","deferred_move") VALUES ('thread-1','codex','account-codex',NULL,NULL);
INSERT INTO "provider_policies" ("project_id","provider_key","rollover","order_json","disabled_json","revision") VALUES (NULL,'codex',0,NULL,'[]',0);
INSERT INTO "provider_policies" ("project_id","provider_key","rollover","order_json","disabled_json","revision") VALUES (NULL,'claude-code',0,NULL,'[]',0);
INSERT INTO "event_rules" ("id","created_at","updated_at","enabled","kind","scope","connector","event_type","match","action","to","mode","note","origin","created_by","authority_ref","script_id","workflow_id","request_identity_fact","tool","argv_prefix","item_type") VALUES ('rule-1','2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00',1,'route','project:project-1','github','push','[]','deliver','thread:thread-1','wake',NULL,'agent','thread-1','made-up-authority-ref',NULL,NULL,NULL,NULL,NULL,NULL);
INSERT INTO "artifact_identities" ("id","integration","type","external_id","title","description","path","state","retention","metadata","created_at","updated_at") VALUES ('document-1','workspace','document','shared/plan.md',NULL,NULL,NULL,'active','durable',NULL,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00');
INSERT INTO "artifact_registrations" ("id","artifact_id","parent_thread_id","relationship_state","tmp","surfacing","origin_plan_node_id","retired_at","metadata","created_at","updated_at") VALUES ('registration-1','document-1','thread-1','owner-active',0,'visible',NULL,NULL,NULL,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00');
INSERT INTO "artifact_reconcile_receipts" ("id","artifact_id","identity_version","thread_id","action","status","reason","created_at") VALUES ('receipt-1','document-1','made-up-identity-version','thread-1','made-up-action','applied',NULL,'2026-01-02T00:00:00+00:00');
INSERT INTO "reviewer_gate_state" ("pr_key","reviewed_sha") VALUES ('example/garden#1','made-up-reviewed-sha');
INSERT INTO "reviewer_gate_approval" ("pr_key","approved_sha") VALUES ('example/garden#1','made-up-approved-sha');
INSERT INTO "doc_comments" ("id","artifact_id","parent_id","author","author_kind","author_thread_id","body","anchor_text","from_off","to_off","anchor_prefix","anchor_suffix","review","resolved","acked","replacement","decision","decided_by","decided_by_thread_id","decided_at","decision_event_id","created_at","updated_at","region_x","region_y","region_w","region_h","region_number","image_rev","image_src","stranded_notified_at","decided_in_bulk","insert_after") VALUES ('comment-1','document-1',NULL,'person','user',NULL,'Why here?',NULL,NULL,NULL,NULL,NULL,0,0,0,NULL,NULL,NULL,NULL,NULL,NULL,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00',NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,0);
INSERT INTO "doc_comments" ("id","artifact_id","parent_id","author","author_kind","author_thread_id","body","anchor_text","from_off","to_off","anchor_prefix","anchor_suffix","review","resolved","acked","replacement","decision","decided_by","decided_by_thread_id","decided_at","decision_event_id","created_at","updated_at","region_x","region_y","region_w","region_h","region_number","image_rev","image_src","stranded_notified_at","decided_in_bulk","insert_after") VALUES ('comment-2','document-1','comment-1','agent','agent','thread-1','More sun.',NULL,NULL,NULL,NULL,NULL,0,0,0,NULL,NULL,NULL,NULL,NULL,NULL,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00',NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,0);
INSERT INTO "doc_feedback_batches" ("id","artifact_id","author_kind","author_id","recipient_id","delivery_policy","state","opened_at","last_item_at","closes_at","closed_reason","item_count","delivered_node_id","delivery_outcome","undelivered_reason","attempts","author_result_notified_at","created_at","updated_at") VALUES ('batch-1','document-1','user','person','thread-1','immediate','delivered','2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00',NULL,1,NULL,'ui',NULL,0,NULL,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00');
INSERT INTO "doc_feedback_batch_items" ("batch_id","comment_id","event","event_at","event_by") VALUES ('batch-1','comment-1',NULL,NULL,NULL);
INSERT INTO "doc_comment_thread_views" ("user_id","root_id","seen_at","seen_reply_id") VALUES ('person','comment-1','2026-01-02T00:00:00+00:00','comment-1');
INSERT INTO "doc_review_requests" ("id","artifact_id","requester_kind","requester_id","reviewer_thread_id","note","client_ids","fork_id","state","state_changed_at","reason","node_id","requesting_node_id","created_at") VALUES ('review-1','document-1','user','person','thread-2',NULL,'[]',NULL,'handed_back',NULL,NULL,NULL,NULL,'2026-01-02T00:00:00+00:00');
INSERT INTO "messages_fts"("messages_fts") VALUES('rebuild');
INSERT INTO "checkpoints_fts"("checkpoints_fts") VALUES('rebuild');
INSERT INTO "checkpoint_entry_search_fts"("checkpoint_entry_search_fts") VALUES('rebuild');
CREATE INDEX idx_plans_parent ON plans(parent_plan_id);
CREATE INDEX idx_plan_nodes_tree
        ON plan_nodes(plan_id, parent_id, order_key);
CREATE INDEX idx_plan_nodes_follow_up
        ON plan_nodes(follow_up_of);
CREATE INDEX idx_plan_nodes_commitment
        ON plan_nodes(commitment_id, created_at);
CREATE INDEX idx_plan_nodes_intent_node ON plan_nodes(intent_node_id);
CREATE INDEX idx_plan_nodes_spawned_thread ON plan_nodes(spawned_thread_id);
CREATE INDEX idx_plan_nodes_executor_thread ON plan_nodes(executor_thread_id);
CREATE INDEX idx_plan_nodes_open ON plan_nodes(plan_id, parent_id, order_key) WHERE archived_at IS NULL AND folded = 0;
CREATE INDEX idx_plan_nodes_folded ON plan_nodes(plan_id, parent_id, folded_at DESC, id) WHERE archived_at IS NULL AND folded = 1;
CREATE INDEX idx_plan_nodes_last_changed ON plan_nodes(parent_id, own_last_changed) WHERE archived_at IS NULL;
CREATE INDEX idx_plan_nodes_recent ON plan_nodes(plan_id, own_last_changed) WHERE archived_at IS NULL AND folded = 1;
CREATE INDEX idx_plan_nodes_stale ON plan_nodes(plan_id) WHERE archived_at IS NULL AND folded = 1 AND state = 'pending';
CREATE INDEX idx_plan_nodes_user_failed ON plan_nodes(plan_id, own_last_changed) WHERE archived_at IS NULL AND state = 'failed' AND assignee = 'user';
CREATE INDEX idx_plan_node_intent_words_node
        ON plan_node_intent_words(node_id);
CREATE INDEX idx_plan_node_dependencies_target
        ON plan_node_dependencies(depends_on_node_id);
CREATE UNIQUE INDEX idx_plan_attempt_open_node
        ON plan_node_attempts(node_id) WHERE released_at IS NULL;
CREATE UNIQUE INDEX idx_plan_attempt_open_executor
        ON plan_node_attempts(plan_id, executor_thread_id)
        WHERE released_at IS NULL;
CREATE INDEX idx_plan_attempt_commitment
        ON plan_node_attempts(node_id, selected_at);
CREATE INDEX idx_plan_tool_dispatch_open_attempt
        ON plan_tool_dispatches(attempt_id) WHERE settled_at IS NULL;
CREATE INDEX idx_plan_tool_dispatch_turn
        ON plan_tool_dispatches(turn_id, started_at);
CREATE INDEX idx_plan_node_events_node
        ON plan_node_events(node_id, created_at);
CREATE INDEX idx_plan_holds_active_node
        ON plan_node_holds(node_id, kind) WHERE cleared_at IS NULL;
CREATE UNIQUE INDEX idx_plan_holds_one_pause
        ON plan_node_holds(node_id) WHERE kind='paused' AND cleared_at IS NULL;
CREATE INDEX idx_plan_node_artifact_links_artifact
        ON plan_node_artifact_links(artifact_id, node_id);
CREATE UNIQUE INDEX idx_plan_markdown_imports_owner
        ON plan_markdown_imports(owner_thread_id)
        WHERE owner_thread_id IS NOT NULL;
CREATE INDEX idx_plan_markdown_imports_status
        ON plan_markdown_imports(status);
CREATE INDEX idx_plan_markdown_import_issues_import
        ON plan_markdown_import_issues(import_id, issue_order);
CREATE INDEX idx_plan_events_plan
        ON plan_events(plan_id, created_at);
CREATE INDEX idx_plan_unattributed_dispatches_thread
        ON plan_unattributed_dispatches(thread_id, created_at);
CREATE INDEX idx_plan_nodes_updated ON plan_nodes(updated_at);
CREATE INDEX idx_plan_node_events_created ON plan_node_events(created_at);
CREATE INDEX idx_plan_node_attempts_selected ON plan_node_attempts(selected_at);
CREATE INDEX idx_plan_node_attempts_released ON plan_node_attempts(released_at) WHERE released_at IS NOT NULL;
CREATE UNIQUE INDEX idx_continuation_triggers_live
        ON continuation_triggers(dedupe_key)
        WHERE state IN ('pending', 'dispatched', 'deferred');
CREATE INDEX idx_continuation_triggers_state
        ON continuation_triggers(state, next_attempt_at);
CREATE INDEX idx_continuation_triggers_scope
        ON continuation_triggers(scope_id, created_at);
CREATE INDEX idx_automation_schedules_due
        ON automation_schedules(state, next_run_at);
CREATE INDEX idx_automation_schedules_scope
        ON automation_schedules(scope_id, next_run_at);
CREATE INDEX idx_chat_comments_target
    ON chat_comments(thread_id, target_message_id);
CREATE INDEX idx_chat_comment_answers_thread_time
    ON chat_comment_answers(thread_id, answered_at);
CREATE INDEX idx_chat_comment_answers_comment
    ON chat_comment_answers(thread_id, user_message_id, cid);
CREATE UNIQUE INDEX idx_messages_id_session
        ON messages(id, thread_id)
    ;
CREATE INDEX idx_messages_delivery_attempt
        ON messages(delivery_attempt_id, input_order)
        WHERE delivery_attempt_id IS NOT NULL
    ;
CREATE INDEX idx_messages_active_turn
        ON messages(active_turn_id, input_order)
        WHERE active_turn_id IS NOT NULL
    ;
CREATE INDEX idx_messages_checkpoint_hold
        ON messages(thread_id, target_model, target_execution_epoch)
        WHERE delivery_state='queued'
          AND write_outcome='proved_no_write'
          AND active_turn_id IS NULL
          AND write_started_at IS NULL
;
CREATE UNIQUE INDEX checkpoints_one_live
    ON checkpoints(thread_id) WHERE status IN ('running','captured');
CREATE INDEX checkpoints_current
    ON checkpoints(thread_id,history_epoch,status,generation_order DESC);
CREATE INDEX checkpoints_listing
    ON checkpoints(thread_id,generation_order DESC);
CREATE INDEX checkpoints_idle_boundary
    ON checkpoints(thread_id,history_epoch,through_message_id) WHERE trigger='idle';
CREATE INDEX checkpoint_entry_search_identity
    ON checkpoint_entry_search(thread_id, history_epoch, entry_id);
CREATE INDEX checkpoint_staged_edits_target
    ON checkpoint_staged_edits(checkpoint_id,entry_id,edit_order);
CREATE INDEX idx_continuity_entries_active
        ON continuity_entries(thread_id, history_epoch, field, state)
    ;
CREATE INDEX idx_thread_presence_thread
        ON thread_presence(thread_id);
CREATE INDEX idx_presence_visits_user_time
        ON presence_visits(user_id, entered_at);
CREATE INDEX idx_presence_visits_thread
        ON presence_visits(thread_id, entered_at);
CREATE INDEX idx_presence_focus_set_members_set ON presence_focus_set_members(set_id);
CREATE INDEX idx_thread_updates_thread_time
        ON thread_updates(thread_id, created_at);
CREATE INDEX idx_thread_updates_thread_seq
        ON thread_updates(thread_id, after_seq);
CREATE INDEX idx_thread_updates_node
        ON thread_updates(node_id, id) WHERE node_id IS NOT NULL;
CREATE INDEX idx_outcome_events_name_ts
        ON outcome_events(event_name, ts);
CREATE INDEX idx_outcome_events_agent_ts
        ON outcome_events(agent_thread_id, ts);
CREATE INDEX idx_outcome_events_project_ts
        ON outcome_events(project_id, ts);
CREATE INDEX idx_outcome_events_subject
        ON outcome_events(subject_key);
CREATE INDEX idx_outcome_events_agent_observed
        ON outcome_events(agent_thread_id, observed_ts, event_name)
        WHERE agent_thread_id IS NOT NULL;
CREATE UNIQUE INDEX idx_learning_loop_triage_subject
        ON outcome_events(subject_key)
        WHERE event_name='learning_loop.correction_triage';
CREATE UNIQUE INDEX idx_learning_loop_outcome_subject
        ON outcome_events(subject_key)
        WHERE event_name='learning_loop.correction_outcome';
CREATE INDEX idx_measure_definitions_kind_name
        ON measure_definitions(kind, name);
CREATE INDEX idx_lesson_placement_checks_thread
        ON lesson_placement_checks(thread_id, check_name);
CREATE INDEX idx_messages_session ON messages(thread_id, created_at);
CREATE UNIQUE INDEX idx_messages_session_seq
        ON messages(thread_id, seq);
CREATE UNIQUE INDEX idx_messages_input_order
        ON messages(thread_id, input_order) WHERE input_order IS NOT NULL;
CREATE INDEX idx_messages_tool_lineage
        ON messages(
            thread_id,
            role,
            json_extract(metadata, '$.assistant_step_id'),
            json_extract(metadata, '$.tool_call_id')
        ) WHERE role='tool' AND json_valid(metadata);
CREATE INDEX idx_messages_turn_calls
        ON messages(
            thread_id,
            role,
            json_extract(metadata, '$.turn_id')
        ) WHERE role='assistant' AND json_valid(metadata);
CREATE INDEX idx_threads_user ON threads(user_id, updated_at DESC);
CREATE INDEX idx_active_turns_status ON active_turns(status);
CREATE INDEX idx_active_turns_session ON active_turns(thread_id);
CREATE UNIQUE INDEX idx_active_turns_one_active
        ON active_turns(thread_id)
        WHERE status IN ('running','waiting_retry');
CREATE INDEX idx_active_turns_idle_checkpoint_due
        ON active_turns(ended_at,turn_order) WHERE idle_checkpoint_pending=1;
CREATE INDEX idx_active_turns_pending_usage
        ON active_turns(turn_order) WHERE usage_receipts_json <> '{}';
CREATE INDEX idx_context_bootloader_events_target
        ON context_bootloader_events(scope, target_id, created_at DESC);
CREATE INDEX idx_projects_status ON projects(status);
CREATE INDEX idx_host_access_leases_root_state
        ON host_access_leases(root_thread_id, state)
    ;
CREATE INDEX idx_host_access_leases_state_expiry
        ON host_access_leases(state, expires_at)
    ;
CREATE UNIQUE INDEX idx_host_access_leases_one_nonterminal
        ON host_access_leases(root_thread_id)
        WHERE state IN ('reviewing', 'awaiting_user', 'activating', 'active')
    ;
CREATE INDEX idx_host_access_action_reviews_lease
        ON host_access_action_reviews(lease_id, created_at)
    ;
CREATE INDEX idx_host_access_action_reviews_action
        ON host_access_action_reviews(lease_id, action_hash, created_at)
    ;
CREATE UNIQUE INDEX idx_host_access_action_reviews_permit
        ON host_access_action_reviews(permit_id)
        WHERE permit_id IS NOT NULL
    ;
CREATE INDEX idx_managed_process_handles_thread
        ON managed_process_handles(thread_id, started_at)
    ;
CREATE INDEX idx_managed_process_handles_state
        ON managed_process_handles(state)
    ;
CREATE INDEX idx_model_pricing_lookup
        ON model_pricing(model, effective_date DESC);
CREATE INDEX idx_llm_usage_session
        ON llm_usage(thread_id, created_at);
CREATE INDEX idx_llm_usage_commitment
        ON llm_usage(plan_commitment_id, created_at);
CREATE INDEX idx_llm_usage_model
        ON llm_usage(model, created_at);
CREATE INDEX idx_llm_usage_source
        ON llm_usage(source, created_at);
CREATE INDEX idx_llm_usage_plan_node
        ON llm_usage(plan_node_id) WHERE plan_node_id IS NOT NULL;
CREATE INDEX idx_active_turns_plan_node
        ON active_turns(plan_node_id) WHERE plan_node_id IS NOT NULL;
CREATE INDEX idx_llm_usage_context_manifest
        ON llm_usage(context_manifest_id) WHERE context_manifest_id IS NOT NULL;
CREATE INDEX idx_guidance_loads_turn
        ON guidance_loads(turn_id) WHERE turn_id IS NOT NULL;
CREATE INDEX idx_guidance_loads_lesson_node
        ON guidance_loads(lesson_id, lesson_behavioral_sha256, node_id) WHERE lesson_id IS NOT NULL;
CREATE INDEX idx_guidance_loads_trial_thread_time
        ON guidance_loads(thread_id, created_at, lesson_id, lesson_behavioral_sha256, id)
        WHERE variant='with' AND lesson_id IS NOT NULL AND lesson_behavioral_sha256 IS NOT NULL;
CREATE INDEX idx_limit_observations_window
        ON limit_observations(account_id, window_key, observed_at);
CREATE INDEX idx_llm_usage_hourly_hour ON llm_usage_hourly(hour, thread_id);
CREATE INDEX idx_llm_usage_created_at ON llm_usage(created_at);
CREATE INDEX idx_auth_tokens_user
        ON auth_tokens(user_id, created_at DESC);
CREATE INDEX idx_auth_tokens_expiry
        ON auth_tokens(expires_at) WHERE expires_at IS NOT NULL;
CREATE INDEX idx_connected_apps_name ON connected_apps(name);
CREATE INDEX idx_connected_app_reach_project
        ON connected_app_reach(project_id, app_id);
CREATE INDEX idx_connected_app_audit_app
        ON connected_app_audit(app_id, id);
CREATE INDEX idx_connected_accounts_provider
        ON connected_accounts(provider, state);
CREATE INDEX idx_connected_account_reach_project
        ON connected_account_reach(project_id, account_id);
CREATE INDEX idx_connected_account_audit_account
        ON connected_account_audit(account_id, id);
CREATE INDEX idx_network_servers_provider ON network_servers(provider, status);
CREATE INDEX idx_network_endpoints_server ON network_server_endpoints(server_id);
CREATE INDEX idx_webhook_deliveries_status
        ON webhook_deliveries(status, created_at);
CREATE INDEX idx_webhook_deliveries_event
        ON webhook_deliveries(event_type, created_at);
CREATE UNIQUE INDEX idx_webhook_deliveries_object_key ON webhook_deliveries(object_key) WHERE object_key IS NOT NULL;
CREATE INDEX idx_webhook_deliveries_check_suite ON webhook_deliveries(check_suite_id, created_at) WHERE check_suite_id IS NOT NULL;
CREATE INDEX idx_dead_letter_status
        ON dead_letter_events(status, created_at);
CREATE INDEX idx_connections_status ON connections(type, status);
CREATE INDEX idx_connection_rules_match
        ON connection_rules(connector, enabled, precedence, created_at);
CREATE UNIQUE INDEX idx_event_intake_accepted
        ON event_intake_records(event_id) WHERE outcome='accepted';
CREATE INDEX idx_event_intake_type
        ON event_intake_records(outcome, event_type, at);
CREATE UNIQUE INDEX idx_vendor_accounts_default
        ON vendor_accounts(connection_id) WHERE is_default=1;
CREATE INDEX idx_vendor_accounts_connection
        ON vendor_accounts(connection_id,created_at);
CREATE UNIQUE INDEX idx_vendor_account_billing_revisions_account
        ON vendor_account_billing_revisions(account_id) WHERE account_id IS NOT NULL;
CREATE UNIQUE INDEX idx_vendor_account_billing_revisions_server
        ON vendor_account_billing_revisions(network_server_id) WHERE network_server_id IS NOT NULL;
CREATE INDEX idx_vendor_account_billing_facts_account
        ON vendor_account_billing_facts(account_id,kind,start_date,end_date,created_at) WHERE account_id IS NOT NULL;
CREATE INDEX idx_vendor_account_billing_facts_server
        ON vendor_account_billing_facts(network_server_id,kind,start_date,end_date,created_at)
        WHERE network_server_id IS NOT NULL;
CREATE UNIQUE INDEX idx_vendor_account_billing_facts_supersedes
        ON vendor_account_billing_facts(supersedes_id) WHERE supersedes_id IS NOT NULL;
CREATE UNIQUE INDEX idx_provider_policies_scope
    ON provider_policies(ifnull(project_id,''), provider_key);
CREATE INDEX idx_watches_status
        ON expected_event_watches(status, condition_type);
CREATE UNIQUE INDEX idx_watches_dedupe ON expected_event_watches
        (artifact_integration, artifact_type, artifact_external_id, owner_thread_id,
         condition_type, condition_value, expected_event) WHERE status='armed';
CREATE INDEX idx_event_rules_type
        ON event_rules(connector, event_type, enabled, scope, created_at);
CREATE INDEX idx_event_rules_scope
        ON event_rules(scope, created_at);
CREATE INDEX idx_event_rules_observe
        ON event_rules(tool, enabled, scope) WHERE kind = 'observe';
CREATE INDEX idx_self_caused_events_at ON self_caused_events(at);
CREATE INDEX idx_event_route_decisions_rule
        ON event_route_decisions(rule_id, thread_id, outcome, at);
CREATE INDEX idx_event_route_decisions_event
        ON event_route_decisions(event_id);
CREATE INDEX idx_event_route_decisions_artifact
        ON event_route_decisions(artifact_external_id, at);
CREATE INDEX idx_event_route_decisions_at
        ON event_route_decisions(at);
CREATE INDEX idx_event_route_decisions_runs
        ON event_route_decisions(outcome, id);
CREATE INDEX idx_event_route_decisions_request
        ON event_route_decisions(rule_id, request_identity);
CREATE INDEX idx_event_route_decisions_worker
        ON event_route_decisions(worker_thread_id);
CREATE INDEX idx_restart_registrations_status
        ON restart_wake_registrations(status);
CREATE INDEX idx_restart_registrations_turn
        ON restart_wake_registrations(operation_id, turn_id, status);
CREATE INDEX idx_self_restart_requests_status ON self_restart_requests(status);
CREATE INDEX idx_self_restart_requests_update_attempts ON self_restart_requests(kind, requested_at);
CREATE INDEX idx_plan_liveness_thread_status
        ON plan_liveness_wakes(thread_id, status);
CREATE INDEX idx_artifact_identities_upload_path
    ON artifact_identities(path) WHERE integration='upload';
CREATE INDEX idx_artifact_identities_decision_source
    ON artifact_identities(json_extract(metadata, '$.plan_decision.source_node_id'))
    WHERE integration='local' AND type='plan-decision' AND json_valid(metadata);
CREATE INDEX idx_artifact_registrations_thread
        ON artifact_registrations(parent_thread_id, updated_at DESC);
CREATE INDEX idx_artifact_registrations_artifact
        ON artifact_registrations(artifact_id, relationship_state);
CREATE INDEX idx_context_changes_object
        ON context_change_journal(object_kind, object_id, seq);
CREATE INDEX idx_artifact_registration_events_artifact
        ON artifact_registration_events(artifact_id, created_at DESC);
CREATE INDEX idx_artifact_registration_events_thread
        ON artifact_registration_events(affected_thread_id, created_at DESC);
CREATE INDEX idx_artifact_reconcile_receipts_session
        ON artifact_reconcile_receipts(thread_id, created_at DESC);
CREATE INDEX idx_doc_comments_artifact
        ON doc_comments(artifact_id, created_at);
CREATE INDEX idx_doc_comments_decision_event
        ON doc_comments(decision_event_id)
        WHERE decision_event_id IS NOT NULL;
CREATE UNIQUE INDEX idx_doc_comments_region_number ON doc_comments(artifact_id, COALESCE(image_src, ''), region_number) WHERE region_number IS NOT NULL;
CREATE INDEX idx_doc_comments_user_created
        ON doc_comments(created_at, id) WHERE author_kind='user';
CREATE UNIQUE INDEX idx_doc_feedback_batches_open
        ON doc_feedback_batches(author_kind, author_id, artifact_id, recipient_id, delivery_policy)
        WHERE state='open';
CREATE INDEX idx_doc_feedback_batches_due
        ON doc_feedback_batches(state, closes_at);
CREATE INDEX idx_doc_feedback_batches_author
        ON doc_feedback_batches(author_kind, author_id, state, updated_at);
CREATE INDEX idx_doc_feedback_batches_recipient_open
        ON doc_feedback_batches(recipient_id, author_kind, author_id, delivery_policy, state);
CREATE INDEX idx_doc_feedback_batch_items_comment
        ON doc_feedback_batch_items(comment_id);
CREATE INDEX idx_doc_review_reviewer
        ON doc_review_requests(artifact_id,reviewer_thread_id,created_at);
CREATE INDEX idx_doc_review_requests_reviewer ON doc_review_requests(reviewer_thread_id,created_at);
CREATE UNIQUE INDEX idx_measure_breaks_identity
    ON measure_breaks(period, kind, COALESCE(metric_group, ''));
CREATE UNIQUE INDEX idx_measure_break_starts_group
    ON measure_breaks(metric_group) WHERE kind='start';
CREATE INDEX idx_measurement_thread_children
        ON threads(parent_thread_id, user_id) WHERE parent_thread_id IS NOT NULL;
CREATE INDEX idx_measurement_human_messages_time
        ON messages(thread_id, created_at, id) WHERE role='user';
CREATE INDEX idx_measurement_rejections_time
        ON plan_node_events(created_at, node_id) WHERE event='review_rejected';
CREATE INDEX idx_llm_usage_priceable_measurement_start ON llm_usage(created_at)
    WHERE typeof(prompt_tokens)='integer' AND prompt_tokens>=0 AND typeof(completion_tokens)='integer' AND completion_tokens>=0 AND typeof(cache_creation_tokens)='integer' AND cache_creation_tokens>=0 AND typeof(cache_read_tokens)='integer' AND cache_read_tokens>=0 AND (total_tokens IS NULL OR total_tokens=prompt_tokens+completion_tokens+cache_creation_tokens+cache_read_tokens) AND (CASE WHEN COALESCE(source,'') IN ('external_harness:claude-code','checkpoint','host_access_action_review','host_access_application_review') AND COALESCE(model,'') LIKE 'claude-code/%' THEN 1 WHEN COALESCE(source,'') IN ('external_harness:codex','checkpoint') AND COALESCE(model,'') LIKE 'codex/%' AND length(id)=24 AND id NOT GLOB '*[^0-9a-f]*' THEN 1 WHEN COALESCE(source,'') IN ('host_access_action_review','host_access_application_review') AND COALESCE(model,'') LIKE 'codex/%' THEN 1 WHEN COALESCE(source,'')='conversation' AND COALESCE(model,'') LIKE 'external@%' AND created_at>='2026-09-17' THEN 1 WHEN cache_creation_tokens=0 AND cache_read_tokens=0 AND COALESCE(source,'')<>'external_harness:codex' AND COALESCE(model,'') NOT LIKE 'codex/%' THEN 1 ELSE 0 END)=1;
CREATE INDEX idx_measurement_decisions_thread
        ON artifact_identities(json_extract(metadata, '$.plan_decision.thread_id'))
        WHERE integration='local' AND type='plan-decision' AND json_valid(metadata);
CREATE INDEX idx_measurement_decisions_raised
        ON artifact_identities(json_extract(metadata, '$.plan_decision.raised_at'))
        WHERE integration='local' AND type='plan-decision' AND json_valid(metadata);
CREATE INDEX idx_measurement_decisions_answered
        ON artifact_identities(json_extract(metadata, '$.plan_decision.answered_at'))
        WHERE integration='local' AND type='plan-decision' AND json_valid(metadata);
CREATE INDEX idx_measurement_size_rater
        ON outcome_events(json_extract(attributes, '$.rater'), subject_key)
        WHERE event_name='measurement.size_rating' AND retracted_at IS NULL
          AND json_extract(attributes, '$.rater') > '';
CREATE INDEX idx_messages_queued_inputs
        ON messages(thread_id, delivery_state, input_order)
        WHERE input_order IS NOT NULL AND delivery_state='queued';
CREATE INDEX idx_active_turns_thread_status
        ON active_turns(thread_id, status);
CREATE INDEX idx_messages_installed_boundaries
        ON messages(thread_id, seq, id)
        WHERE instr(metadata,'_corsia_installed_context_sources')>0;
CREATE TRIGGER prevent_plan_attempt_delete
    BEFORE DELETE ON plan_node_attempts
    BEGIN
        SELECT RAISE(ABORT, 'plan attempts cannot be deleted');
    END;
CREATE TRIGGER restrict_plan_attempt_update
    BEFORE UPDATE ON plan_node_attempts
    WHEN OLD.released_at IS NOT NULL
      OR NEW.id IS NOT OLD.id
      OR NEW.plan_id IS NOT OLD.plan_id
      OR NEW.node_id IS NOT OLD.node_id
      OR NEW.executor_thread_id IS NOT OLD.executor_thread_id
      OR NEW.requirements_revision IS NOT OLD.requirements_revision
      OR NEW.attempt_ordinal IS NOT OLD.attempt_ordinal
      OR NEW.selected_by_actor_id IS NOT OLD.selected_by_actor_id
      OR NEW.provenance IS NOT OLD.provenance
      OR NEW.selected_at IS NOT OLD.selected_at
      OR NEW.released_at IS NULL
      OR NEW.release_reason IS NULL
    BEGIN
        SELECT RAISE(ABORT, 'plan attempt identity and release are immutable');
    END;
CREATE TRIGGER prevent_plan_tool_dispatch_delete
    BEFORE DELETE ON plan_tool_dispatches
    BEGIN
        SELECT RAISE(ABORT, 'plan tool dispatches cannot be deleted');
    END;
CREATE TRIGGER restrict_plan_tool_dispatch_update
    BEFORE UPDATE ON plan_tool_dispatches
    WHEN OLD.settled_at IS NOT NULL
      OR NEW.id IS NOT OLD.id
      OR NEW.attempt_id IS NOT OLD.attempt_id
      OR NEW.turn_id IS NOT OLD.turn_id
      OR NEW.tool_name IS NOT OLD.tool_name
      OR NEW.started_at IS NOT OLD.started_at
      OR NEW.settled_at IS NULL
      OR NEW.outcome IS NULL
    BEGIN
        SELECT RAISE(ABORT, 'plan tool dispatch identity and settlement are immutable');
    END;
CREATE TRIGGER prevent_plan_node_event_update
    BEFORE UPDATE ON plan_node_events
    BEGIN
        SELECT RAISE(ABORT, 'plan node events are append-only');
    END;
CREATE TRIGGER prevent_plan_node_event_delete
    BEFORE DELETE ON plan_node_events
    BEGIN
        SELECT RAISE(ABORT, 'plan node events are append-only');
    END;
CREATE TRIGGER prevent_plan_hold_delete
    BEFORE DELETE ON plan_node_holds
    BEGIN
        SELECT RAISE(ABORT, 'plan holds cannot be deleted');
    END;
CREATE TRIGGER restrict_plan_hold_update
    BEFORE UPDATE ON plan_node_holds
    WHEN OLD.cleared_at IS NOT NULL
      OR NEW.id IS NOT OLD.id
      OR NEW.node_id IS NOT OLD.node_id
      OR NEW.kind IS NOT OLD.kind
      OR NEW.reason_key IS NOT OLD.reason_key
      OR NEW.reason IS NOT OLD.reason
      OR NEW.owner_kind IS NOT OLD.owner_kind
      OR NEW.owner_id IS NOT OLD.owner_id
      OR NEW.created_by_actor_id IS NOT OLD.created_by_actor_id
      OR NEW.provenance IS NOT OLD.provenance
      OR NEW.created_at IS NOT OLD.created_at
      OR NEW.cleared_by_actor_id IS NULL
      OR NEW.cleared_at IS NULL
      OR NEW.clearance_event_id IS NULL
    BEGIN
        SELECT RAISE(ABORT, 'plan hold identity and clearance are immutable');
    END;
CREATE TRIGGER bump_plan_revision_node_insert
    AFTER INSERT ON plan_nodes
    BEGIN
        UPDATE plans SET revision=revision+1, updated_at=NEW.updated_at
        WHERE id=NEW.plan_id;
    END;
CREATE TRIGGER bump_plan_revision_node_update
    AFTER UPDATE OF id, plan_id, parent_id, order_key, kind, title, description, intent, intent_node_id, workflow_ref, workflow_version, workflow_step, difficulty, size, acceptance_criteria, checkpoint_exception, state, assignee, spawn_kind, owner_thread_id, executor_thread_id, spawned_thread_id, follow_up_of, requirements_revision, commitment_id, watchdog_budget_seconds, revision, created_at, updated_at, archived_at ON plan_nodes
    BEGIN
        UPDATE plans SET revision=revision+1, updated_at=NEW.updated_at
        WHERE id=NEW.plan_id;
    END;
CREATE TRIGGER bump_plan_revision_node_delete
    AFTER DELETE ON plan_nodes
    BEGIN
        UPDATE plans SET revision=revision+1,
            updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
        WHERE id=OLD.plan_id;
    END;
CREATE TRIGGER bump_plan_revision_dependency_insert
    AFTER INSERT ON plan_node_dependencies
    BEGIN
        UPDATE plans SET revision=revision+1,
            updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
        WHERE id=(SELECT plan_id FROM plan_nodes WHERE id=NEW.node_id);
    END;
CREATE TRIGGER bump_plan_revision_dependency_delete
    AFTER DELETE ON plan_node_dependencies
    BEGIN
        UPDATE plans SET revision=revision+1,
            updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
        WHERE id=(SELECT plan_id FROM plan_nodes WHERE id=OLD.node_id);
    END;
CREATE TRIGGER bump_plan_revision_link_insert
    AFTER INSERT ON plan_node_artifact_links
    BEGIN
        UPDATE plans SET revision=revision+1,
            updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
        WHERE id=(SELECT plan_id FROM plan_nodes WHERE id=NEW.node_id);
    END;
CREATE TRIGGER bump_plan_revision_link_delete
    AFTER DELETE ON plan_node_artifact_links
    BEGIN
        UPDATE plans SET revision=revision+1,
            updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
        WHERE id=(SELECT plan_id FROM plan_nodes WHERE id=OLD.node_id);
    END;
CREATE TRIGGER prevent_plan_mutation_receipt_update
    BEFORE UPDATE ON plan_mutation_receipts
    BEGIN
        SELECT RAISE(ABORT, 'plan mutation receipts are immutable and append-only');
    END;
CREATE TRIGGER prevent_plan_mutation_receipt_delete
    BEFORE DELETE ON plan_mutation_receipts
    BEGIN
        SELECT RAISE(ABORT, 'plan mutation receipts are immutable and append-only');
    END;
CREATE TRIGGER prevent_plan_event_update
    BEFORE UPDATE ON plan_events
    BEGIN
        SELECT RAISE(ABORT, 'plan events are append-only');
    END;
CREATE TRIGGER prevent_plan_event_delete
    BEFORE DELETE ON plan_events
    BEGIN
        SELECT RAISE(ABORT, 'plan events are append-only');
    END;
CREATE TRIGGER trg_presence_visits_rollup_insert AFTER INSERT ON presence_visits
    BEGIN UPDATE presence_focus_rollup_state SET built_through=MIN(built_through,strftime('%Y-%m-%d %H:',datetime(NEW.entered_at))||printf('%02d',CAST(strftime('%M',datetime(NEW.entered_at)) AS INTEGER)/15*15)||':00') WHERE id=1; END;
CREATE TRIGGER trg_presence_visits_rollup_update AFTER UPDATE ON presence_visits
    BEGIN UPDATE presence_focus_rollup_state SET built_through=MIN(built_through,strftime('%Y-%m-%d %H:',datetime(OLD.entered_at))||printf('%02d',CAST(strftime('%M',datetime(OLD.entered_at)) AS INTEGER)/15*15)||':00') WHERE id=1; UPDATE presence_focus_rollup_state SET built_through=MIN(built_through,strftime('%Y-%m-%d %H:',datetime(NEW.entered_at))||printf('%02d',CAST(strftime('%M',datetime(NEW.entered_at)) AS INTEGER)/15*15)||':00') WHERE id=1; END;
CREATE TRIGGER trg_presence_visits_rollup_delete AFTER DELETE ON presence_visits
    BEGIN UPDATE presence_focus_rollup_state SET built_through=MIN(built_through,strftime('%Y-%m-%d %H:',datetime(OLD.entered_at))||printf('%02d',CAST(strftime('%M',datetime(OLD.entered_at)) AS INTEGER)/15*15)||':00') WHERE id=1; END;
CREATE TRIGGER trg_host_access_lease_application_immutable
    BEFORE UPDATE ON host_access_leases
    WHEN
        NOT (NEW.root_thread_id IS OLD.root_thread_id)
        OR NOT (NEW.user_id IS OLD.user_id)
        OR NOT (NEW.purpose IS OLD.purpose)
        OR NOT (NEW.plan IS OLD.plan)
        OR NOT (
            NEW.requested_duration_seconds
            IS OLD.requested_duration_seconds
        )
        OR NOT (NEW.expected_resources IS OLD.expected_resources)
        OR NOT (NEW.persistent_effects IS OLD.persistent_effects)
        OR NOT (NEW.rollback_plan IS OLD.rollback_plan)
        OR NOT (NEW.forbidden_effects IS OLD.forbidden_effects)
        OR NOT (
            NEW.requesting_project_id IS OLD.requesting_project_id
        )
        OR NOT (NEW.repo_policy_snapshot IS OLD.repo_policy_snapshot)
        OR NOT (NEW.repo_policy_hash IS OLD.repo_policy_hash)
        OR NOT (
            NEW.requested_policy_exceptions IS OLD.requested_policy_exceptions
        )
        OR NOT (NEW.application_hash IS OLD.application_hash)
        OR NOT (NEW.created_at IS OLD.created_at)
    BEGIN
        SELECT RAISE(ABORT, 'host-access lease application is immutable');
    END;
CREATE TRIGGER messages_fts_insert AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts(rowid, content, role)
                VALUES (new.rowid, new.content, new.role);
        END;
CREATE TRIGGER messages_fts_delete AFTER DELETE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, content, role)
                VALUES ('delete', old.rowid, old.content, old.role);
        END;
CREATE TRIGGER messages_fts_update
        AFTER UPDATE OF content, role ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, content, role)
                VALUES ('delete', old.rowid, old.content, old.role);
            INSERT INTO messages_fts(rowid, content, role)
                VALUES (new.rowid, new.content, new.role);
        END;
CREATE TRIGGER checkpoints_fts_insert AFTER INSERT ON checkpoints BEGIN
            INSERT INTO checkpoints_fts(rowid, raw_result)
                VALUES (new.generation_order, new.raw_result);
        END;
CREATE TRIGGER checkpoints_fts_delete AFTER DELETE ON checkpoints BEGIN
            INSERT INTO checkpoints_fts(checkpoints_fts, rowid, raw_result)
                VALUES ('delete', old.generation_order, old.raw_result);
        END;
CREATE TRIGGER checkpoints_fts_update
        AFTER UPDATE OF raw_result ON checkpoints BEGIN
            INSERT INTO checkpoints_fts(checkpoints_fts, rowid, raw_result)
                VALUES ('delete', old.generation_order, old.raw_result);
            INSERT INTO checkpoints_fts(rowid, raw_result)
                VALUES (new.generation_order, new.raw_result);
        END;
CREATE TRIGGER checkpoint_entry_search_fts_insert
        AFTER INSERT ON checkpoint_entry_search BEGIN
            INSERT INTO checkpoint_entry_search_fts(rowid, search_text)
                VALUES (new.rowid, new.search_text);
        END;
CREATE TRIGGER checkpoint_entry_search_fts_delete
        AFTER DELETE ON checkpoint_entry_search BEGIN
            INSERT INTO checkpoint_entry_search_fts(
                checkpoint_entry_search_fts, rowid, search_text)
                VALUES ('delete', old.rowid, old.search_text);
        END;
CREATE TRIGGER checkpoint_entry_search_fts_update
        AFTER UPDATE OF search_text ON checkpoint_entry_search BEGIN
            INSERT INTO checkpoint_entry_search_fts(
                checkpoint_entry_search_fts, rowid, search_text)
                VALUES ('delete', old.rowid, old.search_text);
            INSERT INTO checkpoint_entry_search_fts(rowid, search_text)
                VALUES (new.rowid, new.search_text);
        END;
PRAGMA user_version=166;
COMMIT;
