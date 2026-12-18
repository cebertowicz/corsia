"""Flag blocking database, file, subprocess and process-scan work on the event loop.

An `async def` runs on the loop that serves every request. A synchronous
database read, a filesystem walk, a `subprocess` call or a `psutil` scan inside
it stops all of them for as long it takes — the class behind #4014, #4064,
#3984 and #3698. The fix is the one this repository already uses everywhere
else: hand the work to a worker with `asyncio.to_thread`, or to the database
helpers `run_in_db`/`run_bulk`/`run_off_db`.

Work handed to an off-loader runs off the loop; its arguments do not, because
they are evaluated before the hand-off. `asyncio.to_thread(heavy())` and
`asyncio.to_thread(read, open(path))` both stop the loop first.

Not followed: a call on a receiver other than `get_db()` in the same function or
`self`/`cls`; a nested definition's body; a decorator or an argument default,
which run when the module is imported. A plain `def` the loop calls is followed
through any number of further definitions, to a fixed point.

Resolution is by scope, not by name: a bare name is a def of this module or one
nested in the scope the call sits in, and `self.x` is that class's own method.
Calls that block the loop today are listed per (file, qualified scope, call) in
`allow_calls` beside this rule's `allow_files` in `default-config.toml`.
"""

from __future__ import annotations

import ast
from pathlib import PurePosixPath
from typing import Iterable

from ..config import rule_settings
from ..findings import Finding
from ._base import Rule, RuleContext

_RULE_ID = "blocking-work-in-async"

#: The off-ramps this repository already uses. The work a call hands to one of
#: these runs off the loop, but the callee expression and the arguments are still
#: evaluated on the loop first, so they are judged here.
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

    A nested `def`, lambda or class has its own scope, and a decorator or an
    argument default runs when the module is imported: none is part of this body.
    A call handed to an off-loader does run off the loop, but its callee and its
    arguments are evaluated on the loop first, so both are part of it.
    """
    own: list[ast.AST] = []

    def elsewhere(child: ast.AST) -> bool:
        """True when `child` belongs to a scope or a moment that is not this body."""
        if isinstance(child, _NESTED_SCOPES) or isinstance(child, ast.arguments):
            return True
        return (
            isinstance(root, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any(child is deco for deco in root.decorator_list)
        )

    def emit_argument(argument: ast.AST) -> None:
        """An argument runs on the loop, unless it only *defines* something.

        `to_thread(f())` runs `f()` here. `to_thread(lambda: f())` evaluates to a
        lambda object whose body runs in the worker, so that body is not this one.
        """
        own.append(argument)
        if isinstance(argument, _NESTED_SCOPES):
            return
        for child in ast.iter_child_nodes(argument):
            if not elsewhere(child):
                emit(child)

    def emit(node: ast.AST) -> None:
        own.append(node)
        if isinstance(node, ast.Call) and _is_offloader(node):
            emit(node.func)
            for argument in node.args:
                emit_argument(argument)
            for keyword in node.keywords:
                emit_argument(keyword.value)
            return
        for child in ast.iter_child_nodes(node):
            if not elsewhere(child):
                emit(child)

    for child in ast.iter_child_nodes(root):
        if not elsewhere(child):
            emit(child)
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


_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)

#: What `self` and `cls` mean: the class the call sits in, and nothing else.
_CLASS_RECEIVERS = frozenset({"self", "cls"})


def _scopes(tree: ast.AST) -> dict[int, tuple[tuple[str, ...], str]]:
    """Each definition's scope path and the class it sits in, keyed by `id(node)`.

    The path is what makes `self.close` in one class unable to reach another
    class's `close`: `("Owner", "close")` is `Owner.close`, and
    `("_start_warm_owner", "_admission_check")` is a def nested inside that
    function. The class is the empty string outside one.
    """
    scopes: dict[int, tuple[tuple[str, ...], str]] = {}

    def visit(node: ast.AST, path: tuple[str, ...], owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            child_path, child_owner = path, owner
            if isinstance(child, ast.ClassDef):
                child_path, child_owner = path + (child.name,), child.name
            elif isinstance(child, _SCOPE_NODES):
                child_path = path + (child.name,)
            scopes[id(child)] = (child_path, child_owner)
            visit(child, child_path, child_owner)

    visit(tree, (), "")
    return scopes


def _call_keys(func: ast.expr, path: tuple[str, ...], owner: str) -> tuple[str, ...]:
    """The definitions a call could mean here, innermost scope first.

    A bare name is a def of this module, or one nested in the scope the call is
    in — never a method, which needs a receiver. `self.x` and `cls.x` are that
    class's own method and nothing else. Any other receiver — `db.commit`,
    `router.delete`, `svc.run` — belongs to some other object, so a same-named
    def here is not what runs.
    """
    if isinstance(func, ast.Name):
        return (".".join(path + (func.id,)), func.id)
    if (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id in _CLASS_RECEIVERS
        and owner
    ):
        return (f"{owner}.{func.attr}",)
    return ()


def _callee_keys(defs: list[ast.FunctionDef], scopes: dict[int, tuple[tuple[str, ...], str]]) -> set[str]:
    """The keys each of these definitions calls in its own body."""
    keys: set[str] = set()
    for node in defs:
        path, owner = scopes[id(node)]
        for call in _loop_calls(node):
            keys.update(_call_keys(call.func, path, owner))
    return keys


def _definitions(
    tree: ast.AST, scopes: dict[int, tuple[tuple[str, ...], str]],
) -> dict[str, str]:
    """Map each definition's scope path to the blocking work running through it.

    Directly, and through any number of further definitions of this module, to a
    fixed point: the loop calls the outer name, and what stops it is whatever the
    innermost one does. #3698's shape is exactly that chain.

    A path defined by both a plain `def` and an `async def` is left out, and so is
    one whose plain `def`s do two different kinds of blocking work: the call site
    cannot be told which runs. Two that agree resolve to that kind, and a `def`
    doing no blocking work does not cancel one that does — the path resolves to
    the blocking kind and is flagged, erring toward a false alarm over a miss.
    """
    async_paths = {
        ".".join(scopes[id(node)][0])
        for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef)
    }
    bodies: dict[str, list[ast.FunctionDef]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            bodies.setdefault(".".join(scopes[id(node)][0]), []).append(node)

    direct: dict[str, str] = {}
    calls: dict[str, set[str]] = {}
    for path, defs in bodies.items():
        if path in async_paths:
            continue
        kinds: set[str] = set()
        for node in defs:
            kind = _body_blocking(node, _connection_names(node))
            if kind is not None:
                kinds.add(kind)
        if len(kinds) > 1:
            continue
        if kinds:
            direct[path] = kinds.pop()
        calls[path] = _callee_keys(defs, scopes)

    resolved = dict(direct)
    changed = True
    while changed:
        changed = False
        for path in bodies:
            if path in resolved:
                continue
            for callee in sorted(calls.get(path, ())):
                if callee != path and callee in resolved:
                    resolved[path] = resolved[callee]
                    changed = True
                    break
    return resolved


def _resolve_call(
    func: ast.expr, path: tuple[str, ...], owner: str,
    resolved: dict[str, str],
) -> str | None:
    """The blocking work this call reaches, or None when nothing here does."""
    for key in _call_keys(func, path, owner):
        if key in resolved:
            return resolved[key]
    return None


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
    settings = rule_settings(ctx.config, _RULE_ID)
    if ctx.file_path in (settings.get("allow_files") or []):
        return
    allow_calls = {tuple(entry) for entry in (settings.get("allow_calls") or [])}
    scopes = _scopes(ctx.ast_tree)
    resolved = _definitions(ctx.ast_tree, scopes)
    for node in ast.walk(ctx.ast_tree):
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        path, owner = scopes[id(node)]
        connections = _connection_names(node)
        for call in _loop_calls(node):
            kind = _blocking_kind(call, connections)
            if kind is None:
                kind = _resolve_call(call.func, path, owner, resolved)
                if kind is None:
                    continue
                message = (
                    f"Async code calls `{_plain_name(call.func)}`, whose body runs "
                    f"{kind} on the event loop. Await it in a worker thread instead."
                )
            else:
                message = f"Async code runs {kind} directly on the event loop."
            if (ctx.file_path, ".".join(path), ast.unparse(call.func)) in allow_calls:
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
        "and `open()`. A call to a definition of this module that does one of these "
        "is flagged too, followed through any length of chain."
    ),
    false_positive_examples=[
        "Boot-time work that runs before the loop serves anyone: harness exempted "
        "per file, and each product call listed per (file, scope, call), in "
        "default-config.toml with its reason.",
        "Work inside a nested `def` or lambda: its body runs when it is called, not "
        "when it is defined, so this rule does not read it.",
        "A connection whose name is not bound to `get_db()` in the same function "
        "(a parameter, a helper's return): the statement calls on it are missed.",
        "A call on a receiver that is neither `self` nor `cls`: only a def of this "
        "module, or one nested in the scope the call sits in, is followed.",
    ],
    fix_hint=(
        "Hand the work to a worker: `await asyncio.to_thread(...)`, or the "
        "`run_in_db`/`run_bulk`/`run_off_db` helpers for database work."
    ),
    check=_check,
    calibration_note=(
        "Lexical, direct calls, with same-module chains followed to a fixed point "
        "and resolution by scope rather than by name. Calibrated against the "
        "pre-fix code of #4014, #4064, #3984 and #3698 and against current dev."
    ),
)