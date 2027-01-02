"""Where a confined Claude Code child runs and what it may read.

A ``untrusted`` child runs in its own empty working directory and reads only
read dirs its parent could already read, through CORSIA's confined read
tools; the tool boundary checks every call against the thread row's read dirs.
It holds no credential. Every launch reads its read dirs from that row; a live
process keeps only the mode and working directory it was launched with.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from subagents.cc_invocation import CONFINEMENT_NONE, UNCONFINED, LaunchConfinement


class ConfinementRefused(ValueError):
    """A confined launch cannot be given the reads or record it needs."""


def untrusted_working_dir(thread_id: str, project_id: str | None, db) -> str:
    """Create and return the child's own empty ``confined`` directory.

    It sits in the child's thread root, which is inside the workspace, so the
    cold-start cwd rule (``registered_cwd_or_default``) keeps it rather than
    swapping in the project root.
    """
    from core.workspace_layout import resolve_thread_root
    from subagents.cc_runtime_helpers import _main_working_dir

    path = resolve_thread_root(_main_working_dir(project_id, db), thread_id) / "confined"
    if path.is_symlink():
        raise ConfinementRefused(f"confined working directory is a symlink: {path}")
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


def require_readable_dirs(paths: list[str], workspace: str | None, thread_id: str | None = None) -> tuple[str, ...]:
    """Resolve each path under the launched thread's read checks, or refuse one by name.

    These are the checks every filesystem tool applies to the thread: the
    protected host-path denial, then the workspace and repository scope.
    """
    from tools.filesystem_gate import resolve_path

    base = Path(workspace) if workspace else None
    resolved: list[str] = []
    for raw in paths:
        if not isinstance(raw, str) or not raw.strip():
            raise ConfinementRefused("read_paths entries must be non-empty paths")
        try:
            path = resolve_path(raw, base, for_write=False, thread_id=thread_id)
        except PermissionError as error:
            raise ConfinementRefused(f"read path {raw} refused: {error}") from error
        if not path.is_dir():
            raise ConfinementRefused(f"read path {raw} refused: not a directory")
        resolved.append(str(path))
    return tuple(dict.fromkeys(resolved))


async def readable_dirs_or_refusal(
    parent_thread_id: str, read_paths: list[str], working_dir: str,
) -> tuple[str, ...] | str:
    """``read_paths`` checked as the parent's reads from ``working_dir``, or the refusal an agent reads."""
    try:
        return await asyncio.to_thread(require_readable_dirs, read_paths, working_dir, thread_id=parent_thread_id)
    except ConfinementRefused as e:
        return f"Error: {e}"


def drop_untrusted_credentials(env: dict[str, str]) -> None:
    """Remove every credential an untrusted child could use (design §8.1, "No tokens").

    The rule is the one agent shells use, so a name added later is covered too.
    """
    from tools.shell_environment import is_credential_env_name

    for name in [name for name in env if is_credential_env_name(name)]:
        del env[name]


def launch_confinement(thread_id: str, live, db) -> LaunchConfinement:
    """The one confinement read for a launch, made at its start.

    The read dirs always come from the thread's row (``infra.thread_confinement``),
    the one copy the tool boundary enforces. A live process keeps the mode and
    working directory it was launched with; otherwise the row decides those too,
    including for a worker made confined on another harness.
    """
    from infra.thread_confinement import ConfinementRecordDamaged, read_dirs
    from subagents.cc_invocation import CONFINEMENT_UNTRUSTED

    launched = None
    invocation = getattr(getattr(live, "session", None), "invocation", None)
    if callable(invocation):
        launched = invocation()
        if launched.confinement == CONFINEMENT_NONE:
            return UNCONFINED

    owned = db is None
    if owned:
        from infra.database import get_db

        db = get_db()
    try:
        try:
            dirs = read_dirs(thread_id, db)
        except ConfinementRecordDamaged as error:
            raise ConfinementRefused(str(error)) from error
        if launched is not None:
            if dirs is None:
                raise ConfinementRefused("confined Claude Code child has no read dirs on its thread")
            return LaunchConfinement(launched.confinement, dirs, launched.working_dir)
        if dirs is None:
            return UNCONFINED
        project_id = db.execute("SELECT project_id FROM threads WHERE id=?", (thread_id,)).fetchone()[0]
        return LaunchConfinement(CONFINEMENT_UNTRUSTED, dirs, untrusted_working_dir(thread_id, project_id, db))
    finally:
        if owned:
            db.close()


def launch_tools(working_dir: str | None, confined: bool) -> tuple[object, tuple]:
    """The CORSIA tool registry and definitions a launch installs and budgets.

    A confined launch builds the same registry as any other and is advertised
    only its confined read tools; the boundary still refuses every other call
    and every path outside its read roots when the call arrives.
    """
    from subagents.harness_tool_bridge import build_tool_registry, dynamic_tool_definitions

    registry = build_tool_registry(working_dir)
    return registry, dynamic_tool_definitions(registry, confined)
