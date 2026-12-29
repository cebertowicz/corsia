"""Direct-exec Safehouse launch construction for confined child applications."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import os
from pathlib import Path

from infra.platform_paths import APP_FOLDER, LEGACY_FOLDER, SOURCE_STATE_DIRECTORY, STATE_DIRECTORY
from tools.host_path_resolution import canonical, is_missing, links_followed
from tools.host_sandbox_floor import PROCESS_INSPECTION_RULES
from tools.private_runtime_files import MCP_ENVELOPE_DIR, private_runtime_dir
from tools.protected_path_rules import ancestor_pins
from tools.sandbox_git import sandbox_any_case

# CORSIA's own folders outside the live state folder. Held equal to start_fresh.rs,
# adoption.rs, state_move.rs, unfinished_setup.rs and scripts/corsia-backup-db by a test.
START_FRESH_FOLDER = "CORSIA backups"
ADOPTED_FOLDER = "adopted"
EARLIER_APP_FOLDER = "earlier-app-folder"
DISCARDED_STATE_FOLDER = "state.discarded"
DATABASE_BACKUPS_FOLDER = "backups/corsia"


def direct_safehouse_argv(
    command: str,
    args: list[str],
    cwd: str | Path,
    append_profile: str | Path,
    *,
    env_pass_names: set[str],
    executable: Callable[[], Path],
) -> list[str]:
    """Build an allow-by-default direct-exec launch with an appended profile."""
    if not command or any(not isinstance(arg, str) for arg in args):
        raise ValueError("Safehouse direct exec requires a command and string arguments")
    canonical_cwd = Path(cwd).expanduser().resolve(strict=False)
    canonical_profile = Path(append_profile).expanduser().resolve(strict=False)
    return [
        str(executable()),
        f"--workdir={canonical_cwd}",
        "--trust-workdir-config=false",
        "--allow-workdir-config-writes",
        f"--append-profile={canonical_profile}",
        f"--env-pass={','.join(sorted(env_pass_names))}",
        "--",
        command,
        *args,
    ]


def mcp_envelope_dir(state_root: Path) -> Path:
    """Return the state-owned, agent-denied directory for MCP profiles."""
    return private_runtime_dir(MCP_ENVELOPE_DIR, state_root)


_NO_PROCTITLE_SHIM = """const descriptor = Object.getOwnPropertyDescriptor(process, 'title');
if (!descriptor?.configurable) {
  throw new Error('CORSIA MCP preload cannot safely disable process.title');
}
const get = typeof descriptor.get === 'function' ? descriptor.get : () => descriptor.value;
Object.defineProperty(process, 'title', {get, set(){}, configurable:true});
"""


def write_no_proctitle_shim(cache_dir: Path) -> Path:
    """Write the app-local Node preload before a Safehouse launch."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    shim_path = cache_dir / "no-proctitle.cjs"
    shim_path.write_text(_NO_PROCTITLE_SHIM, encoding="utf-8")
    return shim_path


def _corsia_folder_rules(home: Path) -> list[str]:
    """Close CORSIA's own folders to a local app, as the live state folder is.

    In any letter case, because ``~/backups`` may already be there as ``~/Backups``.
    A folder above them may be the person's own to fill, so only making, moving or deleting it
    is refused. A link already on the way to one is kept as it is too.
    A missing ``~/backups`` is the person's to have, so an app may make it, as a folder only.

    The rules cover each folder where it is when the app starts. Where a later backup lands is
    decided by ``scripts/corsia-backup-db`` when it runs, not here.
    """
    support = home / "Library" / "Application Support"
    written = (
        home / START_FRESH_FOLDER,
        home / DATABASE_BACKUPS_FOLDER,
        support / APP_FOLDER / SOURCE_STATE_DIRECTORY,
        support / APP_FOLDER / ADOPTED_FOLDER,
        support / APP_FOLDER / EARLIER_APP_FOLDER,
        support / APP_FOLDER / DISCARDED_STATE_FOLDER,
        support / LEGACY_FOLDER / STATE_DIRECTORY,
    )
    folders = tuple(canonical(path) for path in written)
    links = frozenset().union(*(links_followed(path) for path in written))
    kept = {*links, *ancestor_pins((*folders, *links), (Path("/"),), (Path("/"),))}
    backups = canonical((home / DATABASE_BACKUPS_FOLDER).parent)
    may_be_made = {backups} if backups in kept and is_missing(backups) else set()

    def named(path: Path) -> str:
        return f'(regex #"^{sandbox_any_case(path)}$")'

    return [
        *(f'(deny file-read* file-write* (regex #"^{sandbox_any_case(path)}(/|$)"))' for path in folders),
        *(f"(deny file-write-create file-write-unlink {named(path)})" for path in sorted(kept - may_be_made)),
        *(rule for path in may_be_made for rule in (
            f"(deny file-write-unlink {named(path)})",
            f"(deny file-write-create (require-all (require-not (vnode-type DIRECTORY)) {named(path)}))",
        )),
    ]


def mcp_private_state_profile(
    profile_path: Path,
    safehouse_path: Path,
    state_root: Path,
    cache_dir: Path,
) -> str:
    """Render the allow-default profile from the shared protected-path inventory."""
    # Temporary floor block until a reviewed host-access path for MCP exists (#154).
    from tools.host_path_policy import current_protected_host_path_policy
    from tools.project_fence import fence_for_local_mcp

    # A server has no caller: every Local only project is fenced and no ordinary one.
    policy = replace(
        current_protected_host_path_policy(generated_profile=profile_path, safehouse_paths=(safehouse_path,)),
        fence=fence_for_local_mcp(),
    )

    def sbpl_path(path: Path) -> str:
        return str(path).replace("\\", "\\\\").replace('"', '\\"')

    lexical_state_root = Path(os.path.abspath(str(state_root.expanduser())))
    denied_roots = tuple(dict.fromkeys((lexical_state_root, policy.state_root, *policy.private_roots)))
    # Local apps execute this cache but can never replace its verified runtime
    # siblings or parent. Reopen only the launched app's private cache directory.
    # The last matching rule wins, so this grant comes before every private folder's
    # refusal: a link that makes the two overlap closes the cache, never the reverse.
    from tools.managed_runtime import application_cache_root

    path_rules = [
        f'(deny file-write* (subpath "{sbpl_path(application_cache_root())}"))',
        f'(allow file-write* (subpath "{sbpl_path(cache_dir)}"))',
        *(f'(deny file-read* file-write* (subpath "{sbpl_path(path)}"))' for path in denied_roots),
        *_corsia_folder_rules(Path.home()),
        policy.hard_floor_sandbox_rules(),
    ]
    if policy.generated_profile is not None:
        path_rules.append(
            f'(deny file-read* file-write* (literal "{sbpl_path(policy.generated_profile)}"))'
        )
    path_rules.extend(
        f'(deny file-write* process-exec (literal "{sbpl_path(path)}"))'
        for path in policy.safehouse_paths
    )
    return "\n".join(
        [
            "(allow default)",
            ";; Temporary MCP private-state floor block; remove after #154.",
            *path_rules,
            PROCESS_INSPECTION_RULES,
        ]
    ) + "\n"
