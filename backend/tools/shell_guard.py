"""Shell command guards and sandbox helpers."""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

from connections.github_agent import AgentAccountView
from host_access.redaction import (
    CommandRedactionError,
    redact_shell_command,
)
from host_access.refusal_messages import (
    LITERAL_CREDENTIAL_REFUSAL,
    normalization_refusal,
)
from infra.project_repo_policy import RepoPolicy
import tools.shell_sandbox as shell_sandbox
from tools.host_access_external import external_agent_sandbox_rules
from tools.host_path_policy import current_protected_host_path_policy
from tools.protected_path_rules import DENIED_EXECUTABLES
from tools.host_sandbox_floor import PROCESS_INSPECTION_RULES
from tools.shell_control_plane import runs_control_plane_operation
from tools.sandbox_config import (
    get_allowed_dirs_ro,
    get_sandbox_add_dirs_rw,
    is_safehouse_available,
)
from tools.shell_environment import safehouse_subprocess_env as safehouse_subprocess_env
from tools.unix_socket_policy import unix_socket_sandbox_rules
from tools.shell_environment import agent_account_deny_rule, agent_account_ro_dirs, agent_tool_ro_dirs, shell_env_pass_names
from tools.repo_sandbox_profile import _sandbox_path, pinned_repo_sandbox_profile

AvailabilityCheck = Callable[[], bool]

_MIN_SAFEHOUSE_VERSION = (0, 11, 1)
_NO_CLIPBOARD = '(deny mach-lookup (global-name "com.apple.pasteboard.1"))'  # agent-browser -> chromium-full grants it
_HOME = Path.home()
_HOME_LITERAL_PATTERN = re.escape(
    str(_HOME.expanduser().resolve(strict=False))
)


_PIPE_TO_SHELL_RE = re.compile(
    r"\b(curl|wget|fetch)\b[^|]*\|\s*(bash|sh|zsh|ksh|fish|tcsh|csh)\b",
    re.IGNORECASE,
)
_PROC_SUB_FETCH_RE = re.compile(
    r"(?:^|[\s;&|])(?:bash|sh|zsh|ksh|fish|tcsh|csh|source|\.)\s+<\(\s*(?:curl|wget|fetch)\b",
    re.IGNORECASE,
)
_EVAL_FETCH_RE = re.compile(
    r"\b(eval|exec)\b[^$]*\$\(\s*(curl|wget|fetch)\b",
    re.IGNORECASE,
)

_RCE_GUIDANCE = (
    "Fetching and executing remote code in one step is blocked. "
    "Download and inspect the artifact first, then execute it as a separate "
    "reviewed step."
)


def check_remote_code_execution(command: str) -> str | None:
    """Return an error when a shell command fetches and executes remote code."""
    if _PIPE_TO_SHELL_RE.search(command):
        return f"Error: piping fetched code to a shell is blocked. {_RCE_GUIDANCE}"
    if _PROC_SUB_FETCH_RE.search(command):
        return f"Error: executing fetched code via process substitution is blocked. {_RCE_GUIDANCE}"
    if _EVAL_FETCH_RE.search(command):
        return f"Error: eval/exec of fetched code is blocked. {_RCE_GUIDANCE}"
    return None


_PROTECTED_COMMAND_DENIES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "privilege escalation",
        re.compile(
            r"(?:^|[;&|]\s*)(?:/[A-Za-z0-9_./-]+/)?(?:sudo|doas|su)(?:\s|$)",
            re.IGNORECASE,
        ),
    ),
    (
        "destructive disk or raw-device operation",
        re.compile(
            r"(?:\b(?:mkfs(?:\.\w+)?|newfs(?:_\w+)?|fdisk)\b"
            r"|\bdiskutil\s+(?:erase|partition|zero|secureErase)"
            r"|(?:^|[\s>=])/(?:dev/)?r?disk\d)",
            re.IGNORECASE,
        ),
    ),
    (
        "host power operation",
        re.compile(
            r"(?:^|[;&|]\s*)(?:/[A-Za-z0-9_./-]+/)?"
            r"(?:shutdown|reboot|halt|poweroff)(?:\s|$)"
            r"|\bpmset\s+(?:sleepnow|shutdown|restart)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "fork bomb",
        re.compile(r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"),
    ),
    (
        "literal root or home erasure",
        re.compile(
            r"\brm\s+(?:-[A-Za-z]*[rf][A-Za-z]*\s+)+"
            r"(?:--\s+)?(?:"
            r"[\"']?/[\"']?"
            rf"|[\"']?{_HOME_LITERAL_PATTERN}/?[\"']?"
            rf"|[\"']{_HOME_LITERAL_PATTERN}[\"']/"
            r"|~/?"
            r"|[\"']?\$(?:HOME|\{HOME\})/?[\"']?"
            r"|[\"']\$(?:HOME|\{HOME\})[\"']/"
            r")(?=\s|$)",
            re.IGNORECASE,
        ),
    ),
)


def check_command_safety(command: str) -> str | None:
    """Apply protected-mode terminal guards before any permit is consumed."""
    if remote_error := check_remote_code_execution(command):
        return remote_error
    labels = [label for label, pattern in _PROTECTED_COMMAND_DENIES if pattern.search(command)]
    if runs_control_plane_operation(command):
        labels.append("CORSIA control-plane operation")
    if labels:
        return (
            "Error: Command blocked by protected-mode safety guard "
            f"({labels[0]}). Request reviewed host access, then retry the "
            "exact action."
        )
    try:
        redacted = redact_shell_command(command)
    except CommandRedactionError as exc:
        return f"Error: {normalization_refusal(exc)}"
    if redacted.literal_credentials:
        return f"Error: {LITERAL_CREDENTIAL_REFUSAL}"
    return None


def _canonical_paths(paths: list[Path]) -> list[Path]:
    seen: set[Path] = set()
    canonical: list[Path] = []
    for path in paths:
        resolved = path.expanduser().resolve(strict=False)
        if resolved not in seen:
            seen.add(resolved)
            canonical.append(resolved)
    return canonical


def _safehouse_executable() -> Path:
    executable = shutil.which("safehouse")
    if executable is None:
        raise FileNotFoundError("Agent Safehouse is unavailable")
    return Path(executable).expanduser().resolve(strict=False)


def safehouse_argv(
    command: str,
    cwd: str | Path,
    append_profile: str | Path,
    *,
    leased: bool = False,
    external_agent: bool = False,
    agent_account: AgentAccountView | None = None,
    thread_id: str | None = None,
    policies: list[RepoPolicy] | None = None,
) -> list[str]:
    """Build one direct Safehouse argv from the spawn's account view."""
    canonical_cwd = Path(cwd).expanduser().resolve(strict=False)
    canonical_profile = Path(append_profile).expanduser().resolve(strict=False)
    argv = [
        str(_safehouse_executable()),
        f"--workdir={canonical_cwd}" if leased else "--workdir=",
        "--trust-workdir-config=false",
    ]
    if leased:
        # Safehouse 0.11.1 otherwise installs a terminal deny for
        # ``<workdir>/.safehouse``. Workdir configuration is explicitly
        # untrusted below, so that file is not live lease authority.
        argv.append("--allow-workdir-config-writes")
    else:
        if rw := ":".join(map(str, _canonical_paths(get_sandbox_add_dirs_rw(thread_id, policies=policies)))):
            argv.append(f"--add-dirs={rw}")
        read_only = [*get_allowed_dirs_ro(policies=policies), *agent_account_ro_dirs(agent_account), *agent_tool_ro_dirs()]
        if ro := ":".join(map(str, _canonical_paths(read_only))):
            argv.append(f"--add-dirs-ro={ro}")
    argv.extend(
        [
            f"--enable={'docker' if leased else 'ssh'},agent-browser",
            f"--append-profile={canonical_profile}",
            f"--env-pass={shell_env_pass_names()}",
            "--",
            "/bin/bash",
            "--noprofile",
            "--norc",
            "-c",
            command,
        ]
    )
    return argv


def _terminal_boundary_profile(
    profile_path: Path,
    cwd: Path,
    *,
    leased: bool,
    external_agent: bool = False,
    agent_account: AgentAccountView | None = None,
    thread_id: str | None = None,
    granted_roots: tuple[Path, ...] = (),
) -> str:
    """Render the protected or reviewed lease boundary."""
    generated_profile = profile_path.expanduser().resolve(strict=False)
    selected_safehouse = Path(shutil.which("safehouse") or "safehouse")
    safehouse_paths = _canonical_paths([selected_safehouse, _safehouse_executable()])
    if leased:
        # Connected-provider tool confinement is established structurally at
        # the Claude Code and Codex launch seams, not by mutable path matching.
        direct_denied_executables: list[Path] = []
    else:
        direct_denied_executables = _canonical_paths(list(DENIED_EXECUTABLES))
    path_policy = current_protected_host_path_policy(
        generated_profile=generated_profile,
        safehouse_paths=safehouse_paths,
        granted_roots=granted_roots, thread_id=thread_id, shell_instruction_denies=not leased,
    )
    lines = [
        ";; CORSIA LEASE INVARIANTS" if leased
        else ";; CORSIA PROTECTED TERMINAL DENIES"
    ]
    if leased:
        lines.extend(
            [
                # Invariant 1: the process-private confinement cannot rewrite
                # its appended profile or replace/re-enter Safehouse.
                (f'(deny file-write* (literal "{_sandbox_path(generated_profile)}"))'),
                *(
                    f'(deny file-write* process-exec (literal "{_sandbox_path(path)}"))'
                    for path in safehouse_paths
                ),
                path_policy.hard_floor_sandbox_rules(include_state=True),
            ]
        )
        if external_agent:
            lines.append(external_agent_sandbox_rules(generated_profile, safehouse_paths, thread_id))
    else:
        lines += [path_policy.sandbox_rules(), _NO_CLIPBOARD, unix_socket_sandbox_rules(thread_id)]
        # While the agents' account is in use, the user's own gh credentials are out of reach.
        if (rule := agent_account_deny_rule(_sandbox_path, agent_account)) is not None:
            lines.append(rule)
    lines.extend(
        [
            # Invariants 1 and 2: the command can manage its own subprocesses,
            # but cannot inspect/control the backend or another thread's jail.
            PROCESS_INSPECTION_RULES,
            *(
                f'(deny process-exec (literal "{_sandbox_path(path)}"))'
                for path in direct_denied_executables
            ),
        ]
    )
    if not leased:
        # --workdir= skips Safehouse's config deny; retain it after all grants.
        config_path = _sandbox_path(cwd / ".safehouse")
        lines.append(f'(deny file-write* (literal "{config_path}"))')
    return "\n".join(lines) + "\n"


def execution_envelope_profile(
    command: str,
    cwd: str | Path,
    profile_path: str | Path,
    *,
    leased: bool,
    external_agent: bool = False,
    grant_policies: list[RepoPolicy] | None = None,
    controlled_policy: RepoPolicy | None = None,
    controlled_operation: str | None = None,
    policies: list[RepoPolicy] | None = None,
    agent_account: AgentAccountView | None = None,
    thread_id: str | None = None,
) -> str:
    """Render protected or reviewed-leased rules around one repo renderer."""
    canonical_cwd = Path(cwd).expanduser().resolve(strict=False)
    canonical_profile = Path(profile_path).expanduser().resolve(strict=False)
    terminal_rules = _terminal_boundary_profile(
        canonical_profile,
        cwd=canonical_cwd,
        leased=leased,
        external_agent=external_agent,
        agent_account=agent_account,
        thread_id=thread_id,
        granted_roots=tuple(get_sandbox_add_dirs_rw(thread_id, policies=policies)) if policies is not None and not leased else (),
    )
    if leased:
        return "(allow default)\n" + terminal_rules
    repository_rules = pinned_repo_sandbox_profile(
        command,
        str(canonical_cwd),
        controlled_policy=controlled_policy,
        controlled_operation=controlled_operation,
        grant_policies=grant_policies,
        policies=policies,
    )
    return repository_rules + terminal_rules


def safehouse_version_error() -> str | None:
    """Return a fail-closed error for an unverified or vulnerable Safehouse."""
    try:
        result = subprocess.run(
            [str(_safehouse_executable()), "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            env=safehouse_subprocess_env(None),
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired) as exc:
        return f"could not verify the Agent Safehouse version: {exc}"
    if result.returncode != 0:
        return "could not verify the Agent Safehouse version"

    match = re.search(r"\b(\d+)\.(\d+)\.(\d+)\b", result.stdout)
    if match is None:
        return "could not determine the Agent Safehouse version"
    version = tuple(int(part) for part in match.groups())
    if version < _MIN_SAFEHOUSE_VERSION:
        found = ".".join(str(part) for part in version)
        return (
            "Agent Safehouse 0.11.1 or newer is required "
            f"(found {found})"
        )
    return None


def is_sandbox_denial(
    stderr: str, is_available: AvailabilityCheck = is_safehouse_available,
) -> bool:
    """Recognize platform filesystem denial text after a sandboxed launch."""
    return shell_sandbox.is_denial(stderr, is_available)
