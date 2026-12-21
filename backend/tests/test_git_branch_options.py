from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from tools.git_branch_options import (  # noqa: E402
    MUTATING_LONG_OPTIONS,
    branch_mutates,
    resolve_long_option,
)


def _unambiguous_prefixes(option: str) -> list[str]:
    """Return the abbreviations of ``option`` that git reads as ``option``."""
    return [
        option[:length]
        for length in range(3, len(option) + 1)
        if resolve_long_option(option[:length]) == option
    ]


MUTATING_ABBREVIATIONS = [
    (option, prefix)
    for option in sorted(MUTATING_LONG_OPTIONS)
    for prefix in _unambiguous_prefixes(option)
]


@pytest.mark.parametrize("option", sorted(MUTATING_LONG_OPTIONS))
def test_every_mutating_option_has_an_abbreviation(option: str) -> None:
    assert _unambiguous_prefixes(option), option


@pytest.mark.parametrize("option,prefix", MUTATING_ABBREVIATIONS)
def test_abbreviated_mutating_option_is_a_mutation(
    option: str,
    prefix: str,
) -> None:
    assert resolve_long_option(prefix) == option
    assert branch_mutates([prefix]) is True


@pytest.mark.parametrize(
    "prefix",
    _unambiguous_prefixes("--set-upstream-to"),
)
def test_abbreviated_mutating_option_with_a_value_is_a_mutation(
    prefix: str,
) -> None:
    assert branch_mutates([f"{prefix}=main"]) is True


@pytest.mark.parametrize(
    "args",
    [
        ["--set-up=main"],
        ["--wi", "main"],
        ["--no"],
        ["--bogus"],
    ],
)
def test_option_naming_no_single_option_is_a_mutation(args: list[str]) -> None:
    assert branch_mutates(args) is True


@pytest.mark.parametrize(
    "args",
    [
        ["--cont", "abc"],
        ["--show-cur"],
        ["--li"],
        ["--no-mer"],
        ["-a"],
        ["-r"],
        ["--list"],
        [],
    ],
)
def test_abbreviated_query_option_is_not_a_mutation(args: list[str]) -> None:
    assert branch_mutates(args) is False


@pytest.mark.parametrize(
    "args",
    [
        ["-a", "-m", "x", "y"],
        ["-r", "-M", "x", "y"],
        ["-l", "-c", "x", "y"],
    ],
)
def test_rename_beside_a_query_flag_is_a_mutation(args: list[str]) -> None:
    assert branch_mutates(args) is True


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["new"], True),
        (["-vv"], False),
        (["--", "new"], True),
        (["--"], False),
    ],
)
def test_branch_name_beside_end_of_options(args: list[str], expected: bool) -> None:
    assert branch_mutates(args) is expected
