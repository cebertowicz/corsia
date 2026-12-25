"""The index that says which cleanup entries a path touches, and what it remembers between askings."""

from __future__ import annotations

from pathlib import Path

import pytest

from infra import path_resolve
from registry.entry_index import EntryIndex

ROOT = Path("/w/.threads/a/working")
DRAFT, OTHER = (ROOT, ROOT / "draft"), (ROOT, ROOT / "other")


@pytest.mark.parametrize(("path", "touched"), [
    ("/w/.threads/a/working/draft", [DRAFT]),
    ("/w/.threads/a/working/draft/sub/page.md", [DRAFT]),
    ("/w/.threads/a/working", [DRAFT, OTHER]),
    ("/w/.threads/a", []),  # Above the work area: no folder-level mark of its entries.
    ("/w/.threads/a/working/draft-2", []),
])
def test_a_path_touches_the_entry_it_is_at_or_in_and_those_below_it_in_their_work_area(path, touched):
    index = EntryIndex()
    index.include([DRAFT, OTHER])
    assert list(index.touched(path, follow=False)) == touched


def test_an_entry_added_later_is_found_by_a_path_already_asked_about():
    index = EntryIndex()
    index.include([DRAFT])
    assert index.touched(str(OTHER[1]), follow=False) == ()
    index.include([DRAFT, OTHER])
    assert index.touched(str(OTHER[1]), follow=False) == (OTHER,)


def test_a_path_is_followed_once_and_apart_from_the_path_as_written(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "working"
    (root / "draft").mkdir(parents=True)
    link = root.parent / "link"
    link.symlink_to(root / "draft")
    index = EntryIndex()
    index.include([(root, root / "draft")])
    assert index.touched(str(link), follow=False) == ()
    assert index.touched(str(link), follow=True) == ((root, root / "draft"),)
    monkeypatch.setattr(path_resolve.os.path, "islink", lambda _path: pytest.fail("asked the disk again"))
    assert index.touched(str(link), follow=True) == ((root, root / "draft"),)
