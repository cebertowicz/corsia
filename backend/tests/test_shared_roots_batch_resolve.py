"""A batch shared-root check resolves each directory once and answers as before.

``is_under_shared_roots(..., parents=...)`` must give exactly what the plain
per-path ``Path.resolve`` gives, for every shape of path a registry row can hold.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from registry import shared_principals
from registry.shared_principals import _resolved, is_under_shared_roots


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
        assert _resolved(path, parents) == Path(path).expanduser().resolve(strict=False), path
        assert is_under_shared_roots(path, roots, parents=parents) == is_under_shared_roots(path, roots), path


def test_symlink_loop_leaf_behaves_as_plain_resolve(tree: dict[str, Path]) -> None:
    path = str(tree["shared"] / "docs" / "loop.md")
    try:
        expected: object = Path(path).resolve(strict=False)
    except RuntimeError as error:
        expected = type(error)
    try:
        got: object = _resolved(path, {})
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


def test_siblings_share_one_directory_resolve(tree: dict[str, Path], monkeypatch) -> None:
    calls: list[str] = []
    real = os.path.realpath

    def counting(path, *args, **kwargs):
        """Record each realpath walk, then do the real one."""
        calls.append(str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(shared_principals.os.path, "realpath", counting)
    docs = tree["shared"] / "docs"
    parents: dict = {}
    for name in ("a.md", "b.md", "missing.md", "c.md", "d.md"):
        _resolved(str(docs / name), parents)
    assert calls == [str(docs)]
