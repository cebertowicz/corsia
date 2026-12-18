"""Flag blocking database, file, subprocess and process-scan work on the event loop.

An `async def` runs on the loop that serves every request. A synchronous
database read, a filesystem walk, a `subprocess` call or a `psutil` scan inside
it stops all of them for as long it takes — the class behind #4014, #4064,
#3984 and #3698. The fix is the one this repository already uses everywhere
else: hand the work to a worker with `asyncio.to_thread`, or to the database
helpers `run_in_db`/`run_bulk`/`run_off_db`.

What is not followed: a call on a receiver other than `get_db()` in the same
function or `self`; a nested definition's body; a decorator, which runs when the
module is imported. A plain `def` the loop calls is followed through any number
of further plain `def`s, to a fixed point.
"""

from __future__ import annotations

import ast
from pathlib import PurePosixPath
from typing import Iterable

from ..config import rule_settings
from ..findings import Finding
from ._base import Rule, RuleContext

_RULE_ID = "blocking-work-in-async"

#: The off-ramps this repository already uses. A call handed to one of these
#: runs off the loop, so nothing inside it is judged here.
_OFFLOADERS = frozenset({
    "to_thread",          # asyncio.to_thread
    "run_in_executor",    # loop.run_in_executor
    "run_sync",           # anyio.to_thread.run_sync
    "sync_to_async",      # asgiref.sync.sync_to_async
    "run_in_db",
    "run_bulk",
    "run_off_db",
})

#: Statement methods that read or write through a database connection.
_CURSOR_METHODS = frozenset({
    "execute", "executemany", "executescript", "fetchone", "fetchall", "fetchmany",
})

_OS_BLOCKING = frozenset({"walk", "scandir", "listdir", "replace"})
_CONNECTION_CALLS = frozenset({"get_db", "write_transaction"})

#: Every product call that blocks the loop today, one entry per (file, function,
#: call). An entry exempts that one call in that one function and nothing else: a
#: new call anywhere else in the file, or a new kind of call in the same function,
#: is still flagged. Each entry is debt, not approval — move the call to a worker,
#: then delete its entry, and this list may only shrink. The five harness files
#: stay in `allow_files` instead: they run a script or an eval, not a request.
#: One limit, stated here rather than hidden: a second call of a callee already
#: listed for that function is not flagged, so `restart_webhooks.replay_held_webhooks`
#: may call `_settle` twice but not a third time under a different name.
_EXCEPTIONS: frozenset[tuple[str, str, str]] = frozenset({
    # Route handlers that read state inline, before the off-ramp they reach next.
    ("backend/api/browser.py", "open_url", "_owned_thread"),  # thread ownership
    ("backend/api/browser.py", "attach_files", "_owned_thread"),
    ("backend/api/connected_apps.py", "approve_server", "_db"),  # audit actor
    ("backend/api/connected_apps.py", "decline_server", "_db"),
    ("backend/api/discovered_models.py", "list_all_models_for_settings", "_settings_inventory"),
    ("backend/api/settings_restart.py", "_launch_settings_restart", "open"),  # pid file
    ("backend/api/thread_cache_warm.py", "_prove_warm_target", "get_db"),  # admission
    ("backend/api/thread_cache_warm.py", "_start_warm_owner", "_admission_check"),
    ("backend/api/thread_cache_warm.py", "warm_session_cache", "_load_warm_target"),
    ("backend/api/thread_runtime.py", "active_turn_state", "get_db"),
    ("backend/api/uploads.py", "upload_file", "_thread_upload_root"),
    ("backend/api/uploads.py", "serve_upload", "_canonical_upload_path"),
    ("backend/ws/browser_stream.py", "browser_stream_endpoint", "_user_owns_thread"),
    # Restart and recovery: replay, claim, dead-letter and settle each take a write.
    ("backend/automation/restart_webhooks.py", "replay_held_webhooks", "_replay_candidates"),
    ("backend/automation/restart_webhooks.py", "replay_held_webhooks", "_claim"),
    ("backend/automation/restart_webhooks.py", "replay_held_webhooks", "_dead_letter"),
    ("backend/automation/restart_webhooks.py", "replay_held_webhooks", "_settle"),
    ("backend/automation/continuation/recovery.py", "recover_dispatched", "get_db"),
    ("backend/automation/continuation/recovery.py", "startup_recover", "get_db"),
    # Reads and snapshot writes reached from the loop while settling a turn.
    ("backend/core/attachment_notes.py", "member_notes_async", "member_notes"),
    ("backend/core/fork_cc.py", "capture_or_refusal", "_registered_identity"),
    ("backend/core/fork_cc.py", "_invoke_fork", "_snapshot"),
    ("backend/thread/runtime_boundary.py", "quiesce_exact_turn_owner", "get_db"),
    ("backend/thread/runtime_boundary.py", "quiesce_exact_turn_owner", "db.execute"),
    ("backend/tools/tool_results.py", "execute", "get_db"),
    ("backend/infra/thread_execution.py", "_request_active_boundary", "get_db"),
    ("backend/infra/thread_execution.py", "_request_active_boundary", "connection.execute"),
    ("backend/subagents/cc_feed_transition.py", "replace_if_required", "_replacement_reason"),
    ("backend/tools/delegation.py", "execute", "_require_context"),  # both tool methods
    # Browser lifecycle removes temporary profiles and folders inline.
    ("backend/host_access/browser_chrome.py", "launch", "shutil.rmtree"),
    ("backend/host_access/browser_chrome.py", "close", "shutil.rmtree"),
    ("backend/host_access/browser_download.py", "install", "_failed_attempt"),
    ("backend/host_access/browser_download.py", "install", "cached_chrome"),
    ("backend/host_access/browser_file_chooser.py", "attach", "shutil.rmtree"),
    # Process and host identity: one lookup per check, not an enumeration.
    ("backend/host_access/processes.py", "_terminate_owned_marker_processes", "self._signal_owned_marker_process"),
    ("backend/host_access/processes.py", "_signal_owned_group", "self._assert_group_binding"),
    ("backend/subagents/codex_process.py", "wait", "self._alive"),  # 20 ms liveness poll
    ("backend/infra/host_resources.py", "get_host_resources", "psutil.virtual_memory"),
    ("backend/infra/host_resources.py", "check_can_load", "model_room_bytes"),
    # Subagent spawn, resume and settlement each open their own connection.
    ("backend/subagents/cc_spawn.py", "_deliver_initial_task", "get_db"),
    ("backend/subagents/cc_spawn.py", "spawn", "get_db"),
    ("backend/subagents/cc_runtime_resume.py", "start_cc_for_row", "get_db"),
    ("backend/subagents/cc_event_tool_settlement.py", "settle_committed_tool_result", "get_db"),
    ("backend/subagents/codex_runtime.py", "_finish_failed_app_server_spawn", "_retire_registered_thread_artifacts"),
    ("backend/subagents/codex_runtime.py", "_hard_preempt_live_turn", "_retire_registered_thread_artifacts"),
})


def _plain_name(func: ast.expr) -> str | None:
    """The bare or dotted name of a call's callee, or None when computed."""
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        base = _plain_name(func.value)
        return f"{base}.{func.attr}" if base else None
    return None


def _is_offloader(node: ast.Call) -> bool:
    """True when the call hands its work to a worker thread or the DB helpers."""
    return isinstance(node.func, ast.Attribute) and node.func.attr in _OFFLOADERS


_NESTED_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _own_body(root: ast.AST) -> list[ast.AST]:
    """Every node in `root`'s own body.

    A nested `def`, lambda or class has its own scope, a call handed to an
    off-loader runs off the loop, and a decorator runs when the module is
    imported: none of them is part of `root`'s body.
    """
    own: list[ast.AST] = []

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _NESTED_SCOPES):
                continue
            if (
                isinstance(root, (ast.FunctionDef, ast.AsyncFunctionDef))
                and any(child is deco for deco in root.decorator_list)
            ):
                continue
            own.append(child)
            if isinstance(child, ast.Call) and _is_offloader(child):
                visit(child.func)
                continue
            visit(child)

    visit(root)
    return own


def _connection_names(func: ast.AST) -> set[str]:
    """Names this function binds straight from `get_db()`."""
    names: set[str] = set()
    for node in _own_body(func):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or not isinstance(node.value, ast.Call):
            continue
        if _plain_name(node.value.func) != "get_db":
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        names.update(t.id for t in targets if isinstance(t, ast.Name))
    return names


def _blocking_kind(node: ast.Call, connections: set[str]) -> str | None:
    """What blocking work `node` is, or None when it is not one of these."""
    func = node.func
    if isinstance(func, ast.Name):
        if func.id in _CONNECTION_CALLS:
            return f"{func.id}()"
        if func.id == "open":
            return "open()"
        return None
    if not isinstance(func, ast.Attribute):
        return None
    attribute = func.attr
    if attribute in _CURSOR_METHODS and isinstance(func.value, ast.Name):
        if func.value.id in connections:
            return f"{func.value.id}.{attribute}()"
        return None
    if not isinstance(func.value, ast.Name):
        return None
    module = func.value.id
    if module == "psutil":
        return f"psutil.{attribute}()"
    if module == "subprocess":
        # `TimeoutExpired` and `CompletedProcess` are built to report a run that
        # already happened; only `Popen` among the capitalised names spawns.
        if attribute[:1].isupper() and attribute != "Popen":
            return None
        return f"subprocess.{attribute}()"
    if module == "os" and attribute in _OS_BLOCKING:
        return f"os.{attribute}()"
    if module == "shutil" and (attribute == "rmtree" or attribute.startswith("copy")):
        return f"shutil.{attribute}()"
    return None


def _lookup_key(func: ast.expr) -> str | None:
    """The name a call could mean here, or None when it cannot be read.

    A bare name is a function of this module. `self.x` is one of this module's
    own methods. Any other receiver — `db.commit`, `router.delete`, `svc.run` —
    belongs to some other object, so a same-named `def` here is not what runs.
    """
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "self":
        return func.attr
    return None


def _callee_names(defs: list[ast.FunctionDef]) -> set[str]:
    """The names each of these definitions calls in its own body."""
    names: set[str] = set()
    for node in defs:
        for call in _loop_calls(node):
            key = _lookup_key(call.func)
            if key:
                names.add(key)
    return names


def _definitions(tree: ast.AST) -> dict[str, str]:
    """Map each plain `def` name to the blocking work running through its body.

    Directly, and through any number of other plain `def`s of this module, to a
    fixed point: the loop calls the outer name, and what stops it is whatever the
    innermost one does. #3698's shape is exactly that chain.

    A name defined by both a plain and an `async def` is left out, and so is one
    that resolves two ways: the call site cannot be told which runs, so guessing
    would flag the wrong one.
    """
    ambiguous: set[str] = {
        node.name for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef)
    }
    bodies: dict[str, list[ast.FunctionDef]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            bodies.setdefault(node.name, []).append(node)

    direct: dict[str, str] = {}
    calls: dict[str, set[str]] = {}
    for name, defs in bodies.items():
        if name in ambiguous:
            continue
        kinds: set[str] = set()
        for node in defs:
            kind = _body_blocking(node, _connection_names(node))
            if kind is not None:
                kinds.add(kind)
        if len(kinds) > 1:
            ambiguous.add(name)
            continue
        if kinds:
            direct[name] = kinds.pop()
        calls[name] = _callee_names(defs)

    resolved = dict(direct)
    changed = True
    while changed:
        changed = False
        for name in bodies:
            if name in resolved or name in ambiguous:
                continue
            for callee in sorted(calls.get(name, ())):
                if callee != name and callee in resolved:
                    resolved[name] = resolved[callee]
                    changed = True
                    break
    return resolved


def _body_blocking(func: ast.AST, connections: set[str]) -> str | None:
    """The first blocking call this function's own body makes, nested defs aside."""
    for node in _own_body(func):
        if isinstance(node, ast.Call):
            kind = _blocking_kind(node, connections)
            if kind:
                return kind
    return None


def _finding(ctx: RuleContext, node: ast.Call, message: str) -> Finding:
    return Finding(
        rule_id=_RULE_ID,
        severity="error",
        file=ctx.file_path,
        line=node.lineno,
        col=node.col_offset + 1,
        snippet=ctx.lines[node.lineno - 1] if 0 < node.lineno <= len(ctx.lines) else "",
        message=message,
        fix_hint=(
            "Move the work off the loop: `await asyncio.to_thread(...)` for plain "
            "synchronous work, or the `run_in_db`/`run_bulk`/`run_off_db` helpers "
            "for database work."
        ),
    )


def _check(ctx: RuleContext) -> Iterable[Finding]:
    if not ctx.is_python or ctx.ast_tree is None:
        return
    if {"tests", "__pycache__"}.intersection(PurePosixPath(ctx.file_path).parts):
        return
    if ctx.file_path in (rule_settings(ctx.config, _RULE_ID).get("allow_files") or []):
        return
    definitions = _definitions(ctx.ast_tree)
    for node in ast.walk(ctx.ast_tree):
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        connections = _connection_names(node)
        for call in _loop_calls(node):
            kind = _blocking_kind(call, connections)
            if kind is None:
                key = _lookup_key(call.func)
                name = _plain_name(call.func)
                reached = definitions.get(key) if key else None
                if reached is None:
                    continue
                kind = reached
                message = (
                    f"Async code calls `{name}`, whose body runs {kind} on the "
                    "event loop. Await it in a worker thread instead."
                )
            else:
                message = f"Async code runs {kind} directly on the event loop."
            if (ctx.file_path, node.name, ast.unparse(call.func)) in _EXCEPTIONS:
                continue
            yield _finding(ctx, call, message)


def _loop_calls(func: ast.AST) -> list[ast.Call]:
    """Calls in `func`'s own body, offloaded, nested and decorator calls aside."""
    return [node for node in _own_body(func) if isinstance(node, ast.Call)]


RULE = Rule(
    id=_RULE_ID,
    severity="error",
    description=(
        "Detects blocking work run directly inside an `async def`: `get_db()`, "
        "statement calls on that connection, `write_transaction()`, `subprocess.*`, "
        "`psutil.*`, `os.walk`/`scandir`/`listdir`/`replace`, `shutil.rmtree`/`copy*` "
        "and `open()`. A call to a same-module plain `def` that does one of these is "
        "flagged too, one level deep."
    ),
    false_positive_examples=[
        "Boot-time work that runs before the loop serves anyone: allowlisted per "
        "file in default-config.toml with its reason.",
        "Work inside a nested `def` or lambda: its body runs when it is called, not "
        "when it is defined, so this rule does not read it.",
        "A connection whose name is not bound to `get_db()` in the same function "
        "(a parameter, a helper's return): the statement calls on it are missed.",
        "Plain `def` helpers reached through an attribute of another object: only a "
        "same-module `def` of that name is followed.",
    ],
    fix_hint=(
        "Hand the work to a worker: `await asyncio.to_thread(...)`, or the "
        "`run_in_db`/`run_bulk`/`run_off_db` helpers for database work."
    ),
    check=_check,
    calibration_note=(
        "Lexical, direct calls one level deep. Calibrated against the pre-fix code "
        "of #4014, #4064, #3984 and #3698 and against current dev."
    ),
)