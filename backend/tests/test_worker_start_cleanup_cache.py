"""Cleanup resolves each surviving worker owner's root once per delete."""

import json
import sqlite3


def test_delete_cleanup_reuses_roots_for_siblings(monkeypatch, tmp_path):
    from api import thread_deletion
    from automation import worker_inputs

    calls = []
    removed = []

    def owner_root(owner, project, db):
        calls.append((owner, project))
        return tmp_path / owner

    monkeypatch.setattr(worker_inputs, "owner_root", owner_root)
    monkeypatch.setattr(worker_inputs, "remove_empty_start_dirs", lambda paths: removed.extend(paths))
    monkeypatch.setattr(thread_deletion.database, "get_db", lambda: sqlite3.connect(":memory:"))
    records = [
        (worker, owner, "project", "untrusted", json.dumps([str(tmp_path / owner / "workers" / number)]))
        for worker, owner, number in (("a", "first", "1"), ("b", "first", "2"), ("c", "second", "3"))
    ]

    thread_deletion._remove_worker_start_records(records)
    assert calls == [("first", "project"), ("second", "project")]
    assert removed == [tmp_path / owner / "workers" / number for _, owner, number in (
        ("a", "first", "1"), ("b", "first", "2"), ("c", "second", "3")
    )]


def test_missing_root_is_looked_up_once_for_siblings(monkeypatch):
    from automation import worker_inputs
    from subagents.cc_runtime_helpers import CCWorkingDirMissing

    calls = []

    def missing(owner, project, db):
        calls.append((owner, project))
        raise CCWorkingDirMissing("", project)

    monkeypatch.setattr(worker_inputs, "owner_root", missing)
    db = sqlite3.connect(":memory:")
    roots = {}
    try:
        for worker in ("a", "b"):
            row = (worker, "owner", "project", "untrusted", '["/tmp/1"]')
            assert worker_inputs.worker_start_dirs_from_record(db, row, roots) == []
    finally:
        db.close()
    assert calls == [("owner", "project")]
