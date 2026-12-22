#!/usr/bin/env python3
"""Fail when a tracked function's complexity grows past its committed limit.

The complexity counterpart of ``file_size_limits.py``, built on its machinery
rather than beside it. ``size_limit_scan`` walks the tracked tree, decides
what is governed, keys each function (``path::Class.method``, nested
functions under their enclosing function's name, repeated names as ``#2``)
and owns the standard (``COMPLEXITY_STANDARD``, EAS24's budget).
``size_limit_baseline`` owns the adopt guard. This file adds the measure --
radon's cyclomatic complexity of one function node -- and its own baseline,
``quality/complexity-limits.json``. It is a separate command so the size
check keeps running without radon installed.

Same freeze-then-tighten shape as the size ratchet: existing entries stay
tolerated at their recorded number, growth fails the check, and a NEW
function over the standard fails immediately. The way through a failure is
to split the function. If the complexity is genuinely needed, record it
deliberately with ``--write --adopt`` and give the reason in the PR. A
shrunk or removed entry fails until ``--write`` lowers or drops it, so a
decomposition cannot leave slack for the complexity to grow back.

Each function is measured by visiting its own node with a fresh
``radon.visitors.ComplexityVisitor(off=False)``, the code path ``cc_visit``
uses per function. ``cc_visit`` itself is not used because it drops the
methods of classes nested inside function bodies, and a ratchet that cannot
see a function cannot ratchet it. ``scripts/tests/test_complexity_limits.py``
pins the two to the same numbers wherever both report a function.

Usage:
    complexity_limits.py                  # check the tree
    complexity_limits.py --write          # lower shrunk entries, drop removed ones
    complexity_limits.py --write --adopt  # also record new or grown entries
"""

from __future__ import annotations

import json
import pathlib
import sys

from radon.visitors import ComplexityVisitor

_SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

# Imported as a module so the tests' stub of Git tracking (monkeypatching
# size_limit_scan.tracked_paths) reaches size_limit_scan.measure.
import size_limit_scan
from file_size_limits import unmeasurable_failures
from size_limit_baseline import report_blind, report_unsafe, resolve_dimension
from size_limit_scan import COMPLEXITY_STANDARD, FunctionNode, owning_file

_ROOT = _SCRIPT_DIR.parent
_LIMITS = _ROOT / "quality" / "complexity-limits.json"

DEFAULT_COMMENT = [
    "Maximum cyclomatic complexity (radon) per function, across every",
    "tracked non-test Python file. The check fails when an entry grows past",
    "its limit, so the complex-function backlog cannot get worse while it is",
    "worked down.",
    f"A function NOT listed here must meet the standard of {COMPLEXITY_STANDARD}",
    "(EAS24: complexity under 15). New code gets no exemption.",
    "The usual way through a failure is to split the function. If the",
    "complexity is genuinely needed, record it with --write --adopt and give",
    "the reason in the PR.",
    "When you shrink an entry, lower the number here in the same change; the",
    "check prints the exact replacement values. Run with --write to record",
    "shrinks and drops; only --write --adopt may raise a ceiling.",
    "Function keys match the size ratchet: path::Class.method, nested",
    "functions under their enclosing function's name, repeated names as #2.",
]

_WAY_THROUGH = (
    "Split the function, or if this complexity is needed, record it with "
    "--write --adopt and give the reason in the PR."
)


def node_complexity(node: FunctionNode) -> int:
    """Return radon's cyclomatic complexity of one function's own body.

    A function node yields exactly one block: nested functions hang off its
    ``closures`` and the shared walk records them under their own keys.
    """
    visitor = ComplexityVisitor(off=False)
    visitor.visit(node)
    assert len(visitor.functions) == 1, (
        f"radon returned {len(visitor.functions)} blocks for the node at "
        f"line {node.lineno}, expected exactly 1"
    )
    return visitor.functions[0].complexity


def measure(
    root: pathlib.Path,
) -> tuple[dict[str, int], set[str], list[str], list[tuple[str, str]]]:
    """Return (complexities, measured Python files, unreadable, parse failures).

    Python only: the size check owns read failures of the other kinds.
    ``measured`` tells "this function is gone" apart from "this file could
    not be measured right now".
    """
    sizes, complexities, unreadable, parse_errors = size_limit_scan.measure(
        root, node_complexity
    )
    return (
        complexities,
        {name for name in sizes if name.endswith(".py")},
        [name for name in unreadable if name.endswith(".py")],
        parse_errors,
    )


def _load(limits_path: pathlib.Path) -> dict[str, int]:
    """Return the committed {key: complexity}, or {} when not yet written."""
    if not limits_path.exists():
        return {}
    data = json.loads(limits_path.read_text(encoding="utf-8"))
    return dict(data.get("limits", {}))


def _check(
    complexities: dict[str, int], limits: dict[str, int]
) -> tuple[list[str], list[str]]:
    """Return (failures, required baseline updates) for the measured tree."""
    failures: list[str] = []
    drops: list[str] = []
    for key, complexity in sorted(complexities.items()):
        limit = int(limits.get(key, COMPLEXITY_STANDARD))
        if complexity > limit and key in limits:
            failures.append(
                f"{key} complexity {complexity} > limit {limit}. {_WAY_THROUGH}"
            )
        elif complexity > limit:
            failures.append(
                f"{key} complexity {complexity} > standard "
                f"{COMPLEXITY_STANDARD}. {_WAY_THROUGH}"
            )
        elif key in limits and complexity < limit:
            drops.append(f'    "{key}": {complexity},   (was {limit})')
    return failures, drops


def _stale_entries(
    complexities: dict[str, int],
    limits: dict[str, int],
    measured: set[str],
    blind: set[str],
) -> list[str]:
    """Return baseline entries whose function is genuinely gone.

    ``blind`` covers unreadable and unparseable files: an unmeasurable file
    contributes no keys, so without it every one of its recorded entries
    would be reported as removed and the printed remediation would discard
    real debt. A tracked-but-missing file (a staged deletion) counts as gone,
    exactly as the size ratchet treats it.
    """
    return sorted(
        key
        for key in set(limits) - set(complexities)
        if owning_file(key) not in blind
        and (owning_file(key) in measured or not (_ROOT / owning_file(key)).exists())
    )


def _write(
    limits_path: pathlib.Path,
    argv: list[str],
    complexities: dict[str, int],
    blind: list[str],
) -> int:
    """Rewrite the baseline under the size ratchet's adopt guard."""
    if blind:
        report_blind(blind, "complexity")
        return 1

    known = _load(limits_path)
    recorded = size_limit_scan.over_standard(
        complexities, lambda _key: COMPLEXITY_STANDARD
    )
    limits, unsafe = resolve_dimension(argv, recorded, known)
    if unsafe:
        report_unsafe("function", unsafe, known, recorded)

    payload = {
        "_comment": DEFAULT_COMMENT,
        "limits": dict(sorted(limits.items())),
    }
    limits_path.parent.mkdir(parents=True, exist_ok=True)
    limits_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(limits)} function limits to {limits_path.name}")
    return 1 if unsafe else 0


def main(argv: list[str]) -> int:
    """Compare every tracked function against its committed complexity limit."""
    try:
        complexities, measured, unreadable, parse_errors = measure(_ROOT)
    except RuntimeError as exc:
        print(f"complexity ratchet failed: {exc}", file=sys.stderr)
        return 1

    if "--write" in argv:
        blind = unreadable + [detail for _name, detail in parse_errors]
        return _write(_LIMITS, argv, complexities, blind)

    if not _LIMITS.exists():
        raise SystemExit(
            f"{_LIMITS} is missing; generate it with "
            "scripts/complexity_limits.py --write --adopt"
        )
    limits = _load(_LIMITS)

    failures = unmeasurable_failures(unreadable, parse_errors)
    check_failures, drops = _check(complexities, limits)
    failures += check_failures
    for key in _stale_entries(
        complexities,
        limits,
        measured,
        set(unreadable) | {name for name, _detail in parse_errors},
    ):
        drops.append(f"    remove {key!r}   (function no longer exists)")

    if drops:
        print(
            f"Functions shrank or disappeared. Update {_LIMITS.name} so they "
            "cannot grow back -- run scripts/complexity_limits.py --write:"
        )
        print("\n".join(drops))

    if failures or drops:
        if failures:
            print("\n".join(failures), file=sys.stderr)
        return 1

    print(f"{len(limits)} tracked functions, none over their limit")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
