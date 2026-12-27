"""Permanent shell and local-MCP boundaries shared by protected and leased profiles."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
import sys

from host_access.browser_ports import sandbox_rules, socket_roots
from infra.api_token_file import api_token_file, api_token_folder
from tools.host_path_resolution import canonical
from tools.protected_path_rules import ancestor_pins


#: Places whose entries are numbers, not file names. File tools take a file by its name.
NUMBERED_PLACES = (Path("/dev/fd"), Path("/.vol"))


def closed_roots() -> tuple[Path, ...]:
    """The folders no agent file tool reads, a reviewed one included, wherever a search starts."""
    from infra.config import STATE_ROOT

    roots = (STATE_ROOT, *stored_credential_roots(STATE_ROOT, Path.home()), *socket_roots())
    return (*roots, *NUMBERED_PLACES) if sys.platform == "darwin" else roots


def stored_credential_roots(state_root: Path, home: Path) -> tuple[Path, ...]:
    """The key store, the saved browser profile and the API token folder.

    The token folder is a credential root at a fixed place under ``home``.
    """
    return (state_root / "keys", state_root / "browser-profile", canonical(api_token_folder(home)))


def skip_credential_roots(root: Path, skip_directory: Callable[[Path], bool]) -> Callable[[Path], bool]:
    """Extend ``skip_directory`` to refuse the live credential roots beneath ``root``; fails closed."""
    from infra.config import STATE_ROOT

    base = canonical(root)
    pruned = {
        canonical(path).relative_to(base)
        for path in stored_credential_roots(canonical(STATE_ROOT), canonical(Path.home()))
        if canonical(path).is_relative_to(base) and canonical(path) != base
    }
    return lambda relative: relative in pruned or skip_directory(relative)


def credential_ancestor_pins(credential_roots: Iterable[Path], home: Path) -> tuple[Path, ...]:
    """Every folder above a credential root: a lease may write anywhere, so all stay in place.

    The token folder's ancestors are pinned both as resolved and as the CLIs
    write them, so a linked ``.corsia`` or token folder keeps its target.
    """
    roots = tuple(credential_roots)
    pins = ancestor_pins((*roots, api_token_file(home)), (Path("/"),), (Path("/"),))
    return tuple(path for path in pins if path not in roots)


def hard_floor_rules(credential_roots: Iterable[Path], home: Path, sandbox_text: Callable[[Path], str]) -> str:
    """Render the path policy's credential inventory with the managed browser boundary."""
    roots = tuple(credential_roots)
    paths = [f'(deny file-read* file-write* (subpath "{sandbox_text(path)}"))' for path in roots]
    pins = [f'(deny file-write* (literal "{sandbox_text(path)}"))' for path in credential_ancestor_pins(roots, home)]
    return "\n".join([*paths, *pins, sandbox_rules()])


#: A command can manage its own subprocesses, but cannot inspect or control the
#: backend or another thread's jail. Seatbelt's ``process-info*`` does not
#: mediate every route to another process: ``sysctl`` with ``KERN_PROCARGS2``
#: answers any pid's own argv plus environment. A ``sysctl-read`` filter takes a
#: name, not a target, so this refuses every pid, the caller's own children too.
#: On macOS 15 exact-name rules let a MIB read through; this prefix stops it.
PROCESS_INSPECTION_RULES = "\n".join(
    (
        "(deny process-info*)",
        "(deny signal)",
        "(deny mach-priv-task-port)",
        "(allow process-info* (target same-sandbox))",
        "(allow signal (target same-sandbox))",
        "(allow mach-priv-task-port (target same-sandbox))",
        '(deny sysctl-read (sysctl-name-prefix "kern.procargs"))',
    )
)
