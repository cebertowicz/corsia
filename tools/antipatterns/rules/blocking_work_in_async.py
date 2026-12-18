"""Flag blocking database, file, subprocess and process-scan work on the event loop.

An `async def` runs on the loop that serves every request. A synchronous
database read, a filesystem walk, a `subprocess` call or a `psutil` scan inside
it stops all of them for as long it takes — the class behind #4014, #4064,
#3984 and #3698. The fix is the one this repository already uses everywhere
else: hand the work to a worker with `asyncio.to_thread`, or to the database
helpers `run_in_db`/`run_bulk`/`run_off_db`.

Direct calls only, one level deep. A call whose receiver is not plainly bound
to `get_db()` in the same function is not followed, a nested definition's body
is not read, and a plain `def` reached from the loop is judged on its own body
only — it does not chain further.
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

    A nested `def`, lambda or class has its own scope, and a call handed to an
    off-loader runs off the loop: neither is read as part of `root`.
    """
    own: list[ast.AST] = []

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _NESTED_SCOPES):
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


def _definitions(tree: ast.AST) -> dict[str, str]:
    """Map each plain `def` name in the module to the blocking work its own body does.

    A name defined by both a plain and an `async def` is left out: the call site
    cannot be told which one runs, so guessing would flag the wrong one.
    """
    blocking: dict[str, str] = {}
    ambiguous: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef):
            ambiguous.add(node.name)
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        connections = _connection_names(node)
        kind = _body_blocking(node, connections)
        if kind is None:
            continue
        if node.name in ambiguous or blocking.get(node.name, kind) != kind:
            ambiguous.add(node.name)
            blocking.pop(node.name, None)
        else:
            blocking[node.name] = kind
    return blocking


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
                name = _plain_name(call.func)
                reached = definitions.get(name.rpartition(".")[2]) if name else None
                if reached is None:
                    continue
                kind = reached
                message = (
                    f"Async code calls `{name}`, whose body runs {kind} on the "
                    "event loop. Await it in a worker thread instead."
                )
            else:
                message = f"Async code runs {kind} directly on the event loop."
            yield _finding(ctx, call, message)


def _loop_calls(func: ast.AsyncFunctionDef) -> list[ast.Call]:
    """Calls in this async function's own body, offloaded and nested scopes aside."""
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