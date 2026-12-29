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


@pytest.mark.parametrize("met", ["itself", "written another way", "as a folder"])
@pytest.mark.parametrize("was_link", [True, False])
def test_a_path_keeps_where_it_first_led_when_a_link_comes_or_goes(tmp_path, was_link, met):
    """A cleanup reads the registry again with one index; a Keep must not come and go between readings."""
    root = tmp_path.resolve() / "working"
    kept, path = root / "kept", root.parent / "path"
    kept.mkdir(parents=True)
    path.symlink_to(kept) if was_link else path.touch()
    index = EntryIndex()
    index.include([(root, kept)])
    first = {"itself": str(path), "written another way": f"{path.parent}//path", "as a folder": f"{path}/x"}[met]
    expected = ((root, kept),) if was_link else ()
    assert index.touched(first, follow=True) == expected

    path.unlink()
    path.touch() if was_link else path.symlink_to(kept)
    index.include([(root, root / "new")])
    assert index.touched(str(path), follow=True) == expected


def _followed(locations, path):
    """The rule a followed path keeps: where it leads is at, under, or above an entry in its work area."""
    leads = Path(path).expanduser().resolve(strict=False)
    return {(root, entry) for root, entry in locations
            if leads == entry or entry in leads.parents
            or (leads in entry.parents and (leads == root or root in leads.parents))}


def test_a_followed_path_keeps_the_rule_however_it_is_written(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    root = base / "a" / "working"
    for folder in (root / "draft" / "sub", root / "deep" / "one", base / "b"):
        folder.mkdir(parents=True)
    for name in ("draft/sub/page.md", "note.md"):
        (root / name).write_text("x")
    (base / "to-root").symlink_to(root)
    (base / "to-sub").symlink_to(root / "draft" / "sub")
    (base / "b" / "to-link").symlink_to(base / "to-sub")
    (base / "b" / "note").symlink_to(root / "note.md")
    (root / "draft" / "out").symlink_to(base / "b")
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.chdir(root)
    locations = [(root, root / "draft"), (root, root / "note.md"), (root, root / "deep"), (root, root / "gone")]
    written = [str(root / name) for name in (
        "draft", "draft/x", "draft/sub/page.md", "draft/sub/none.md", "draft-2", "note.md", "note.md/x", "gone/x",
        "draft/out", "draft/out/x", "draft/../note.md", "draft/..", "./draft/x", "draft/x/", "draft/.", "deep/one")]
    written += [str(base / name) for name in (
        "to-root", "to-root/draft", "to-root/note.md", "to-root/x", "to-sub", "to-sub/page.md", "b/to-link/new.md",
        "b/note", "b/plain", "a", "a/working")]
    written += [f"/{root}/draft/x", f"{root}//draft//x", f"{root}/draft/", "draft/x", "~/draft/x", "~", "/", "/x"]
    for order in (written, written[::-1]):
        index = EntryIndex()
        index.include(locations[:1])
        for path in order:  # Every folder is met before the other entries are known.
            index.touched(path, follow=True)
        index.include(locations)
        expected = {path: _followed(locations, path) for path in order}
        assert {path: set(index.touched(path, follow=True)) for path in order} == expected
        with monkeypatch.context() as again:
            again.setattr(path_resolve.os.path, "islink", lambda _path: pytest.fail("asked the disk again"))
            assert {path: set(index.touched(path, follow=True)) for path in order} == expected
