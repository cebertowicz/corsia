"""A shell command's shared files are found from what it names, not by listing the shared folder."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from tests.test_shared_document_ownership import (
    _shell_write,
    _write,
    ownership_scope as ownership_scope,
)


def _notices(scope, command, started, cwd=None):
    from tools.shared_write_detection import detect_shell_shared_writes

    return detect_shell_shared_writes(
        scope["other"], "project-alpha", command, started, cwd or scope["root"],
    )


def _edited(scope, name="named.md"):
    """A registered document changed since the returned start time."""
    created = _write(scope, name, "first\n")
    started = time.time_ns()
    _shell_write(scope["category"] / name, "shell edit\n", started)
    return created["artifact"]["id"], started


@pytest.mark.parametrize("command", [
    "printf x > shared/documents/named.md",
    "cd shared/documents && printf x > named.md",
    "sed -i s/a/b/ shared/documents/*.md",
    "find shared -name '*.md' -exec touch {} +",
])
def test_a_named_document_is_reported_however_many_files_sort_before_it(ownership_scope, command):
    scope = ownership_scope
    earlier = scope["root"] / "shared" / "archive"
    earlier.mkdir()
    for number in range(2001):
        (earlier / f"{number:04}.txt").touch()
    _, started = _edited(scope)

    notices = _notices(scope, command, started)

    assert len(notices) == 1
    assert "shared/documents/named.md" in notices[0]


@pytest.mark.parametrize("command", [
    "printf x > shared/documents/named.md", "sed -i s/a/b/ shared/documents/*.md",
])
def test_finding_the_named_document_lists_no_folder(ownership_scope, monkeypatch, command):
    scope = ownership_scope
    _, started = _edited(scope)

    def refuse(*_args, **_kwargs):
        raise AssertionError("the shared folder was listed")

    # Undone before the fixtures clean up their folders, which list them.
    with monkeypatch.context() as patched:
        patched.setattr(Path, "iterdir", refuse)
        patched.setattr(os, "scandir", refuse)
        notices = _notices(scope, command, started)
    assert len(notices) == 1


@pytest.mark.parametrize("name", ["lesson plan é.md", "100% [final].md"])
def test_a_pattern_finds_a_name_that_is_stored_encoded(ownership_scope, name):
    _, started = _edited(ownership_scope, name)
    assert len(_notices(ownership_scope, "touch shared/documents/*.md", started)) == 1


def test_a_pattern_finds_a_document_still_stored_by_its_full_path(ownership_scope):
    scope = ownership_scope
    artifact_id, started = _edited(scope)
    scope["db"].execute(
        "UPDATE artifact_identities SET external_id=? WHERE id=?",
        (str((scope["category"] / "named.md").resolve()), artifact_id),
    )
    scope["db"].commit()
    assert len(_notices(scope, "touch shared/documents/*.md", started)) == 1


@pytest.mark.parametrize("command", ["printf x > named.md", "touch *.md"])
def test_a_working_folder_named_like_a_pattern_is_taken_literally(ownership_scope, command):
    scope = ownership_scope
    folder = scope["category"] / "lessons [2026]"
    folder.mkdir()
    _, started = _edited(scope, "lessons [2026]/named.md")
    assert len(_notices(scope, command, started, folder)) == 1


@pytest.mark.parametrize("name, command", [
    ("lessons [2026]/plan.md", "printf x > 'shared/documents/lessons [2026]/plan.md'"),
    ("final [v2].md", "printf x > 'shared/documents/final [v2].md'"),
    ("lessons [2026]/plan.md", "touch 'shared/documents/lessons [2026]/'*.md"),
    ("a [1]/b [2]/plan.md", "touch 'shared/documents/a [1]/b [2]/'p*.md"),
])
def test_a_typed_name_holding_a_bracket_is_taken_literally(ownership_scope, name, command):
    scope = ownership_scope
    (scope["category"] / name).parent.mkdir(parents=True, exist_ok=True)
    _, started = _edited(scope, name)
    assert len(_notices(scope, command, started)) == 1


@pytest.mark.parametrize("command", [
    "mkdir build && cd build && printf x > ../shared/documents/named.md && cd .. && rm -rf build",
    "mkdir build && cd build && touch ../shared/documents/*.md && cd .. && rmdir build",
    "cd $TMP && printf x > ../shared/documents/named.md",
])
def test_a_document_named_from_a_folder_that_is_gone_is_reported(ownership_scope, command):
    _, started = _edited(ownership_scope)
    assert len(_notices(ownership_scope, command, started)) == 1


def test_a_document_named_through_a_link_is_reported(ownership_scope):
    scope = ownership_scope
    _, started = _edited(scope)
    link = scope["root"] / "notes.md"
    link.symlink_to(scope["category"] / "named.md")
    assert len(_notices(scope, "printf x > notes.md", started)) == 1


@pytest.mark.parametrize("absolute", [False, True])
def test_a_pattern_through_a_linked_folder_is_reported(ownership_scope, absolute):
    scope = ownership_scope
    _, started = _edited(scope)
    link = scope["root"] / "notes"
    link.symlink_to(scope["category"], target_is_directory=True)
    typed = link if absolute else "notes"
    assert len(_notices(scope, f"touch {typed}/*.md", started)) == 1


@pytest.mark.parametrize("folder", ["notes/../tools", "./notes/../tools", "{root}/notes/../tools"])
def test_a_pattern_after_cd_back_over_a_linked_folder_is_reported(ownership_scope, folder):
    """The shell drops the link and its ``..`` from the folder it is given, and enters ``tools``."""
    scope = ownership_scope
    _, started = _edited(scope)
    (scope["root"] / "tools").mkdir()
    (scope["root"] / "notes").symlink_to(scope["category"], target_is_directory=True)
    command = f"cd {folder.format(root=scope['root'])} && touch ../shared/documents/n*.md"
    assert len(_notices(scope, command, started)) == 1


@pytest.mark.parametrize("command", [
    "sed -i 's/foo.*/../' shared/documents/named.md",
    "sed -i 's/[a-z]*/../g' shared/documents/named.md",
    "printf x > shared/documents/named.md; ls */../README.md",
    "printf x > shared/documents/named.md; grep 'a*/..' README.md",
])
def test_a_word_whose_wildcard_is_stepped_back_over_hides_no_document(ownership_scope, command):
    """Its ``..`` takes the wildcard away, which leaves a plain path and not a pattern."""
    _, started = _edited(ownership_scope)
    assert len(_notices(ownership_scope, command, started)) == 1


@pytest.mark.parametrize("command", [
    "touch shared/documents/*/../named.md",
    "touch shared/documents/*/../n*.md",
    "touch shared/documents/*/../../documents/n*.md",
])
def test_a_document_named_by_stepping_back_over_a_wildcard_is_reported(ownership_scope, command):
    (ownership_scope["category"] / "sub").mkdir()
    _, started = _edited(ownership_scope)
    assert len(_notices(ownership_scope, command, started)) == 1


def test_a_pattern_reports_only_changed_documents_it_matches(ownership_scope):
    scope = ownership_scope
    _write(scope, "unchanged.md", "first\n")
    time.sleep(0.01)
    _, started = _edited(scope)
    _shell_write(scope["category"] / "INDEX.md", "# Documents\n\nedited\n", started)

    assert _notices(scope, "touch shared/documents/z*.md", started) == []
    notices = _notices(scope, "touch shared/documents/*named.md shared/documents/un*.md", started)
    assert len(notices) == 1
    assert "shared/documents/named.md" in notices[0]


@pytest.mark.parametrize("command", ["ls", "grep -n 'a.*b' README.md", "ls /usr/share/*.md"])
def test_a_command_that_cannot_name_a_shared_file_reads_no_registrations(
    ownership_scope, monkeypatch, command,
):
    from registry import file_identity_reads

    _, started = _edited(ownership_scope)

    def refuse(*_args, **_kwargs):
        raise AssertionError("registrations were read")

    monkeypatch.setattr(file_identity_reads, "workspace_files_below", refuse)
    assert _notices(ownership_scope, command, started) == []


def test_registrations_below_a_folder_are_found_through_the_index(ownership_scope):
    from registry import file_identity_reads

    scope = ownership_scope
    _write(scope, "named.md", "first\n")
    beside = scope["root"] / "shared" / "documents-old"
    beside.mkdir()
    seen: list[str] = []
    scope["db"].set_trace_callback(seen.append)
    try:
        found = file_identity_reads.workspace_files_below(scope["category"].resolve(), db=scope["db"])
    finally:
        scope["db"].set_trace_callback(None)
    assert scope["category"].resolve() / "named.md" in found
    assert all(path.is_relative_to(scope["category"].resolve()) for path in found)
    reads = [sql for sql in seen if "artifact_identities" in sql]
    assert len(reads) == 2
    for sql in reads:
        plan = " ".join(str(row[3]) for row in scope["db"].execute("EXPLAIN QUERY PLAN " + sql))
        assert "SEARCH" in plan and "external_id>" in plan
