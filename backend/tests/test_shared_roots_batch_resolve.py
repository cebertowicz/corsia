"""A batch path resolve visits each directory once and answers as before.

``resolve_with_memo`` and its two callers (``is_under_shared_roots`` with
``parents=...`` and the sandbox's per-request ``_resolved_path``) must give
exactly what the plain per-path ``Path.resolve`` gives, for every shape of path
a registry row or a sandbox check can hold.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from infra.path_resolve import resolve_with_memo
from registry.shared_principals import is_under_shared_roots
from tools.sandbox_config import _resolved_path


@pytest.fixture
def tree(tmp_path: Path) -> dict[str, Path]:
    root = tmp_path.resolve()
    shared = root / "ws" / "shared"
    (shared / "docs").mkdir(parents=True)
    outside = root / "elsewhere"
    outside.mkdir()
    (shared / "docs" / "a.md").write_text("a")
    (shared / "docs" / "b.md").write_text("b")
    (outside / "x.md").write_text("x")
    # A leaf in shared/ that points outside, and one outside that points in.
    (shared / "docs" / "out-link.md").symlink_to(outside / "x.md")
    (outside / "in-link.md").symlink_to(shared / "docs" / "a.md")
    # A directory outside that points into shared/, and one inside that points out.
    (root / "alias").symlink_to(shared / "docs", target_is_directory=True)
    (shared / "away").symlink_to(outside, target_is_directory=True)
    # A leaf that points at itself.
    (shared / "docs" / "loop.md").symlink_to(shared / "docs" / "loop.md")
    # A directory symlink two levels up, so a deep path crosses it mid-walk.
    (root / "ws-alias").symlink_to(root / "ws", target_is_directory=True)
    return {"root": root, "shared": shared, "outside": outside}


def _cases(tree: dict[str, Path]) -> list[str]:
    root, shared, outside = tree["root"], tree["shared"], tree["outside"]
    return [
        str(shared / "docs" / "a.md"),
        str(shared / "docs" / "b.md"),
        str(shared / "docs" / "missing.md"),
        str(shared / "docs" / "out-link.md"),
        str(outside / "in-link.md"),
        str(outside / "x.md"),
        str(root / "alias" / "a.md"),
        str(root / "alias" / "missing.md"),
        str(root / "ws-alias" / "shared" / "docs" / "a.md"),
        str(root / "ws-alias" / "shared" / "away" / "x.md"),
        str(shared / "away" / ".." / "docs" / "a.md"),
        str(shared / "away" / "x.md"),
        str(shared / "no-such-dir" / "deeper" / "c.md"),
        str(shared / "docs" / ".." / "docs" / "a.md"),
        str(shared / "docs" / ".."),
        str(shared / "docs" / "."),
        str(shared) + "/",
        str(shared),
        "relative/shared/docs/a.md",
        "~/somewhere/file.md",
    ]


def test_batch_resolve_matches_plain_resolve(tree: dict[str, Path]) -> None:
    roots = [tree["root"] / "ws" / "shared"]
    parents: dict = {}
    for path in _cases(tree):
        assert resolve_with_memo(path, parents) == Path(path).expanduser().resolve(strict=False), path
        assert is_under_shared_roots(path, roots, parents=parents) == is_under_shared_roots(path, roots), path


def test_symlink_loop_leaf_behaves_as_plain_resolve(tree: dict[str, Path]) -> None:
    path = str(tree["shared"] / "docs" / "loop.md")
    try:
        expected: object = Path(path).resolve(strict=False)
    except RuntimeError as error:
        expected = type(error)
    try:
        got: object = resolve_with_memo(path, {})
    except RuntimeError as error:
        got = type(error)
    assert got == expected


def test_answers_for_symlinks_cross_the_root(tree: dict[str, Path]) -> None:
    roots = [tree["root"] / "ws" / "shared"]
    parents: dict = {}
    assert is_under_shared_roots(str(tree["outside"] / "in-link.md"), roots, parents=parents)
    assert is_under_shared_roots(str(tree["root"] / "alias" / "a.md"), roots, parents=parents)
    assert not is_under_shared_roots(str(tree["shared"] / "docs" / "out-link.md"), roots, parents=parents)
    assert not is_under_shared_roots(str(tree["shared"] / "away" / "x.md"), roots, parents=parents)


def test_sandbox_request_cache_matches_plain_resolve(tree: dict[str, Path]) -> None:
    cache: dict = {}
    for path in _cases(tree):
        plain = Path(path)
        assert _resolved_path(plain, cache) == plain.expanduser().resolve(strict=False), path
        assert _resolved_path(plain, cache) == _resolved_path(plain), path


def test_sandbox_request_cache_keeps_a_preseeded_answer(tree: dict[str, Path]) -> None:
    entry = tree["shared"] / "docs" / "a.md"
    seeded = Path("/seeded/by/the/worktree/listing")
    cache: dict = {("sandbox-resolved-path", str(entry)): seeded}
    assert _resolved_path(entry, cache) == seeded


def test_each_directory_is_visited_once_per_batch(tree: dict[str, Path], monkeypatch) -> None:
    realpaths: list[str] = []
    links: list[str] = []
    real_realpath, real_islink = os.path.realpath, os.path.islink

    def counting_realpath(path, *args, **kwargs):
        """Record each full realpath walk, then do the real one."""
        realpaths.append(str(path))
        return real_realpath(path, *args, **kwargs)

    def counting_islink(path):
        """Record each one-component symlink check, then do the real one."""
        links.append(str(path))
        return real_islink(path)

    monkeypatch.setattr(os.path, "realpath", counting_realpath)
    monkeypatch.setattr(os.path, "islink", counting_islink)
    docs = tree["shared"] / "docs"
    names = ("a.md", "b.md", "missing.md", "c.md", "d.md")
    memo: dict = {}
    for name in names:
        resolve_with_memo(str(docs / name), memo)
    assert realpaths == [docs.anchor]
    assert len(links) == len(docs.parts) - 1 + len(names)
    assert len(set(links)) == len(links)
