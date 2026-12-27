from __future__ import annotations

import logging

import pytest

from tests.registry_helpers import make_thread


@pytest.fixture
def header_scope(isolated_db):
    from infra.database import get_db

    db = get_db()
    db.execute(
        "INSERT INTO projects (id,name,path,status,created_at,updated_at) "
        "VALUES ('project-alpha','Alpha','projects/alpha','active','t','t')",
    )
    lanes = {
        title: make_thread(db, project_id="project-alpha", title=title, prefix=prefix)
        for title, prefix in (
            ("Context & Memory", "memory"),
            ("Drawings & Archivists", "documents"),
            ("Concert Curators II", "conductor"),
        )
    }
    worker = make_thread(db, project_id="project-alpha", title="Worker", prefix="worker")
    lanes["Agent Schedules"] = make_thread(
        db, project_id="project-alpha", title="Agent Schedules", prefix="schedules",
    )
    db.execute("UPDATE threads SET id='d14f7206' WHERE id=?", (lanes["Agent Schedules"],))
    lanes["Agent Schedules"] = "d14f7206"
    db.execute(
        "UPDATE threads SET agent_enabled=1 WHERE id IN (?,?,?,?)", tuple(lanes.values()),
    )
    db.execute(
        "UPDATE projects SET conductor_thread_id=? WHERE id='project-alpha'",
        (lanes["Concert Curators II"],),
    )
    db.commit()
    return {"db": db, "worker": worker, **lanes}


def _resolve(scope, value: str) -> str | None:
    from registry.shared_owner_header import resolve_header_owner

    return resolve_header_owner(value, "project-alpha", scope["db"])


def test_header_shapes_written_in_the_workspace_resolve_to_one_lane(header_scope):
    memory = header_scope["Context & Memory"]
    documents = header_scope["Drawings & Archivists"]
    conductor = header_scope["Concert Curators II"]
    worker = header_scope["worker"]
    cases = {
        f"Context & Memory ({memory})": memory,
        f"Context & Memory (`{memory}`)": memory,
        "Context & Memory": memory,
        f"Context & Memory (`{memory}`); worker `{worker}`": memory,
        f"Context & Memory ({memory}); written by temporary research worker {worker}": memory,
        f"Context & Memory (`{memory}`), plan node c9e96d2d": memory,
        "Context & Memory (audit by temporary worker dbf2e9ed)": memory,
        "Drawings & Archivists. Picture Exhibition accepts the shell parts.": documents,
        f"Concert Curators II (`{conductor}`). **Status:** current.": conductor,
        "conductor": conductor,
        f"Plans repair thread `{memory}`": memory,
        "Schedules lane d14f7206": "d14f7206",
    }
    assert {value: _resolve(header_scope, value) for value in cases} == cases


def test_header_naming_no_or_several_lanes_resolves_to_none(header_scope):
    memory = header_scope["Context & Memory"]
    documents = header_scope["Drawings & Archivists"]
    for value in (
        "DESIGN",
        "<agent or thread>",
        "Claude (this plan, its execution, and its delivery)",
        f"Context & Memory ({memory}) and Drawings & Archivists ({documents})",
    ):
        assert _resolve(header_scope, value) is None, value


def test_startup_failure_in_one_scope_does_not_skip_the_next(tmp_path, monkeypatch, caplog):
    from registry import shared_ownership_assignment as assignment

    class StartupDb:
        def execute(self, _sql):
            return ({"id": "project-a"}, {"id": "project-b"})

        def close(self):
            pass

    calls = []

    def apply(_workspace, project_id, *, apply, db):
        calls.append(project_id)
        if project_id == "project-a":
            raise ValueError("shared ownership assignment has unassignable files: x")

    monkeypatch.setattr(assignment, "get_db", StartupDb)
    monkeypatch.setattr(assignment, "conductor_adopts_unowned", lambda *_a, **_k: False)
    monkeypatch.setattr(assignment, "apply_shared_ownership", apply)
    with caplog.at_level(logging.ERROR, logger=assignment.logger.name):
        assignment.run_startup_assignment(tmp_path)
    assert calls == [None, "project-a", "project-b"]
    assert "failed for scope project-a" in caplog.text
