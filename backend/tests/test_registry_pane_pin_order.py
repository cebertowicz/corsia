"""The Files list's approved order (``registry/view.pane_for_thread``).

Pinned rows lead, then the rows that stay (last change first), then the rows
that leave (latest leave date first, so the soonest to leave sits last). A
pinned file inside a worktree group leads its group rather than being lifted out
of it: the group is how those paths are read, and promoting one child would
strand it from the branch it belongs to. A group is placed by the row that leads
it, and what cleanup removed is a collapsed ``Deleted`` group at the very end.

Design: ``shared/documents/DRAFT-file-keep-and-cleanup.md``, "How the Files list
behaves". Split from ``test_registry_pane.py``, which is already over the file
limit.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from infra.database import get_db  # noqa: E402
from registry import models, pane_layout, pinning, view  # noqa: E402
from registry.keep_removals import record_removal  # noqa: E402
from tests.registry_helpers import make_session  # noqa: E402


def _leave_dates(monkeypatch, values: dict[str, tuple[bool, str | None]]) -> None:
    """Fix each path's Keep answer for the next pane read.

    The order is ``pane_for_thread``'s business; how a leave date is arrived at is
    ``registry.keep_pane``'s, tested in ``test_keep_pane_read.py``. Patching the
    seam keeps these tests about arrangement instead of the filesystem.
    """
    from registry import keep_pane

    monkeypatch.setattr(
        keep_pane, "pane_keep_fields",
        lambda db, resolved_paths, now, **kwargs: values,
    )


def _register(db, parent: str, title: str, path: str | None = None) -> dict:
    return models.register_artifact(
        integration="workspace",
        type="document",
        external_id=f"{title}-{uuid.uuid4().hex[:8]}",
        parent_thread_id=parent,
        title=title,
        path=path,
        db=db,
    )


def _age(db, artifact_id: str, stamp: str) -> None:
    """Backdate both identity and registration activity for one artifact."""
    db.execute(
        "UPDATE artifact_identities SET updated_at=? WHERE id=?", (stamp, artifact_id),
    )
    db.execute(
        "UPDATE artifact_registrations SET updated_at=? WHERE artifact_id=?",
        (stamp, artifact_id),
    )
    db.commit()


def _artifact_ids(pane: dict) -> list[str]:
    return [n["id"] for n in pane["nodes"] if n["kind"] == "artifact"]


class TestTopLevelPinnedFirst:
    def test_pinned_row_leads_a_more_recent_unpinned_row(self):
        db = get_db()
        parent = make_session(db, prefix="pin-order")
        pinned = _register(db, parent, "prd.md")
        pinning.update_pinned(pinned["id"], pinned=True, parent_thread_id=parent, db=db)
        _age(db, pinned["id"], "2020-01-01T00:00:00+00:00")
        recent = _register(db, parent, "scratch.md")

        ids = _artifact_ids(view.pane_for_thread(parent))

        assert ids.index(pinned["id"]) < ids.index(recent["id"])

    def test_recency_still_orders_within_the_pinned_tier(self):
        db = get_db()
        parent = make_session(db, prefix="pin-tier")
        older = _register(db, parent, "older-prd.md")
        newer = _register(db, parent, "newer-prd.md")
        for art in (older, newer):
            pinning.update_pinned(art["id"], pinned=True, parent_thread_id=parent, db=db)
        _age(db, older["id"], "2020-01-01T00:00:00+00:00")
        _age(db, newer["id"], "2026-01-01T00:00:00+00:00")

        ids = _artifact_ids(view.pane_for_thread(parent))

        assert ids.index(newer["id"]) < ids.index(older["id"])

    def test_unpinning_returns_the_row_to_recency_order(self):
        db = get_db()
        parent = make_session(db, prefix="pin-release")
        art = _register(db, parent, "was-pinned.md")
        pinning.update_pinned(art["id"], pinned=True, parent_thread_id=parent, db=db)
        _age(db, art["id"], "2020-01-01T00:00:00+00:00")
        recent = _register(db, parent, "fresh.md")
        pinning.update_pinned(art["id"], pinned=False, parent_thread_id=parent, db=db)
        _age(db, art["id"], "2020-01-01T00:00:00+00:00")

        ids = _artifact_ids(view.pane_for_thread(parent))

        assert ids.index(recent["id"]) < ids.index(art["id"])


class TestPinnedInsideWorktreeGroup:
    def test_pinned_child_leads_its_group_without_leaving_it(
        self, tmp_path, monkeypatch,
    ):
        db = get_db()
        parent = make_session(db, prefix="pin-group")
        _register_provider(monkeypatch, tmp_path)
        pinned = _register(db, parent, "notes.md", path=str(tmp_path / "notes.md"))
        pinning.update_pinned(pinned["id"], pinned=True, parent_thread_id=parent, db=db)
        _age(db, pinned["id"], "2020-01-01T00:00:00+00:00")
        sibling = _register(db, parent, "fresh.md", path=str(tmp_path / "fresh.md"))

        pane = view.pane_for_thread(parent)

        assert pinned["id"] not in _artifact_ids(pane)
        group = next(n for n in pane["nodes"] if n["kind"] == "worktree-group")
        children = [c["id"] for c in group["children"]]
        assert children == [pinned["id"], sibling["id"]]


def _register_provider(monkeypatch, root):
    """One fixture grouping provider over ``root``, so children can be grouped."""
    from registry import grouping

    class _FixtureProvider:
        name = "pin-order-connector"

        def group_for(self, path, *, policies, cache):
            if not str(path).startswith(str(root)):
                return None
            return grouping.GroupAssignment(
                provider=self.name, key=f"pin-order:{root}",
                label="Fixture group", branch="fixture-branch",
            )

    monkeypatch.setattr(grouping, "_PROVIDERS", list(grouping._PROVIDERS))
    grouping.register_provider(_FixtureProvider())


def _group_of(pane: dict) -> dict:
    return next(n for n in pane["nodes"] if n["kind"] == "worktree-group"
                and n["key"] != pane_layout.DELETED_GROUP_KEY)


class TestLeavingRowsLast:
    """The approved order: pinned, then what stays, then what leaves.

    Design: ``shared/documents/DRAFT-file-keep-and-cleanup.md``, "How the Files
    list behaves".
    """

    def test_a_row_that_leaves_sits_below_a_row_that_stays_even_when_fresher(
        self, monkeypatch,
    ):
        db = get_db()
        parent = make_session(db, prefix="leave-tier")
        stays = _register(db, parent, "kept-report.md")
        _age(db, stays["id"], "2020-01-01T00:00:00+00:00")
        leaves = _register(db, parent, "scratch.md", path="/pane-order/scratch.md")
        _leave_dates(monkeypatch, {"/pane-order/scratch.md": (False, _day(9))})

        ids = _artifact_ids(view.pane_for_thread(parent))

        assert ids == [stays["id"], leaves["id"]]

    def test_leaving_rows_order_latest_leave_date_first_so_the_soonest_is_last(
        self, monkeypatch,
    ):
        db = get_db()
        parent = make_session(db, prefix="leave-order")
        soon = _register(db, parent, "soon.md", path="/pane-order/soon.md")
        later = _register(db, parent, "later.md", path="/pane-order/later.md")
        _age(db, soon["id"], "2026-01-01T00:00:00+00:00")
        _age(db, later["id"], "2020-01-01T00:00:00+00:00")
        _leave_dates(monkeypatch, {"/pane-order/soon.md": (False, _day(2)),
                                   "/pane-order/later.md": (False, _day(9))})

        ids = _artifact_ids(view.pane_for_thread(parent))

        assert ids == [later["id"], soon["id"]]

    def test_a_pinned_row_that_also_leaves_stays_first_and_orders_by_last_change(
        self, monkeypatch,
    ):
        db = get_db()
        parent = make_session(db, prefix="pinned-leaving")
        old = _register(db, parent, "pinned-old.md", path="/pane-order/pinned-old.md")
        recent = _register(db, parent, "pinned-new.md", path="/pane-order/pinned-new.md")
        for art in (old, recent):
            pinning.update_pinned(art["id"], pinned=True, parent_thread_id=parent, db=db)
        _age(db, old["id"], "2020-01-01T00:00:00+00:00")
        _age(db, recent["id"], "2026-01-01T00:00:00+00:00")
        # The older row leaves LATER, so its position can only come from its
        # last change: pin decides where a row sits, the leave date how long it lasts.
        _leave_dates(monkeypatch, {"/pane-order/pinned-old.md": (False, _day(30)),
                                   "/pane-order/pinned-new.md": (False, _day(4))})

        ids = _artifact_ids(view.pane_for_thread(parent))

        assert ids == [recent["id"], old["id"]]

    def test_rows_with_unknown_keep_answer_stay_in_the_middle_tier(self, monkeypatch):
        db = get_db()
        parent = make_session(db, prefix="unknown-keep")
        unknown = _register(db, parent, "unreadable.md", path="/pane-order/unreadable.md")
        _age(db, unknown["id"], "2020-01-01T00:00:00+00:00")
        leaving = _register(db, parent, "leaving.md", path="/pane-order/leaving.md")
        _leave_dates(monkeypatch, {"/pane-order/unreadable.md": (None, None),
                                   "/pane-order/leaving.md": (False, _day(3))})

        ids = _artifact_ids(view.pane_for_thread(parent))

        assert ids == [unknown["id"], leaving["id"]]


class TestGroupPlacement:
    """A group is placed by the row that leads it, and never split up."""

    def test_a_group_whose_rows_all_leave_sits_in_the_leaving_tier(
        self, tmp_path, monkeypatch,
    ):
        db = get_db()
        parent = make_session(db, prefix="group-leaving")
        _register_provider(monkeypatch, tmp_path)
        late = _register(db, parent, "late.md", path=str(tmp_path / "late.md"))
        early = _register(db, parent, "early.md", path=str(tmp_path / "early.md"))
        stays = _register(db, parent, "shared-doc.md")
        middle = _register(db, parent, "also-leaves.md", path="/pane-order/also-leaves.md")
        _age(db, late["id"], "2020-01-01T00:00:00+00:00")
        _age(db, early["id"], "2021-01-01T00:00:00+00:00")
        _age(db, stays["id"], "2019-01-01T00:00:00+00:00")
        _leave_dates(monkeypatch, {
            str(tmp_path / "late.md"): (False, _day(9)),
            str(tmp_path / "early.md"): (False, _day(5)),
            "/pane-order/also-leaves.md": (False, _day(7)),
        })

        pane = view.pane_for_thread(parent)

        assert [n.get("key", n.get("id")) for n in pane["nodes"]] == [
            stays["id"], f"pin-order:{tmp_path}", middle["id"],
        ]
        group = _group_of(pane)
        assert [c["id"] for c in group["children"]] == [late["id"], early["id"]]

    def test_a_pinned_child_places_its_group_with_the_pinned_rows(
        self, tmp_path, monkeypatch,
    ):
        db = get_db()
        parent = make_session(db, prefix="group-pinned")
        _register_provider(monkeypatch, tmp_path)
        pinned = _register(db, parent, "notes.md", path=str(tmp_path / "notes.md"))
        pinning.update_pinned(pinned["id"], pinned=True, parent_thread_id=parent, db=db)
        _age(db, pinned["id"], "2020-01-01T00:00:00+00:00")
        _register(db, parent, "sibling.md", path=str(tmp_path / "sibling.md"))
        fresh = _register(db, parent, "fresh.md")

        pane = view.pane_for_thread(parent)

        assert pane["nodes"][0]["key"] == f"pin-order:{tmp_path}"
        assert pane["nodes"][1]["id"] == fresh["id"]

    def test_a_group_holds_its_leaving_children_below_its_keeping_ones(
        self, tmp_path, monkeypatch,
    ):
        db = get_db()
        parent = make_session(db, prefix="group-mixed")
        _register_provider(monkeypatch, tmp_path)
        stays = _register(db, parent, "faq.md", path=str(tmp_path / "faq.md"))
        leaving = _register(db, parent, "draft.md", path=str(tmp_path / "draft.md"))
        _age(db, stays["id"], "2020-01-01T00:00:00+00:00")
        _leave_dates(monkeypatch, {str(tmp_path / "draft.md"): (False, _day(3))})

        group = _group_of(view.pane_for_thread(parent))

        assert [c["id"] for c in group["children"]] == [stays["id"], leaving["id"]]


def _day(ahead: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=ahead)).isoformat()


def _removed_artifact(db, parent: str, name: str, tmp_path):
    """One registered file the pane can show, so its removal is recorded for it."""
    path = str(tmp_path / name)
    models.register_artifact(
        integration="local", type="document", external_id=path, path=path,
        parent_thread_id=parent, retention="ephemeral", db=db,
    )
    record_removal(path, owner_thread_id=parent, is_folder=False, db=db,
                   now=datetime.now(timezone.utc))
    return path


class TestDeletedGroupLast:
    """FK7: what cleanup removed shows as a collapsed group at the end."""

    def test_nothing_left_means_no_group_at_all(self):
        db = get_db()
        parent = make_session(db, prefix="deleted-none")
        _register(db, parent, "notes.md")

        pane = view.pane_for_thread(parent)

        assert [n for n in pane["nodes"] if n.get("key") == pane_layout.DELETED_GROUP_KEY] == []

    def test_the_group_is_named_and_last_with_the_day_each_entry_left(
        self, tmp_path,
    ):
        db = get_db()
        parent = make_session(db, prefix="deleted-group")
        fresh = _register(db, parent, "current.md")
        older_day, newest_day = _day(-9), _day(-2)
        first = _removed_artifact(db, parent, "scratch-numbers.csv", tmp_path)
        db.execute("UPDATE file_removals SET removed_at=?", (older_day,))
        db.commit()
        later = _removed_artifact(db, parent, "old-agenda.md", tmp_path)
        db.execute("UPDATE file_removals SET removed_at=?", (newest_day,))
        db.commit()

        pane = view.pane_for_thread(parent)

        group = pane["nodes"][-1]
        assert group["key"] == pane_layout.DELETED_GROUP_KEY
        assert group["label"] == pane_layout.DELETED_GROUP_LABEL
        assert group["file_count"] == 2
        assert group["attention"] is False
        assert _artifact_ids(pane) == [fresh["id"]]
        assert [c["kind"] for c in group["children"]] == ["removed", "removed"]
        # Most recent day first, the order cleanup's own record keeps.
        assert [c["name"] for c in group["children"]] == ["old-agenda.md", "scratch-numbers.csv"]
        assert group["children"][0]["id"] == f"{later}|{newest_day}"
        assert group["children"][0]["removed_at"] == newest_day
        assert group["children"][1]["path"] == first

    def test_a_removal_older_than_thirty_days_is_not_shown(self, tmp_path):
        db = get_db()
        parent = make_session(db, prefix="deleted-stale")
        path = str(tmp_path / "gone.md")
        stale = _day(-31)
        row = db.execute(
            "INSERT INTO file_removals(path,removed_at,owner_thread_id,is_folder,artifact_id) "
            "VALUES (?,?,?,?,?) RETURNING id",
            (path, stale, parent, 0, None),
        ).fetchone()
        db.execute("INSERT INTO file_removal_panes(removal_id,thread_id) VALUES (?,?)",
                   (row["id"], parent))
        db.commit()

        pane = view.pane_for_thread(parent)

        assert [n for n in pane["nodes"] if n.get("key") == pane_layout.DELETED_GROUP_KEY] == []

    def test_a_folder_that_left_is_a_row_like_a_file(self, tmp_path):
        db = get_db()
        parent = make_session(db, prefix="deleted-folder")
        folder = tmp_path / "session-work"
        folder.mkdir()
        models.register_artifact(integration="local", type="document", external_id=str(folder),
                                 path=str(folder), parent_thread_id=parent,
                                 retention="ephemeral", db=db)
        record_removal(folder, owner_thread_id=parent, is_folder=True,
                       db=db, now=datetime.now(timezone.utc))

        group = view.pane_for_thread(parent)["nodes"][-1]

        assert group["key"] == pane_layout.DELETED_GROUP_KEY
        assert group["children"][0]["is_folder"] is True
        assert group["children"][0]["name"] == "session-work"
