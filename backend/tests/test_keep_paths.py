"""Path handling for Files pane Keep state."""

from pathlib import Path

from registry.keep_paths import canonical_path


def test_unreadable_leaf_is_returned_without_raising(tmp_path, monkeypatch):
    leaf = tmp_path / "unreadable.md"
    parent = tmp_path.resolve()
    original_lstat = Path.lstat

    def denied_lstat(path, *args, **kwargs):
        if path == parent / leaf.name:
            raise PermissionError("unreadable leaf")
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", denied_lstat)
    assert canonical_path(leaf, {}) == parent / leaf.name
