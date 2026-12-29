"""Protected-mode host path policy.

Reviewed actions consume their exact permit instead of consulting this policy.
Without a permit, direct filesystem actions and the terminal sandbox share this
inventory so protected execution remains consistent across tools.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import sys
from typing import Iterable

from host_access.browser_ports import socket_roots
from infra.log_files import logs_dir
from tools.host_path_resolution import (
    canonical,
    contains,
    containment_key,
    denied_paths_in,
    linux_denied_paths_in,
    resolution_touches,
)
from tools.host_sandbox_floor import NUMBERED_PLACES, credential_ancestor_pins, hard_floor_rules, stored_credential_roots
from tools.launch_agent_plists import corsia_plist_deny_rule, is_corsia_plist
from tools.project_fence import Fence, fence_for_thread
from tools.protected_path_rules import ancestor_pins
from tools.sandbox_git import sandbox_literal
from tools.shell_instruction_deny import InstructionDenies
from tools.workspace_git_paths import is_workspace_git_metadata, workspace_git_history_rules


_CONTROL_FILES = (
    Path("/tmp/corsia-restart"),
    Path("/tmp/corsia-rebuild-ui"),
    Path("/tmp/corsia-restart.log"),
)
_RAW_DEVICE_RE = re.compile(r"^/dev/(?:r?disk)[^/]*$")
GENERATED_WORKSPACE_PROJECTIONS = (Path(".corsia/context"), Path(".corsia/skills"))
# Only for a place no host-access lease can open. Elsewhere it would turn an agent away from a review it may ask for.
_NO_LEASE = " No host-access lease can open it."
_PRIVATE_STATE_DENIAL = "CORSIA and Safehouse private state is blocked in protected mode."
_PINNED_FOLDER = " A host-access lease can read this folder but not change the folder itself."
_CREDENTIAL_DENIAL = "Stored secrets are closed to every agent route." + _NO_LEASE
_BROWSER_DENIAL = "This folder belongs to CORSIA's shared browser. Use the browser tools instead." + _NO_LEASE
_NUMBERED_DENIAL = "This path is a number, not a file's name. Give the file's own path." + _NO_LEASE

@dataclass(frozen=True, slots=True)
class ProtectedHostPathPolicy:
    """Canonical protected-mode path policy for host-capable tools."""

    home: Path
    state_root: Path
    generated_profile: Path | None = None
    safehouse_paths: tuple[Path, ...] = ()
    write_roots: tuple[Path, ...] = ()
    workspace: Path | None = None
    granted_roots: tuple[Path, ...] = ()
    fence: Fence = Fence()
    instruction: InstructionDenies = InstructionDenies()  # shell-only; file tools never set it

    def __post_init__(self) -> None:
        object.__setattr__(self, "home", canonical(self.home))
        object.__setattr__(self, "state_root", canonical(self.state_root))
        if self.workspace is not None:
            object.__setattr__(self, "workspace", canonical(self.workspace))
        if self.generated_profile is not None:
            object.__setattr__(
                self,
                "generated_profile",
                canonical(self.generated_profile),
            )
        object.__setattr__(
            self,
            "safehouse_paths",
            tuple(dict.fromkeys(canonical(path) for path in self.safehouse_paths)),
        )
        object.__setattr__(
            self,
            "write_roots",
            tuple(dict.fromkeys(canonical(path) for path in self.write_roots)),
        )

    @property
    def ssh_root(self) -> Path:
        return self.home / ".ssh"

    @property
    def logs_root(self) -> Path:
        """The macOS location for readable, non-writable CORSIA logs."""
        return self.home / "Library" / "Logs" / "CORSIA"

    @property
    def private_roots(self) -> tuple[Path, ...]:
        return (
            self.home / ".corsia",
            self.home / ".config" / "safehouse",
        )

    @property
    def generated_roots(self) -> tuple[Path, ...]:
        """Workspace projections the backend regenerates; agents never write them."""
        if self.workspace is None:
            return ()
        return tuple(canonical(self.workspace / path) for path in GENERATED_WORKSPACE_PROJECTIONS)

    @property
    def ancestor_pins(self) -> tuple[Path, ...]:
        """Ancestors of every protected path inside a granted write root."""
        return ancestor_pins(
            (*self.generated_roots, *self.write_roots, *self.control_files, *self.instruction.paths),
            (root for root in (self.workspace, *self.granted_roots) if root is not None),
            (Path("/"), self.home),
        )

    @property
    def credential_roots(self) -> tuple[Path, ...]:
        """Folders of stored secrets, closed to every agent route, leases included.

        The System hard floor covers protected credentials and a lease never
        opens it. Add a root to ``stored_credential_roots`` only with the project owner's approval.
        """
        return stored_credential_roots(self.state_root, self.home)

    @property
    def control_files(self) -> tuple[Path, ...]:
        return tuple(
            canonical(path)
            for path in (
                *_CONTROL_FILES,
                self.state_root / "runtime" / "corsia-restart.signal",
            )
        )

    def hard_floor_denial(self, path: Path, *, for_write: bool = False) -> str | None:
        """Return non-leaseable denials for state, credentials, the browser's folder, workspace Git and Safehouse writes.

        Symlinks and ``..`` are traced component-wise, so a route into a
        protected root is refused as well as the canonical path.
        """
        try:
            candidate = canonical(path)
        except (OSError, RuntimeError):
            # A symlink loop reaches no credential root; the caller's ordinary
            # boundary still treats an unresolved loop as needing review.
            candidate = None
        for root in self.credential_roots:
            if candidate is not None and contains(root, candidate):
                return _CREDENTIAL_DENIAL
            if resolution_touches(root, path, loop_touches=False):
                return _CREDENTIAL_DENIAL
        if (candidate is not None and contains(self.state_root, candidate)) or resolution_touches(self.state_root, path, loop_touches=False):
            return self._state_denial()
        for root in socket_roots():
            if (candidate is not None and contains(root, candidate)) or resolution_touches(root, path, loop_touches=False):
                return _BROWSER_DENIAL
        if candidate is not None and any(contains(root, candidate) for root in NUMBERED_PLACES):
            return _NUMBERED_DENIAL
        if candidate is not None and is_workspace_git_metadata(self.workspace, candidate):
            return "Workspace Git history is blocked; use workspace_history or workspace_commit." + _NO_LEASE
        if for_write and candidate is not None:
            if self.generated_profile is not None and contains(self.generated_profile, candidate):
                return "The active Safehouse profile is blocked in protected mode." + _NO_LEASE
            if any(contains(program, candidate) for program in self.safehouse_paths):
                return "Safehouse executable writes are blocked in protected mode." + _NO_LEASE
        return None

    def denial(self, path: Path, *, for_write: bool) -> str | None:
        """Return the protected-mode denial for ``path``, if any."""
        if message := self.hard_floor_denial(path, for_write=for_write):
            return message
        candidate = canonical(path)
        if any(contains(root, candidate) for root in self.private_roots):
            pinned = candidate in credential_ancestor_pins(self.credential_roots, self.home)
            return _PRIVATE_STATE_DENIAL + (_PINNED_FOLDER if pinned else "")

        if contains(self.ssh_root, candidate):
            read_literals = {
                self.ssh_root / "config",
                self.ssh_root / "known_hosts",
                self.ssh_root / "known_hosts.old",
                self.ssh_root / "allowed_signers",
            }
            write_literals = {
                self.ssh_root / "known_hosts",
                self.ssh_root / "known_hosts.old",
            }
            if for_write and candidate in write_literals:
                return None
            if not for_write and (
                candidate in read_literals
                or contains(self.ssh_root / "config.d", candidate)
            ):
                return None
            return "SSH private material is blocked in protected mode."

        if _RAW_DEVICE_RE.fullmatch(str(candidate)):
            return "Raw device access is blocked in protected mode."

        if not for_write:
            return None

        if sys.platform == "darwin" and resolution_touches(self.logs_root, path):
            return "CORSIA log files are read-only in protected mode."
        if any(contains(root, candidate) for root in self.generated_roots):
            return "CORSIA manages the context and skills files under .corsia, so they cannot be changed in protected mode."

        if any(contains(path, candidate) for path in self.control_files):
            return "CORSIA control-file writes are blocked in protected mode."
        launch_agents = self.home / "Library" / "LaunchAgents"
        if containment_key(candidate.parent) == containment_key(launch_agents) and is_corsia_plist(candidate.name):
            return "CORSIA launch-agent files are blocked in protected mode."
        if containment_key(candidate) in {"/", containment_key(self.home)}:
            return (
                "Root and home-directory writes are blocked in protected mode."
                + _NO_LEASE
            )
        return None

    def _state_denial(self) -> str:
        """Name the state root, the non-leaseable floor and scoped alternatives."""
        return (
            f"CORSIA runtime state ({self.state_root}) is blocked." + _NO_LEASE
            + " Use scoped tools such as audit_read for logs and usage and "
            "thread history tools for conversation history."
        )

    def ordinary_denial(self, path: Path, *, for_write: bool) -> str | None:
        """Return a denial that applies before reviewed lease elevation."""
        # Trace the lexical path first: Python 3.11 raises while resolving a
        # symlink loop, while this boundary deliberately treats an unresolved
        # loop as requiring reviewed host access.
        if message := self.hard_floor_denial(path):
            # Credential roots retain their more specific guidance.
            return message
        if resolution_touches(self.state_root, path):
            return self._state_denial()
        candidate = canonical(path)
        if contains(self.state_root, candidate):
            return self._state_denial()
        if for_write and sys.platform == "darwin" and resolution_touches(self.logs_root, path):
            return "CORSIA log files are read-only in protected mode."
        return self.denial(candidate, for_write=for_write)

    def denial_guidance_for_output(self, text: str, cwd: Path | None = None) -> str | None:
        """Name the refused path from tool output and its lease eligibility.

        The shell sandbox reports only ``Operation not permitted``, which tells
        an agent nothing about whether to apply for a lease or stop trying. The
        policy already words both outcomes, so reuse those exact messages
        rather than restating them. On Linux only a fenced project is named, from bwrap's ``Permission denied``.
        """
        guidance = self.denial_guidance_for_paths(denied_paths_in(text))
        if guidance or sys.platform != "linux" or cwd is None:
            return guidance
        return next(filter(None, (self.fence.refusal(p) or self.instruction.refusal(p) for p in linux_denied_paths_in(text, cwd))), None)

    def denial_guidance_for_paths(self, paths: Iterable[Path]) -> str | None:
        """Name the first denied protected path from an already-parsed path list."""
        for path in paths:
            if message := self.fence.refusal(path) or self.instruction.refusal(path):
                return message
            message = self.ordinary_denial(path, for_write=False) or self.denial(path, for_write=True)
            if message:
                return f"{path} — {message}"
        return None

    def hard_floor_sandbox_rules(self, *, include_state: bool = False) -> str:
        """Render the shared floor and, for agent leases, the runtime state floor."""
        floor = hard_floor_rules(self.credential_roots, self.home, sandbox_literal)
        state = [f'(deny file-read* file-write* (subpath "{sandbox_literal(self.state_root)}"))'] if include_state else []
        return "\n".join([floor, *state, *self.fence.local_only_rules(sandbox_literal), *workspace_git_history_rules(self.workspace)])

    def sandbox_rules(self) -> str:
        """Render protected Seatbelt rules from the protected path inventory."""
        ssh = self.ssh_root
        known = [path for path in (ssh / "known_hosts", ssh / "known_hosts.old") if not os.path.isdir(path)]
        launch_agents = self.home / "Library" / "LaunchAgents"
        denied_roots = (self.state_root, *self.private_roots)
        instance_logs = logs_dir(self.state_root, home=self.home, platform="darwin")
        # Safehouse's base profile denies Library/Logs. Put the narrow read
        # grant before our floors so state and credential denials still win.
        lines = [
            f'(allow file-read-metadata (literal "{sandbox_literal(self.logs_root.parent)}"))',
            f'(allow file-read-metadata (literal "{sandbox_literal(self.logs_root)}"))',
            f'(allow file-read* (subpath "{sandbox_literal(instance_logs)}"))',
            f'(deny file-write* (subpath "{sandbox_literal(self.logs_root)}"))',
            *(
                f'(deny file-read* file-write* (subpath "{sandbox_literal(path)}"))'
                for path in denied_roots
            ),
        ]
        lines.append(self.hard_floor_sandbox_rules())
        if self.generated_profile is not None:
            lines.append(
                f"(deny file-read* file-write* "
                f'(literal "{sandbox_literal(self.generated_profile)}"))'
            )
        lines.extend(
            [
                *(
                    f'(deny file-write* (literal "{sandbox_literal(path)}"))'
                    for path in self.control_files
                ),
                *(
                    f'(deny file-write* process-exec (literal "{sandbox_literal(path)}"))'
                    for path in self.safehouse_paths
                ),
                *(
                    f'(deny file-write* (subpath "{sandbox_literal(path)}"))'
                    for path in dict.fromkeys((*self.write_roots, *self.generated_roots))
                ),
                *(
                    f'(deny file-write* (literal "{sandbox_literal(path)}"))'
                    for path in self.ancestor_pins
                ),
                *self.instruction.rules(sandbox_literal),
                corsia_plist_deny_rule(sandbox_literal(launch_agents)),
                '(deny file-read* file-write* (regex #"^/dev/(r?disk|rdisk)[0-9].*"))',
                (
                    f'(deny file-write* (literal "/") '
                    f'(literal "{sandbox_literal(self.home)}"))'
                ),
                f'(deny file-read* file-write* (subpath "{sandbox_literal(ssh)}"))',
                f'(allow file-read-metadata (literal "{sandbox_literal(ssh)}"))',
                (
                    f"(allow file-read* "
                    f'(literal "{sandbox_literal(ssh / "config")}") '
                    f'(literal "{sandbox_literal(ssh / "known_hosts")}") '
                    f'(literal "{sandbox_literal(ssh / "known_hosts.old")}") '
                    f'(literal "{sandbox_literal(ssh / "allowed_signers")}") '
                    f'(subpath "{sandbox_literal(ssh / "config.d")}"))'
                ),
                # Files only: a folder by either name may hold a repository, whose rules come earlier and would lose.
                *(["(allow file-write* " + " ".join(f'(literal "{sandbox_literal(path)}")' for path in known) + ")"] if known else []),
            ]
        )
        return "\n".join([*lines, *self.fence.ordinary_rules(sandbox_literal)])


def current_protected_host_path_policy(
    *,
    generated_profile: Path | None = None,
    safehouse_paths: Iterable[Path] = (),
    write_roots: Iterable[Path] = (),
    granted_roots: Iterable[Path] = (),
    thread_id: str | None = None,
    fence: Fence | None = None,
    shell_instruction_denies: bool = False,  # the protected shell's extra write denies
) -> ProtectedHostPathPolicy:
    """Build the live policy, with the caller's fenced project roots, without caching."""
    from infra.config import STATE_ROOT, WORKSPACE

    from tools.managed_runtime import application_cache_root

    discovered = shutil.which("safehouse")
    paths = tuple(safehouse_paths)
    if discovered is not None:
        paths = (*paths, Path(discovered))
    return ProtectedHostPathPolicy(
        home=Path.home(),
        state_root=STATE_ROOT,
        generated_profile=generated_profile,
        safehouse_paths=paths,
        write_roots=(application_cache_root(), *write_roots),
        workspace=WORKSPACE,
        granted_roots=tuple(granted_roots),
        fence=fence if fence is not None else fence_for_thread(thread_id),
        instruction=InstructionDenies.for_shell(WORKSPACE) if shell_instruction_denies else InstructionDenies(),
    )


def ordinary_host_path_denial(
    path: Path,
    *,
    for_write: bool,
    fence: Fence | None = None,
) -> str | None:
    """Apply protected-execution denial before any lease permit is consumed."""
    return current_protected_host_path_policy(fence=fence).ordinary_denial(
        path,
        for_write=for_write,
    )


def denial_guidance_for_output(text: str, thread_id: str | None = None, cwd: Path | None = None) -> str | None:
    """Explain a sandbox refusal found in ``text`` against the live policy."""
    return current_protected_host_path_policy(thread_id=thread_id, shell_instruction_denies=True).denial_guidance_for_output(text, cwd)


def denial_guidance_prefix(text: str, thread_id: str | None = None, cwd: Path | None = None) -> str:
    """Return that explanation as a block ready to prepend, or empty."""
    guidance = denial_guidance_for_output(text, thread_id, cwd)
    return f"{guidance}\n" if guidance else ""
