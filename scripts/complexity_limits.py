#!/usr/bin/env python3
"""Fail when a tracked function's complexity grows past its committed limit.

The repository carries a backlog of complex functions. Requiring it to reach
the standard before enforcement would leave the check advisory indefinitely,
so this freezes the current complexities instead (``complexity_scan.STANDARD``,
radon's D-F line): existing entries stay tolerated at their recorded number,
growth fails the build, and a NEW function over the standard fails immediately
because nothing entitles it to a legacy exemption.

Modelled on ``file_size_limits.py``: same freeze-then-tighten shape, same
``quality/`` home, same CLI. The way through a failure is to split the
function. If the complexity is genuinely needed, record it deliberately:
``--write --adopt`` and give the reason in the PR. A shrunk or removed entry
fails until ``--write`` lowers or drops it, so a decomposition cannot leave
slack for the complexity to grow back.

Usage:
    complexity_limits.py                  # check the tree
    complexity_limits.py --write          # lower shrunk entries, drop removed ones
    complexity_limits.py --write --adopt  # also record new or grown entries
"""

from __future__ import annotations

import json
import pathlib
import sys

_SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from complexity_scan import STANDARD, measure
from size_limit_scan import owning_file

_ROOT = _SCRIPT_DIR.parent
_LIMITS = _ROOT / "quality" / "complexity-limits.json"

DEFAULT_COMMENT = [
    "Maximum cyclomatic complexity (radon, the audits' measure) per function,",
    "across every tracked non-test Python file. CI fails when an entry grows",
    "past its limit, so the complex-function backlog cannot get worse while",
    "it is worked down.",
    f"An entry NOT listed here must meet the standard of {STANDARD}",
    "(radon grades D-F start at 21). New code gets no exemption.",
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
        limit = int(limits.get(key, STANDARD))
        if complexity > limit and key in limits:
            failures.append(
                f"{key} complexity {complexity} > limit {limit}. {_WAY_THROUGH}"
            )
        elif complexity > limit:
            failures.append(
                f"{key} complexity {complexity} > standard {STANDARD}. {_WAY_THROUGH}"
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


def _unmeasurable_failures(
    unreadable: list[str], parse_errors: list[tuple[str, str]]
) -> list[str]:
    """Describe every file whose real complexities could not be established."""
    failures = [
        f"{name}: could not be measured (unreadable, or not valid UTF-8). "
        "An unmeasurable file cannot be silently skipped -- fix its "
        "encoding/permissions, or exclude it explicitly."
        for name in unreadable
    ]
    failures += [
        f"{detail}. An unparseable file cannot be silently skipped -- fix its "
        "syntax, or exclude it explicitly."
        for _name, detail in parse_errors
    ]
    return failures


def _report_blind(blind: list[str]) -> None:
    print(
        "refusing to write: the following file(s) could not be measured, "
        "so their real complexity is unknown and the baseline cannot be "
        "trusted:",
        file=sys.stderr,
    )
    for detail in blind:
        print(f"    {detail}", file=sys.stderr)


def _report_raises(
    adopted: list[str],
    grown: list[str],
    recorded: dict[str, int],
    known: dict[str, int],
) -> None:
    print(
        "refusing to raise limits without --adopt. Split the function(s) "
        "instead, or re-run with --write --adopt once you mean to accept "
        "the new ceiling:",
        file=sys.stderr,
    )
    if adopted:
        print(
            f"  {len(adopted)} function(s) over the standard and not yet tracked:",
            file=sys.stderr,
        )
        for key in adopted:
            print(f"    {key}: {recorded[key]}", file=sys.stderr)
    if grown:
        print(
            f"  {len(grown)} tracked function(s) grew past their recorded limit:",
            file=sys.stderr,
        )
        for key in grown:
            print(f"    {key}: {known[key]} -> {recorded[key]}", file=sys.stderr)


def _next_limits(
    recorded: dict[str, int], known: dict[str, int], grown: list[str], adopt: bool
) -> dict[str, int]:
    """The baseline to write: shrinks always land, raises and new entries only with adopt."""
    limits: dict[str, int] = {}
    for key in sorted(recorded):
        if key in known:
            if key in grown and not adopt:
                limits[key] = known[key]  # old ceiling kept; growth not laundered
            else:
                limits[key] = recorded[key]  # kept or lowered
        elif adopt:
            limits[key] = recorded[key]
    return limits


def _write(
    limits_path: pathlib.Path,
    argv: list[str],
    complexities: dict[str, int],
    blind: list[str],
) -> int:
    """Rewrite the baseline. A shrink is always recordable; a raise never is
    without ``--adopt``, and new entries need ``--adopt`` too.
    """
    if blind:
        _report_blind(blind)
        return 1

    adopt = "--adopt" in argv
    known = _load(limits_path)
    recorded = {key: cc for key, cc in complexities.items() if cc > STANDARD}
    adopted = sorted(set(recorded) - set(known))
    grown = sorted(
        key for key in recorded if key in known and recorded[key] > known[key]
    )
    refused = bool(adopted or grown) and not adopt
    if refused:
        _report_raises(adopted, grown, recorded, known)
    limits = _next_limits(recorded, known, grown, adopt)

    payload = {
        "_comment": DEFAULT_COMMENT,
        "limits": dict(sorted(limits.items())),
    }
    limits_path.parent.mkdir(parents=True, exist_ok=True)
    limits_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(limits)} function limits to {limits_path.name}")
    return 1 if refused else 0


def main(argv: list[str]) -> int:
    """Compare every tracked function against its committed complexity limit."""
    try:
        complexities, unreadable, parse_errors, measured = measure(_ROOT)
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

    failures = _unmeasurable_failures(unreadable, parse_errors)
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
