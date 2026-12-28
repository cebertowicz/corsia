"""Which entries hold a Git repository that may hold unsaved work, read from the names in them alone."""

import os

import pytest

from registry.keep_walk import DIRECTORY_FLAGS, entry_facts, walk_at, walked_facts
from tests.file_cleanup_helpers import make_file

CASES = {
    "no repository": (["a.txt", "sub/b.txt"], False),
    "a clone": ([".git/HEAD", "a.txt"], True),
    "a worktree's .git file": ([".git"], True),
    "a clone deep in a folder": (["one/two/three/.git/HEAD"], True),
    "other capitals": (["clone/.GIT/HEAD"], True),
    "a bare clone": (["HEAD", "objects/pack/a", "refs/heads/main"], True),
    "a bare clone deep in a folder": (["one/name.git/HEAD", "one/name.git/objects/a", "one/name.git/refs/b"], True),
    "a bare clone in a cache": (["CACHEDIR.TAG", "db/x/HEAD", "db/x/objects/a", "db/x/refs/b"], False),
    "part of a repository's own folder": (["HEAD", "objects/a", "sub/refs/b"], False),
    "a cache with a clone inside": (["CACHEDIR.TAG", "pkg/clone/.git/HEAD"], False),
    "a cache deep in a folder": (["one/cache/CACHEDIR.TAG", "one/cache/a/b/.git/HEAD"], False),
    "a cache and a clone side by side": (["cache/CACHEDIR.TAG", "cache/x/.git/HEAD", "clone/.git/HEAD"], True),
    "a tag inside the clone itself": (["clone/CACHEDIR.TAG", "clone/.git/HEAD"], True),
    "a tag inside the entry that is the clone": (["CACHEDIR.TAG", ".git/HEAD"], True),
    "a tag inside .git": (["clone/.git/CACHEDIR.TAG"], True),
    "a tag that is a folder": (["cache/CACHEDIR.TAG/x", "cache/x/.git/HEAD"], True),
    "a clone in a tagged Python environment": (
        [".venv/CACHEDIR.TAG", ".venv/pyvenv.cfg", ".venv/src/lib/.git/HEAD"], True),
    "a tagged Python environment in a cache": (
        ["CACHEDIR.TAG", "env/CACHEDIR.TAG", "env/pyvenv.cfg", "env/src/lib/.git/HEAD"], False),
    "only a cache": (["CACHEDIR.TAG", "a.txt"], False),
}


@pytest.mark.parametrize("name", CASES)
def test_a_repository_counts_unless_every_one_is_below_a_package_cache(tmp_path, name):
    files, expected = CASES[name]
    entry = tmp_path / "entry"
    for file in files:
        make_file(entry / file)
    parent = os.open(tmp_path, DIRECTORY_FLAGS)
    try:
        walked = walked_facts("entry", walk_at(parent, "entry"))
    finally:
        os.close(parent)
    assert entry_facts(entry).repository is walked.repository is expected
    assert walked == entry_facts(entry)


def test_a_linked_repository_is_not_followed_and_an_entry_named_git_counts(tmp_path):
    make_file(tmp_path / "elsewhere" / ".git" / "HEAD")
    entry = tmp_path / "entry"
    entry.mkdir()
    (entry / "link").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    assert entry_facts(entry).repository is False
    assert entry_facts(tmp_path / "elsewhere" / ".git").repository is True


LINKED = {
    "a linked copy": ({".git": "gitdir: /repo"}, True),
    "one deep in a folder, in other capitals": ({"one/two/.GIT": "gitdir: /repo"}, True),
    "one below a package cache": ({"CACHEDIR.TAG": "x", "pkg/.git": "gitdir: /repo"}, True),
    "an empty file, as package caches carry": ({"pkg/.git": ""}, False),
    "a full clone": ({"clone/.git/HEAD": "ref"}, False),
    "a clone beside a linked copy": ({"clone/.git/HEAD": "ref", "copy/.git": "gitdir: /repo"}, True),
}


@pytest.mark.parametrize("name", LINKED)
def test_a_linked_copy_is_told_by_the_file_git_puts_at_its_top(tmp_path, name):
    files, expected = LINKED[name]
    entry = tmp_path / "entry"
    for file, text in files.items():
        make_file(entry / file, text)
    parent = os.open(tmp_path, DIRECTORY_FLAGS)
    try:
        walked = walked_facts("entry", walk_at(parent, "entry"))
    finally:
        os.close(parent)
    assert entry_facts(entry).linked_copy is walked.linked_copy is expected
