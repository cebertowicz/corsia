# Configuration reference

This page lists CORSIA names found in code and other variables read by name. Defaults show literal fallbacks; a dash means any default is set in code in the listed files.

Generate it with `python scripts/docs/generate_config.py`; add `--check` to compare the page.

## CORSIA settings

| Variable | Default | What it does | Named in |
|---|---|---|---|
| `BACKEND_LOG` | — | Sets the backend log path in the launcher. | `scripts/corsia`, `scripts/corsia.d/app_mode.sh`, `scripts/corsia.d/runtime.sh` |
| `BACKEND_PORT` | — | Sets the backend port. | `backend/api/setup.py`, `backend/api/system_admin_helpers.py`, `backend/automation/update_schedule.py`, `backend/cli_sources.py`, `backend/connections/google/oauth.py`, `backend/host_access/browser_own_address.py`, `backend/infra/own_sites.py`, `backend/infra/service_log_rotation.py`, `backend/subagents/harness_tool_bridge.py`, `scripts/corsia`, `scripts/corsia.d/app_mode.sh` |
| `CORSIA_ANALYTICS_DISABLE` | `'0'` | Disables product analytics when set to 1. | `backend/infra/product_events.py` |
| `CORSIA_ANALYTICS_PROJECT` | — | Sets the project identifier for product events. | `backend/infra/product_events.py` |
| `CORSIA_API_BASE` | — | Sets the CORSIA API base URL for CLI clients. | `backend/cli_sources.py`, `backend/scripts/corsia_api.py` |
| `CORSIA_API_TOKEN` | — | Supplies an API token to CLI clients. | `backend/scripts/corsia_api.py`, `scripts/corsia.d/delegate.sh` |
| `CORSIA_API_TOKEN_FILE` | — | Selects the file containing the CLI API token. | `backend/scripts/corsia_api.py`, `scripts/corsia.d/delegate.sh` |
| `CORSIA_BACKUP_FREE_FLOOR_BYTES` | — | Sets the free-space floor for migration backups. | `backend/infra/database_migrations.py` |
| `CORSIA_CLIENT_METADATA_URL` | — | Sets the OAuth client metadata document URL. | `backend/infra/config.py` |
| `CORSIA_CORRECTIONS_ASSET_BASE_URL` | — | Sets the download URL for correction assets. | `backend/core/corrections_asset_download.py` |
| `CORSIA_CORRECTIONS_ASSET_DIR` | — | Selects the corrections asset directory. | `backend/core/corrections_asset_files.py` |
| `CORSIA_CPU_SAMPLER` | — | Enables process CPU sampling when set to 1. | `backend/infra/cpu_sampler.py` |
| `CORSIA_DB_LOOP_WRITE_STRICT` | — | Makes database writes on the event loop raise an error. | `backend/infra/db_loop_guard.py` |
| `CORSIA_DB_POOL_WORKERS` | — | Sets the asynchronous database worker count. | `backend/infra/db_async.py` |
| `CORSIA_DEVICES_DISABLE` | — | Disables the devices listener when set to 1. | `backend/core/devices_runtime.py` |
| `CORSIA_DIR` | — | Specifies the launcher checkout, which must match the script checkout. | `backend/infra/frontend_build.py`, `scripts/corsia` |
| `CORSIA_DRAIN_MAX_WAIT` | `'60'` | Sets how long shutdown waits for active work to reach a safe point, in seconds. | `backend/api/system_admin.py`, `backend/infra/drain.py`, `scripts/corsia.d/runtime.sh` |
| `CORSIA_ENV_FILE` | — | Selects the launcher environment file. | `scripts/corsia` |
| `CORSIA_GH_AGENT_CONFIG_DIR` | — | Selects the agents' GitHub account directory; an empty value turns the account off. | `backend/connections/github_agent_home.py` |
| `CORSIA_GITHUB_HEAD_CHECKS_ENABLE` | — | Enables GitHub pull request head check events when set to 1. | `backend/events/connectors/github_head_checks.py` |
| `CORSIA_GITHUB_NOTIFICATIONS_DISABLE` | — | Disables GitHub notifications polling when set to 1. | `backend/events/connectors/github_notifications.py` |
| `CORSIA_GITHUB_REPO_ACTIVITY_DISABLE` | — | Disables GitHub repository activity polling when set to 1. | `backend/events/connectors/github_repo_activity.py` |
| `CORSIA_GIT_LOCK_STALE_SECONDS` | `'5'` | Sets how many seconds old a Git lock must be before it may be removed. | `scripts/corsia.d/git_lock_recovery.sh` |
| `CORSIA_HEALTH_WAIT_SECONDS` | `'60'` | Sets the startup health wait in seconds. | `scripts/corsia.d/runtime.sh` |
| `CORSIA_LAUNCHD_BOOTSTRAP_ATTEMPTS` | `'15'` | Sets the number of launchd bootstrap attempts. | `scripts/corsia.d/service.sh` |
| `CORSIA_MAIL_POLLER_DISABLE` | — | Disables mail polling when set to 1. | `backend/events/connectors/mail_poller.py` |
| `CORSIA_MODEL_CATALOG_URL` | — | Sets the URL for a mirror of the public model catalog. | `backend/llm/public_model_catalog.py` |
| `CORSIA_ONNX_PYTHON` | — | Selects the Python interpreter for the isolated ONNX classifier process (defaults to the backend interpreter). With the backend interpreter, its effective import paths are passed explicitly to the child. With a different interpreter, the child uses its site-packages and `<interpreter>/../../classifier-packages`; it ignores `PYTHONPATH` and the user site. | `backend/core/onnx_asset.py`, `backend/core/onnx_child.py` |
| `CORSIA_OTLP_PORT` | — | Sets the local port that receives measures from external tools. | `backend/infra/otlp_listener.py` |
| `CORSIA_PRE_MIGRATION_BACKUPS_KEEP` | `'2'` | Sets how many pre-migration backups to keep. | `backend/infra/database_migrations.py` |
| `CORSIA_PROVIDER_STREAM_CAPTURE_DIR` | — | Sets the directory for captured provider streams. | `backend/subagents/stream_capture.py` |
| `CORSIA_PROVIDER_STREAM_CAPTURE_THREADS` | — | Selects chats whose provider streams are captured. | `backend/subagents/stream_capture.py` |
| `CORSIA_PR_QUIET_WATCH_DISABLE` | — | Disables the GitHub pull request quiet watch when set to 1. | `backend/events/connectors/github_pr_quiet_watch.py` |
| `CORSIA_PYTHON` | — | Selects the Python executable used by the launcher. | `backend/infra/frontend_build.py`, `scripts/corsia` |
| `CORSIA_RESTART_JITTER_SECONDS` | `'30'` | Sets the random delay applied to restart timing, in seconds. | `backend/automation/continuation/restart_jitter.py` |
| `CORSIA_SERVICE_LABEL` | `'com.corsia.prod'` | Sets the service label. | `scripts/corsia.d/service.sh`, `scripts/corsia.d/systemd.sh` |
| `CORSIA_SERVICE_MANAGER` | — | Selects the service manager. | `scripts/corsia.d/runtime.sh` |
| `CORSIA_SERVICE_PATH` | — | Overrides the executable search path used for the service. | `backend/cli_location.py` |
| `CORSIA_SILENT_CHILD_SECONDS` | `'1200'` | Sets how many seconds a delegated worker can go quiet before its parent is notified. | `backend/plans/delegation_child_lifecycle.py` |
| `CORSIA_STARTUP_CEILING_SECONDS` | `'900'` | Sets the maximum startup wait in seconds. | `scripts/corsia.d/runtime.sh` |
| `CORSIA_STARTUP_SECONDS_PER_GIB` | `'60'` | Sets the startup allowance per GiB in seconds. | `scripts/corsia.d/runtime.sh` |
| `CORSIA_STATE_DIR` | — | Selects the runtime state directory. | `backend/cli.py`, `backend/eval/host_access_action_review.py`, `backend/infra/agent_pool_child.py`, `backend/infra/agent_pool_ops.py`, `backend/infra/config.py`, `backend/infra/frontend_build.py`, `backend/infra/platform_paths.py`, `backend/jobs/file_cleanup_job.py`, `backend/registry/pr_history_reconciliation.py`, `scripts/corsia`, `scripts/corsia.d/app_mode.sh`, `scripts/corsia.d/runtime.sh`, `scripts/corsia.d/service.sh` |
| `CORSIA_T1_DEFAULT_BUDGET_SECONDS` | `'3600'` | Sets how many seconds an active task can run before its agent is prompted to check it. | `backend/automation/continuation/sources/watchdog.py` |
| `CORSIA_THREAD_ID` | — | Identifies the current chat for CLI calls. | `backend/cli_events.py`, `backend/core/fork_cc.py`, `backend/llm/isolated_structured.py`, `backend/scripts/delegate_cli.py`, `backend/scripts/doc_cli.py`, `backend/subagents/cc_stream.py`, `backend/tools/shell_environment.py` |
| `CORSIA_VERDICT_OWED_SECONDS` | `'1800'` | Sets how many seconds a returned worker's result can await review before its parent is reminded. | `backend/plans/delegation_owed_verdict.py` |
| `CORSIA_WORKSPACE` | — | Selects the workspace directory. | `backend/infra/agent_pool_child.py`, `backend/infra/agent_pool_ops.py`, `backend/infra/config.py`, `backend/infra/frontend_build.py`, `backend/jobs/file_cleanup_job.py`, `backend/registry/pr_history_reconciliation.py`, `scripts/corsia`, `scripts/corsia.d/app_mode.sh`, `scripts/corsia.d/service.sh` |
| `HERMES_HOME` | — | Selects the Hermes Agent directory for import. | `backend/tools/mcp_import_agents.py` |
| `OPENCLAW_CONFIG_PATH` | — | Selects the OpenClaw configuration file for import. | `backend/tools/mcp_import_agents.py` |
| `OPENCLAW_HOME` | — | Selects the OpenClaw home directory for import. | `backend/tools/mcp_import_agents.py` |
| `OPENCLAW_STATE_DIR` | — | Selects the OpenClaw state directory for import. | `backend/tools/mcp_import_agents.py` |

## Models, browser and review

| Variable | Default | What it does | Named in |
|---|---|---|---|
| `AGENT_BROWSER_ARGS` | — | Passes arguments to the browser process. | `backend/host_access/browser_launch.py`, `backend/host_access/browser_session_commands.py` |
| `AGENT_BROWSER_AUTO_CONNECT` | — | Controls automatic connection to a browser. | `backend/host_access/browser_cli.py` |
| `AGENT_BROWSER_CDP` | — | Selects a browser debugging endpoint. | `backend/host_access/browser_cli.py` |
| `AGENT_BROWSER_CONFIG` | — | Selects browser configuration. | `backend/host_access/browser_cli.py` |
| `AGENT_BROWSER_ENGINE` | — | Selects the browser engine. | `backend/host_access/browser_cli.py` |
| `AGENT_BROWSER_EXECUTABLE_PATH` | — | Selects the browser executable. | `backend/host_access/browser_cli.py` |
| `AGENT_BROWSER_PROVIDER` | — | Selects the browser provider. | `backend/host_access/browser_cli.py` |
| `CLAUDE_BIN` | — | Selects the Claude executable. | `backend/core/fork_render.py` |
| `CODEX_HOME` | — | Selects the Codex home directory. | `backend/subagents/codex_env.py`, `backend/tools/mcp_import.py` |
| `CORSIA_AGENT_BROWSER_VERSION_RANGE` | — | Sets the accepted agent-browser version range. | `backend/host_access/browser_cli.py` |
| `LITELLM_LOCAL_MODEL_COST_MAP` | — | Controls the local LiteLLM model cost map. | `backend/main.py` |

## Evaluation

| Variable | Default | What it does | Named in |
|---|---|---|---|
| `CORSIA_EVAL_ENDPOINT` | — | Sets the evaluation endpoint. | `backend/eval/_e2e.py`, `backend/eval/cli.py`, `backend/eval/solvers/corsia_turn.py`, `backend/eval/solvers/yaml_scenario.py` |
| `CORSIA_EVAL_JUDGE_MODEL` | — | Selects the evaluation judge model. | `backend/eval/cli.py`, `backend/eval/runner.py`, `backend/eval/tasks.py` |
| `CORSIA_EVAL_LOG_DIR` | — | Selects the evaluation log directory. | `backend/eval/runner.py` |
| `CORSIA_EVAL_MODE` | — | Enables evaluation measurements when set to 1. | `backend/eval/otel.py` |
| `CORSIA_EVAL_SUT_MODEL` | `'none/none'` | Selects the model under evaluation. | `backend/eval/runner.py` |
| `CORSIA_EVAL_TIMEOUT` | `'180'` | Sets the evaluation timeout. | `backend/eval/solvers/corsia_turn.py`, `backend/eval/solvers/yaml_scenario.py` |
| `CORSIA_EVAL_TOKEN` | — | Supplies the API token used for evaluation. | `backend/eval/_e2e.py`, `backend/eval/cli.py`, `backend/eval/credentials.py` |
| `CORSIA_EVAL_TOOL_ALLOWLIST` | — | Selects which tools are available during evaluation. | `backend/eval/tool_allowlist.py` |
| `CORSIA_WORKFLOW_JUDGE_MODEL` | — | Selects the workflow quality judge model. | `backend/eval/scorers/registry/workflow_quality.py` |

## Development and testing

| Variable | Default | What it does | Named in |
|---|---|---|---|
| `CI` | — | Identifies a CI environment for workspace checks. | `backend/infra/config.py` |
| `CORSIA_ALLOW_HOME_WORKSPACE_IN_CI` | — | Allows a home workspace in CI or tests. | `backend/infra/config.py` |
| `CORSIA_TEST_MODE` | — | Enables test-specific behavior when set to 1. | `backend/app_lifecycle.py`, `backend/app_startup_runtime.py`, `backend/connections/github_agent_home.py`, `backend/core/devices_runtime.py`, `backend/eval/harbor_tools.py`, `backend/eval/host_access_action_review.py`, `backend/eval/tool_allowlist.py`, `backend/events/connectors/github_head_checks.py`, `backend/events/connectors/github_notifications.py`, `backend/events/connectors/github_pr_quiet_watch.py`, `backend/events/connectors/github_repo_activity.py`, `backend/events/connectors/mail_poller.py`, `backend/infra/agent_pool_child.py`, `backend/infra/agent_pool_search.py`, `backend/infra/agent_pool_worker.py`, `backend/infra/config.py`, `backend/infra/otel_logs/lifecycle.py`, `backend/infra/startup_prerequisites.py`, `backend/infra/update_status.py`, `backend/main.py`, `backend/tools/private_runtime_files.py` |
| `GITHUB_ACTIONS` | — | Identifies GitHub Actions for workspace checks. | `backend/infra/config.py` |

## Standard variables CORSIA reads

| Variable | Default | What it does | Named in |
|---|---|---|---|
| `APPDATA` | — | Provides the Windows application data directory. | `backend/tools/mcp_import.py` |
| `CUSTOM_TIKTOKEN_CACHE_DIR` | — | Selects a custom tokenization cache directory. | `backend/core/token_estimation.py` |
| `GH_CONFIG_DIR` | — | Selects the GitHub CLI configuration directory. | `backend/connections/github_agent_home.py` |
| `HOME` | — | Provides the home directory. | `backend/infra/git_state_cache.py` |
| `LANG` | — | Provides locale information for region detection. | `backend/infra/os_region.py` |
| `LC_ALL` | — | Provides locale information for region detection. | `backend/infra/os_region.py` |
| `LOCALAPPDATA` | — | Provides the Windows local application data directory. | `backend/tools/mcp_import_agents.py` |
| `PATH` | — | Provides executable search paths. | `backend/cli_github.py`, `backend/tools/mcp_local_transport.py`, `backend/tools/shell_sandbox.py` |
| `PYTHONPATH` | — | Provides Python import paths; helper processes keep it after the backend directory. | `backend/infra/agent_pool_worker.py` |
| `SHELL` | — | Selects the user's shell. | `backend/cli_location.py` |
| `SSL_CERT_DIR` | — | Selects a folder of certificate authorities to trust in place of the default folder, which is `/etc/ssl/certs` on a Mac. Some connections, such as those to Microsoft, then trust only this folder, unless `SSL_CERT_FILE` is set too. | `backend/infra/https_context.py` |
| `SSL_CERT_FILE` | — | Selects a file of certificate authorities to trust in place of the default list. | `backend/infra/https_context.py` |
| `TIKTOKEN_CACHE_DIR` | — | Selects the tokenization cache directory. | `backend/core/token_estimation.py` |
| `TZ` | — | Provides the timezone for provider usage limits. | `backend/subagents/provider_usage_limits.py` |
| `XDG_CONFIG_HOME` | — | Selects the XDG configuration directory. | `backend/automation/script_sandbox.py`, `backend/infra/git_state_cache.py` |


## Internal and test variables

These variables are used internally or for tests.

- `CORSIA_AGENT_RESTART_ALLOWED`
- `CORSIA_BROWSER_INSTANCE_KEY`
- `CORSIA_CC_TOOL_TOKEN`
- `CORSIA_CC_TOOL_URL`
- `CORSIA_EVENT_TRACE`
- `CORSIA_FORK_ID`
- `CORSIA_FORK_TOOL_TOKEN`
- `CORSIA_GITHUB_NOTIFICATIONS_TEST_ENABLE`
- `CORSIA_GITHUB_REPO_ACTIVITY_TEST_ENABLE`
- `CORSIA_GIT_LOCK_RECOVERY_FAILURE_PREFIX`
- `CORSIA_HARBOR_BRIDGE_SOCKET`
- `CORSIA_INSTALL_FLOW`
- `CORSIA_INSTALL_LINUX`
- `CORSIA_LOG_CAPTURE_TEST_ENABLE`
- `CORSIA_MAIL_POLLER_TEST_ENABLE`
- `CORSIA_PROCESS_OWNER_MARKER`
- `CORSIA_RESTART_BACKEND_PORT`
- `CORSIA_RESTART_CALLER_TOKEN`
- `CORSIA_RESTART_OPERATION_ID`
- `CORSIA_RESTART_RESULT_FILE`
- `CORSIA_SCRIPT_GITHUB_SOCKET`
- `CORSIA_SCRIPT_GIVEN_SOCKET`
- `CORSIA_SCRIPT_SEND_SOCKET`
- `CORSIA_SCRIPT_TOOL_SOCKET`
- `CORSIA_SEARCH_TEST_MARKER`
- `CORSIA_SERVICE_GENERATION`
- `CORSIA_SOURCES_SERVICE_TOKEN`
- `CORSIA_SYSTEMD_SERVICE`
- `CORSIA_TOKEN`
- `CORSIA_TOOL_INVOCATION_ID`
- `DEFER_PYDANTIC_BUILD`
- `SPIKE_CC_MODEL`
