"""Path globs pick the same files on every Python version."""

from __future__ import annotations

import pytest

from antipatterns.engine import _matches_any


@pytest.mark.parametrize(("path", "glob", "expected"), [
    ("frontend/src/hooks.client.ts", "frontend/src/**/*.ts", True),
    ("frontend/src/lib/api/request.ts", "frontend/src/**/*.ts", True),
    ("frontend/vite.config.ts", "frontend/src/**/*.ts", False),
    ("frontend/srcs/hooks.ts", "frontend/src/**/*.ts", False),
    ("tests/helper.py", "**/tests/**", True),
    ("backend/tests/unit/helper.py", "**/tests/**", True),
    ("backend/contests/helper.py", "**/tests/**", False),
    ("a/b/c.py", "a/**/b/**/c.py", True),
    ("a/x/b/c.py", "a/**/b/**/c.py", True),
    ("a/b/y/c.py", "a/**/b/**/c.py", True),
    ("a/c.py", "a/**/b/**/c.py", False),
    ("backend/deep/conftest.py", "conftest.py", True),
])
def test_a_double_star_matches_any_number_of_folders(path, glob, expected):
    assert _matches_any(path, [glob]) is expected


@pytest.mark.parametrize(("path", "checked"), [
    ("backend/example.py", True),
    ("backend/kept/example.py", True),
    ("backend/skipped/example.py", False),
    ("backend/skipped/deep/example.py", False),
])
def test_include_and_exclude_globs_treat_a_file_directly_under_a_folder_alike(run_engine, path, checked):
    findings = run_engine(
        path, "# TODO: later\n", rule_id="untracked-todo",
        config_overlay={"rules": {"untracked-todo": {
            "include_globs": ["backend/**/*.py"], "exclude_globs": ["backend/skipped/**/*.py"],
        }}},
    )

    assert [f.rule_id for f in findings] == (["untracked-todo"] if checked else [])
