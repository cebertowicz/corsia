"""Measure per-function cyclomatic complexity for the complexity ratchet.

This is the measurement half of the ratchet; ``complexity_limits.py`` is the
command that checks the tree against the committed baseline. Path
classification (what the ratchet governs, what counts as a test) is owned by
``size_limit_scan`` and imported from there, never restated.

Function keys are built by the SAME ``ast`` walk and naming scheme as
``size_limit_scan.python_functions`` (``path::Class.method``, nested functions
under their enclosing function's name, a repeated name in the same scope as
``name#2`` in source order), so one function has one identity across both
ratchets.

Complexity is radon's cyclomatic complexity -- the measure the code-health
audits report. Each function is measured by visiting its own ``FunctionDef``
node with a fresh ``radon.visitors.ComplexityVisitor(off=False)``, which is
the same code path ``cc_visit`` uses per function (verified: identical
numbers on every block the two share). The per-node path is the only one that
covers every function shape: ``cc_visit`` silently drops the methods of
classes nested inside function bodies, and a ratchet that cannot see a
function cannot ratchet it. ``scripts/tests/test_complexity_limits.py`` pins
the equivalence to ``cc_visit`` so a future radon bump that diverges fails
loudly instead of quietly changing the numbers.
"""

from __future__ import annotations

import ast
import pathlib
from collections import Counter

from radon.visitors import ComplexityVisitor

# Imported as a module, like size_limit_scan.measure calls it, so the tests'
# stub of Git tracking (monkeypatching size_limit_scan.tracked_paths) reaches
# this call too -- a `from ... import` binding would silently escape the stub.
import size_limit_scan

# The code-health standard: radon grades D-F start at complexity 21, so a
# function OVER 20 needs a baseline entry. Matches the audits' D-F count.
STANDARD = 20


def _node_complexity(node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    """Return radon's cyclomatic complexity of one function's own body.

    A function node always yields exactly one block: nested functions hang
    off the block's ``closures`` and are measured as their own keys, exactly
    as ``size_limit_scan``'s walk yields them.
    """
    visitor = ComplexityVisitor(off=False)
    visitor.visit(node)
    assert len(visitor.functions) == 1, (
        f"radon returned {len(visitor.functions)} blocks for the node at "
        f"line {node.lineno}, expected exactly 1"
    )
    return visitor.functions[0].complexity


def function_complexities(
    relative: str, text: str
) -> tuple[dict[str, int], str | None]:
    """Return {key: complexity} for one file, or an explicit parse failure.

    Malformed source is a gate failure, not a silent skip: an unparseable
    file contributes no keys, so without the error its baseline entries
    would look deleted and the printed remediation would discard real debt.
    """
    try:
        tree = ast.parse(text, filename=relative)
    except SyntaxError as exc:
        return {}, f"{relative}: Python syntax error: {exc.msg}"

    values: dict[str, int] = {}
    seen: Counter[str] = Counter()

    def walk(node: ast.AST, scope: list[str]) -> None:
        """Record under stable lexical scope, exactly as python_functions does."""
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                walk(child, [*scope, child.name])
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                base = ".".join([*scope, child.name])
                seen[base] += 1
                key = base if seen[base] == 1 else f"{base}#{seen[base]}"
                values[f"{relative}::{key}"] = _node_complexity(child)
                walk(child, [*scope, child.name])
            else:
                walk(child, scope)

    walk(tree, [])
    return values, None


def measure(
    root: pathlib.Path,
) -> tuple[dict[str, int], list[str], list[tuple[str, str]], set[str]]:
    """Return (complexities, unreadable paths, parse failures, measured files).

    Mirrors ``size_limit_scan.measure``: a file that cannot be read or parsed
    is reported, never silently dropped, and ``measured_files`` lets the
    caller tell "this function is gone" apart from "this file could not be
    measured right now".
    """
    complexities: dict[str, int] = {}
    unreadable: list[str] = []
    parse_errors: list[tuple[str, str]] = []
    measured: set[str] = set()
    for relative in size_limit_scan.tracked_paths(root):
        if not relative.endswith(".py") or not size_limit_scan.is_source(relative):
            continue
        path = root / relative
        if not path.exists():
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            unreadable.append(relative)
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            unreadable.append(relative)
            continue
        measured.add(relative)
        found, error = function_complexities(relative, text)
        complexities.update(found)
        if error:
            parse_errors.append((relative, error))
    return complexities, sorted(unreadable), sorted(parse_errors), measured
