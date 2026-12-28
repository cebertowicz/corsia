#!/usr/bin/env python3
"""Generate the environment configuration reference from named reads."""
from __future__ import annotations

import argparse
import ast
from collections import defaultdict
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "docs/reference/configuration.md"

# Each entry is an explicit reviewed classification. Descriptions are kept here
# so a new environment read must be classified before the page can be generated.
DOCUMENTED = {
    "AGENT_BROWSER_ARGS": "Passes arguments to the browser process.",
    "AGENT_BROWSER_AUTO_CONNECT": "Controls automatic connection to a browser.",
    "AGENT_BROWSER_CDP": "Selects a browser debugging endpoint.",
    "AGENT_BROWSER_CONFIG": "Selects browser configuration.",
    "AGENT_BROWSER_ENGINE": "Selects the browser engine.",
    "AGENT_BROWSER_EXECUTABLE_PATH": "Selects the browser executable.",
    "AGENT_BROWSER_PROVIDER": "Selects the browser provider.",
    "APPDATA": "Provides the Windows application data directory.",
    "BACKEND_LOG": "Sets the backend log path in the launcher.",
    "BACKEND_PORT": "Sets the backend port.",
    "CI": "Identifies a CI environment for workspace checks.",
    "CLAUDE_BIN": "Selects the Claude executable.",
    "CODEX_HOME": "Selects the Codex home directory.",
    "CORSIA_AGENT_BROWSER_VERSION_RANGE": "Sets the accepted agent-browser version range.",
    "CORSIA_ALLOW_HOME_WORKSPACE_IN_CI": "Allows a home workspace in CI or tests.",
    "CORSIA_CPU_SAMPLER": "Enables process CPU sampling when set to 1.",
    "CORSIA_CORRECTIONS_ASSET_BASE_URL": "Sets the download URL for correction assets.",
    "CORSIA_DB_LOOP_WRITE_STRICT": "Makes database writes on the event loop raise an error.",
    "CORSIA_EVAL_TOKEN": "Supplies the API token used for evaluation.",
    "CORSIA_EVAL_TOOL_ALLOWLIST": "Selects which tools are available during evaluation.",
    "CORSIA_GH_AGENT_CONFIG_DIR": "Selects the agents' GitHub account directory; an empty value turns the account off.",
    "CORSIA_GITHUB_HEAD_CHECKS_ENABLE": "Enables GitHub pull request head check events when set to 1.",
    "CORSIA_GITHUB_REPO_ACTIVITY_DISABLE": "Disables GitHub repository activity polling when set to 1.",
    "CORSIA_MAIL_POLLER_DISABLE": "Disables mail polling when set to 1.",
    "CORSIA_MODEL_CATALOG_URL": "Sets the URL for a mirror of the public model catalog.",
    "CORSIA_ONNX_PYTHON": "Selects the Python interpreter for the isolated ONNX classifier process (defaults to the backend interpreter). With the backend interpreter, its effective import paths are passed explicitly to the child. With a different interpreter, the child uses its site-packages and `<interpreter>/../../classifier-packages`; it ignores `PYTHONPATH` and the user site.",
    "CORSIA_OTLP_PORT": "Sets the local port that receives measures from external tools.",
    "CORSIA_PROVIDER_STREAM_CAPTURE_DIR": "Sets the directory for captured provider streams.",
    "CORSIA_PROVIDER_STREAM_CAPTURE_THREADS": "Selects chats whose provider streams are captured.",
    "CORSIA_PR_QUIET_WATCH_DISABLE": "Disables the GitHub pull request quiet watch when set to 1.",
    "HERMES_HOME": "Selects the Hermes Agent directory for import.",
    "OPENCLAW_CONFIG_PATH": "Selects the OpenClaw configuration file for import.",
    "OPENCLAW_HOME": "Selects the OpenClaw home directory for import.",
    "OPENCLAW_STATE_DIR": "Selects the OpenClaw state directory for import.",
    "CORSIA_ANALYTICS_DISABLE": "Disables product analytics when set to 1.",
    "CORSIA_ANALYTICS_PROJECT": "Sets the project identifier for product events.",
    "CORSIA_API_BASE": "Sets the CORSIA API base URL for CLI clients.",
    "CORSIA_API_TOKEN": "Supplies an API token to CLI clients.",
    "CORSIA_API_TOKEN_FILE": "Selects the file containing the CLI API token.",
    "CORSIA_BACKUP_FREE_FLOOR_BYTES": "Sets the free-space floor for migration backups.",
    "CORSIA_CLIENT_METADATA_URL": "Sets the OAuth client metadata document URL.",
    "CORSIA_CORRECTIONS_ASSET_DIR": "Selects the corrections asset directory.",
    "CORSIA_DB_POOL_WORKERS": "Sets the asynchronous database worker count.",
    "CORSIA_DEVICES_DISABLE": "Disables the devices listener when set to 1.",
    "CORSIA_DIR": "Specifies the launcher checkout, which must match the script checkout.",
    "CORSIA_DRAIN_MAX_WAIT": "Sets how long shutdown waits for active work to reach a safe point, in seconds.",
    "CORSIA_ENV_FILE": "Selects the launcher environment file.",
    "CORSIA_EVAL_ENDPOINT": "Sets the evaluation endpoint.",
    "CORSIA_EVAL_JUDGE_MODEL": "Selects the evaluation judge model.",
    "CORSIA_EVAL_LOG_DIR": "Selects the evaluation log directory.",
    "CORSIA_EVAL_MODE": "Enables evaluation measurements when set to 1.",
    "CORSIA_EVAL_SUT_MODEL": "Selects the model under evaluation.",
    "CORSIA_EVAL_TIMEOUT": "Sets the evaluation timeout.",
    "CORSIA_GIT_LOCK_STALE_SECONDS": "Sets how many seconds old a Git lock must be before it may be removed.",
    "CORSIA_GITHUB_NOTIFICATIONS_DISABLE": "Disables GitHub notifications polling when set to 1.",
    "CORSIA_HEALTH_WAIT_SECONDS": "Sets the startup health wait in seconds.",
    "CORSIA_LAUNCHD_BOOTSTRAP_ATTEMPTS": "Sets the number of launchd bootstrap attempts.",
    "CORSIA_PRE_MIGRATION_BACKUPS_KEEP": "Sets how many pre-migration backups to keep.",
    "CORSIA_PYTHON": "Selects the Python executable used by the launcher.",
    "CORSIA_RESTART_JITTER_SECONDS": "Sets the random delay applied to restart timing, in seconds.",
    "CORSIA_SERVICE_LABEL": "Sets the service label.",
    "CORSIA_SERVICE_MANAGER": "Selects the service manager.",
    "CORSIA_SERVICE_PATH": "Overrides the executable search path used for the service.",
    "CORSIA_SILENT_CHILD_SECONDS": "Sets how many seconds a delegated worker can go quiet before its parent is notified.",
    "CORSIA_STARTUP_CEILING_SECONDS": "Sets the maximum startup wait in seconds.",
    "CORSIA_STARTUP_SECONDS_PER_GIB": "Sets the startup allowance per GiB in seconds.",
    "CORSIA_STATE_DIR": "Selects the runtime state directory.",
    "CORSIA_T1_DEFAULT_BUDGET_SECONDS": "Sets how many seconds an active task can run before its agent is prompted to check it.",
    "CORSIA_TEST_MODE": "Enables test-specific behavior when set to 1.",
    "CORSIA_THREAD_ID": "Identifies the current chat for CLI calls.",
    "CORSIA_VERDICT_OWED_SECONDS": "Sets how many seconds a returned worker's result can await review before its parent is reminded.",
    "CORSIA_WORKFLOW_JUDGE_MODEL": "Selects the workflow quality judge model.",
    "CORSIA_WORKSPACE": "Selects the workspace directory.",
    "CUSTOM_TIKTOKEN_CACHE_DIR": "Selects a custom tokenization cache directory.",
    "GH_CONFIG_DIR": "Selects the GitHub CLI configuration directory.",
    "GITHUB_ACTIONS": "Identifies GitHub Actions for workspace checks.",
    "HOME": "Provides the home directory.",
    "LANG": "Provides locale information for region detection.",
    "LC_ALL": "Provides locale information for region detection.",
    "LITELLM_LOCAL_MODEL_COST_MAP": "Controls the local LiteLLM model cost map.",
    "LOCALAPPDATA": "Provides the Windows local application data directory.",
    "PATH": "Provides executable search paths.",
    "PYTHONPATH": "Provides Python import paths; helper processes keep it after the backend directory.",
    "SHELL": "Selects the user's shell.",
    "SSL_CERT_DIR": "Selects a folder of certificate authorities to trust in place of the default folder, which is `/etc/ssl/certs` on a Mac. Some connections, such as those to Google and Microsoft, then trust only this folder, unless `SSL_CERT_FILE` is set too.",
    "SSL_CERT_FILE": "Selects a file of certificate authorities to trust in place of the default list.",
    "TIKTOKEN_CACHE_DIR": "Selects the tokenization cache directory.",
    "TZ": "Provides the timezone for provider usage limits.",
    "XDG_CONFIG_HOME": "Selects the XDG configuration directory.",
}
INTERNAL = {
    "CORSIA_AGENT_RESTART_ALLOWED", "CORSIA_EVENT_TRACE", "CORSIA_LOG_CAPTURE_TEST_ENABLE",
    "CORSIA_PROCESS_OWNER_MARKER", "CORSIA_SYSTEMD_SERVICE",
    "CORSIA_TOOL_INVOCATION_ID",
    "CORSIA_GITHUB_NOTIFICATIONS_TEST_ENABLE", "CORSIA_GITHUB_REPO_ACTIVITY_TEST_ENABLE",
    "CORSIA_HARBOR_BRIDGE_SOCKET", "CORSIA_MAIL_POLLER_TEST_ENABLE",
    "CORSIA_SCRIPT_GITHUB_SOCKET", "CORSIA_SCRIPT_GIVEN_SOCKET", "CORSIA_SCRIPT_SEND_SOCKET",
    "CORSIA_SCRIPT_TOOL_SOCKET", "CORSIA_SOURCES_SERVICE_TOKEN",
    "CORSIA_BROWSER_INSTANCE_KEY", "CORSIA_CC_TOOL_TOKEN", "CORSIA_CC_TOOL_URL",
    "CORSIA_FORK_ID", "CORSIA_FORK_TOOL_TOKEN",
    "CORSIA_GIT_LOCK_RECOVERY_FAILURE_PREFIX", "CORSIA_INSTALL_FLOW", "CORSIA_INSTALL_LINUX",
    "CORSIA_RESTART_BACKEND_PORT", "CORSIA_RESTART_CALLER_TOKEN", "CORSIA_RESTART_OPERATION_ID",
    "CORSIA_RESTART_RESULT_FILE", "CORSIA_SEARCH_TEST_MARKER", "CORSIA_SERVICE_GENERATION",
    "CORSIA_TOKEN", "SPIKE_CC_MODEL",
    "DEFER_PYDANTIC_BUILD",
}

NOT_SETTINGS = {
    "CORSIA_ADMISSION_NESTED", "CORSIA_ADMISSION_TIMEOUT",
    "CORSIA_REDACTED_VALUE", "CORSIA_TOOL_RESULT_PREVIEW",
    # Read from another process (a dev frontend) to find its backend port.
    "CORSIA_BACKEND_URL",
}

STANDARD = {"PATH", "PYTHONPATH", "HOME", "SHELL", "TZ", "LANG", "LC_ALL", "APPDATA", "LOCALAPPDATA",
            "XDG_CONFIG_HOME", "GH_CONFIG_DIR", "TIKTOKEN_CACHE_DIR", "CUSTOM_TIKTOKEN_CACHE_DIR",
            "SSL_CERT_DIR", "SSL_CERT_FILE"}
DEVELOPMENT = {"CORSIA_TEST_MODE", "CORSIA_ALLOW_HOME_WORKSPACE_IN_CI", "CI", "GITHUB_ACTIONS"}
MODEL = {"CLAUDE_BIN", "CODEX_HOME"}


def add(found, name, path, default):
    if isinstance(name, str):
        found[name][0].add(path.relative_to(ROOT).as_posix())
        # An empty fallback only makes an unset variable read as empty; it is not a default.
        if default is not None and default != repr(""):
            found[name][1].add(default)


def python_reads(path, found):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if re.fullmatch(r"CORSIA_[A-Z0-9_]+", node.value):
                add(found, node.value, path, None)
        key = None
        default = None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if ast.unparse(node.func) in {"os.environ.get", "os.getenv"} and node.args:
                key = node.args[0]
                if len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                    default = repr(node.args[1].value)
        elif isinstance(node, ast.Subscript) and ast.unparse(node.value) == "os.environ":
            if isinstance(node.ctx, ast.Load):
                key = node.slice
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            add(found, key.value, path, default)


def shell_reads(path, found):
    text = path.read_text(encoding="utf-8")
    pattern = r"\$\{((?:CORSIA|BACKEND)_[A-Z0-9_]+)([^}]*)\}"
    for match in re.finditer(pattern, text):
        suffix = match.group(2)
        # A fallback is a default only when it is the whole quoted word ("${NAME:-value}"),
        # not text inside a message.
        whole = text[match.start() - 1:match.start()] == '"' and text[match.end():match.end() + 1] == '"'
        default = suffix[2:] if suffix.startswith(":-") and whole else None
        if default is not None:
            default = None if any(char in default for char in "$`{}") else repr(default)
        add(found, match.group(1), path, default)


def discover():
    found = defaultdict(lambda: (set(), set()))
    paths = []
    for path in sorted((ROOT / "backend").rglob("*.py")):
        relative = path.relative_to(ROOT / "backend")
        if "tests" in relative.parts or relative == Path("conftest.py"):
            continue
        if len(relative.parts) == 1 and path.name.startswith("e2e_"):
            continue
        paths.append(path)
        python_reads(path, found)
    for path in [ROOT / "scripts/corsia", *sorted((ROOT / "scripts/corsia.d").glob("*.sh"))]:
        shell_reads(path, found)
    missing = {name for name in DOCUMENTED if not name.startswith("CORSIA_")} - set(found)
    if missing:
        for path in paths:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in missing:
                    add(found, node.value, path, None)
    return found


def cell(value):
    return str(value).replace("|", "\\|").replace("\n", " ")


def area(name):
    if name in STANDARD:
        return "Standard variables CORSIA reads"
    if name in DEVELOPMENT:
        return "Development and testing"
    if name.startswith(("CORSIA_EVAL_", "CORSIA_WORKFLOW_JUDGE_MODEL")):
        return "Evaluation"
    if name in MODEL or name.startswith(("AGENT_BROWSER_", "CORSIA_AGENT_BROWSER_", "LITELLM_", "CORSIA_REVIEWER_")):
        return "Models, browser and review"
    return "CORSIA settings"


def render():
    found = discover()
    groups = (set(DOCUMENTED), INTERNAL, NOT_SETTINGS)
    classified = set.union(*groups)
    overlap = {name for name in classified if sum(name in group for group in groups) > 1}
    if overlap or set(found) != classified:
        raise ValueError(f"Unclassified: {sorted(set(found) - classified)}; "
                         f"stale: {sorted(classified - set(found))}; overlap: {sorted(overlap)}")
    lines = ["# Configuration reference", "", "This page lists CORSIA names found in code and other variables read by name. "
             "Defaults show literal fallbacks; a dash means any default is set in code in the listed files.", "",
             "Generate it with `python scripts/docs/generate_config.py`; add `--check` to compare the page.", ""]
    for section in ("CORSIA settings", "Models, browser and review", "Evaluation",
                    "Development and testing", "Standard variables CORSIA reads"):
        names = sorted(name for name in DOCUMENTED if area(name) == section)
        if not names:
            continue
        lines.extend([f"## {section}", "", "| Variable | Default | What it does | Named in |", "|---|---|---|---|"])
        for name in names:
            paths, defaults = found[name]
            locations = ", ".join(f"`{cell(p)}`" for p in sorted(paths))
            values = ", ".join(
                f"`{cell(d)}`" for d in sorted(defaults)) or "—"
            lines.append(f"| `{cell(name)}` | {values} | {cell(DOCUMENTED[name])} | {locations} |")
        lines.append("")
    lines.extend(["", "## Internal and test variables", "", "These variables are used internally or for tests.", ""])
    lines.extend(f"- `{name}`" for name in sorted(INTERNAL))
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    content = render()
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_text(encoding="utf-8") != content:
            print(f"Out of date: {OUTPUT.relative_to(ROOT)}", file=sys.stderr)
            return 1
    else:
        OUTPUT.write_text(content, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
