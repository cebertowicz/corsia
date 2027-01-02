from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path

import pytest
from auth_fixtures import OWNER_TOKEN

from tests.project_ref_helpers import project_ref, select_workspace

_TOKEN = OWNER_TOKEN


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@pytest.fixture
def workspace_context_setting():
    """Put the workspace's saved context list back as the test found it."""
    from infra.database import get_db

    db = get_db()
    try:
        row = db.execute("SELECT value, updated_at FROM settings WHERE key = 'workspace_context'").fetchone()
    finally:
        db.close()
    yield
    db = get_db()
    try:
        db.execute("DELETE FROM settings WHERE key = 'workspace_context'")
        if row is not None:
            db.execute(
                "INSERT INTO settings (key, value, updated_at) VALUES ('workspace_context', ?, ?)",
                (row["value"], row["updated_at"]),
            )
        db.commit()
    finally:
        db.close()


def _create_body(client, scope: str) -> dict:
    name = f"{_unique('unowned')}.md"
    if scope == "workspace":
        return {"scope": scope, "path": f"context/{name}", "content": "# note\n"}
    resp = client.post(f"/api/threads?token={_TOKEN}", json={"title": _unique("ctx-unowned")})
    assert resp.status_code == 200, resp.text
    return {"scope": scope, "thread_id": resp.json()["thread_id"], "path": name, "content": "# note\n"}


def _context_state(body: dict) -> tuple[list[str], int]:
    """The saved context list for the body's target, and how many context changes are on record."""
    from core.workspace_context_sources import workspace_context_configured_files
    from infra import config
    from infra.database import get_db

    db = get_db()
    try:
        if body["scope"] == "workspace":
            files = workspace_context_configured_files(db=db, workspace=config.WORKSPACE)
        else:
            row = db.execute("SELECT bootloader_files FROM threads WHERE id = ?", (body["thread_id"],)).fetchone()
            files = json.loads(row["bootloader_files"] or "[]")
        events = db.execute("SELECT COUNT(*) FROM context_bootloader_events").fetchone()[0]
        return files, events
    finally:
        db.close()


class TestContextBootloaderManagement:
    def test_http_context_change_cannot_claim_task_actor(self, integration_client):
        actor = integration_client.post(
            f"/api/threads?token={_TOKEN}",
            json={"title": _unique("ctx-claimed-actor")},
        )
        target = integration_client.post(
            f"/api/threads?token={_TOKEN}",
            json={"title": _unique("ctx-claimed-target")},
        )
        assert actor.status_code == target.status_code == 200

        changed = integration_client.post(
            f"/api/context/bootloader/file?token={_TOKEN}",
            json={
                "scope": "thread",
                "thread_id": target.json()["thread_id"],
                "actor_session_id": actor.json()["thread_id"],
                "path": "claimed-actor.md",
                "content": "# claimed actor\n",
            },
        )

        assert changed.status_code == 422

    def test_workspace_create_and_legacy_global_remove_share_settings_source_truth(self, integration_client):
        from infra.database import get_db
        from infra.time import utc_now_iso

        db = get_db()
        try:
            original_setting = db.execute(
                "SELECT value FROM settings WHERE key = ?",
                ("workspace_context",),
            ).fetchone()
            original_value = original_setting["value"] if original_setting else None
            workspace_setting = db.execute(
                "SELECT value FROM settings WHERE key = ?",
                ("workspace_context",),
            ).fetchone()
            original_workspace_value = workspace_setting["value"] if workspace_setting else None
        finally:
            db.close()

        name = f"context/{_unique('workspace')}.md"
        try:
            created = integration_client.post(
                f"/api/context/bootloader/file?token={_TOKEN}",
                json={"scope": "workspace", "path": name, "content": "# workspace\n"},
            )
            assert created.status_code == 200, created.text
            created_body = created.json()
            assert created_body["scope"] == "workspace"
            assert created_body["stored_path"].endswith(name)

            settings = integration_client.get(f"/api/settings?token={_TOKEN}")
            assert settings.status_code == 200, settings.text
            rows = settings.json()["workspace_context_files"]
            assert any(row["path"] == created_body["stored_path"] for row in rows)

            from core.workspace_context_sources import workspace_context_source_entries
            from infra import config
            from registry.instruction_owners import recorded_owner

            db = get_db()
            try:  # the person made it in Settings: it is theirs, and it loads
                assert recorded_owner(Path(created_body["stored_path"]), db=db) == "ui"
                loaded = workspace_context_source_entries(config.WORKSPACE, db=db)
            finally:
                db.close()
            assert [row.inclusion for row in loaded
                    if row.metadata["path"] == created_body["stored_path"]] == ["included"]

            remaining = [
                row["path"]
                for row in rows
                if row["path"] != created_body["stored_path"]
            ]
            removed = integration_client.patch(
                f"/api/context/bootloader?token={_TOKEN}",
                json={"scope": "global", "files": remaining},
            )
            assert removed.status_code == 200, removed.text
            assert removed.json()["scope"] == "workspace"
            assert created_body["stored_path"] not in removed.json()["files"]
        finally:
            db = get_db()
            try:
                if original_value is None:
                    db.execute("DELETE FROM settings WHERE key = ?", ("workspace_context",))
                else:
                    db.execute(
                        "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET "
                        "value = excluded.value, updated_at = excluded.updated_at",
                        ("workspace_context", original_value, utc_now_iso()),
                    )
                if original_workspace_value is None:
                    db.execute("DELETE FROM settings WHERE key = ?", ("workspace_context",))
                else:
                    db.execute(
                        "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET "
                        "value = excluded.value, updated_at = excluded.updated_at",
                        ("workspace_context", original_workspace_value, utc_now_iso()),
                    )
                db.commit()
            finally:
                db.close()

    @pytest.mark.parametrize("scope", ["workspace", "thread"])
    def test_create_keeps_nothing_when_the_file_cannot_be_made_the_persons(
        self, integration_client, monkeypatch, caplog, workspace_context_setting, scope,
    ):
        """Adding the file and making it the person's hold together or not at all.

        The person reads one sentence with its next step; what went wrong is in the log under the
        reference the answer carries, and trying again works.
        """
        from infra.database import get_db
        from registry import service
        from registry.instruction_owners import recorded_owner

        body = _create_body(integration_client, scope)
        before = _context_state(body)
        written: list[str] = []

        def _fails(owner, path, *args, **kwargs):
            written.append(str(path))
            raise RuntimeError("database is locked at /private/path")

        with monkeypatch.context() as patched:
            patched.setattr(service, "register_write_strict", _fails)
            refused = integration_client.post(f"/api/context/bootloader/file?token={_TOKEN}", json=body)

        assert refused.status_code == 500, refused.text
        assert refused.json()["detail"] == "Couldn’t create the file. Try again."
        assert "database is locked" not in refused.text
        assert refused.json()["reference"] in caplog.text and "database is locked" in caplog.text
        assert len(written) == 1 and not Path(written[0]).exists()
        assert _context_state(body) == before
        db = get_db()
        try:
            assert recorded_owner(Path(written[0]), db=db) is None
        finally:
            db.close()

        created = integration_client.post(f"/api/context/bootloader/file?token={_TOKEN}", json=body)
        assert created.status_code == 200, created.text
        db = get_db()
        try:
            assert recorded_owner(Path(created.json()["path"]), db=db) == "ui"
        finally:
            db.close()
        Path(created.json()["path"]).unlink()

    def test_create_leaves_a_file_someone_else_changed_and_says_how_to_add_it(
        self, integration_client, monkeypatch,
    ):
        """The undo removes only what this request wrote; a file that changed since is left alone."""
        from registry import service

        body = _create_body(integration_client, "thread")
        before = _context_state(body)
        written: list[Path] = []

        def _fails_after_another_write(owner, path, *args, **kwargs):
            written.append(Path(str(path)))
            written[0].write_text("# another writer's words\n", encoding="utf-8")
            raise RuntimeError("database is locked")

        monkeypatch.setattr(service, "register_write_strict", _fails_after_another_write)
        refused = integration_client.post(f"/api/context/bootloader/file?token={_TOKEN}", json=body)

        assert refused.status_code == 500, refused.text
        assert refused.json()["detail"] == (
            "Couldn’t add the file to context. It was saved. Use Add existing to add it."
        )
        assert written[0].read_text(encoding="utf-8") == "# another writer's words\n"
        assert _context_state(body) == before
        written[0].unlink()

    def test_project_create_writes_canonical_directory_context(self, integration_client):
        project = integration_client.post(
            f"/api/projects?token={_TOKEN}",
            json={"name": _unique("ctx-project")},
        )
        assert project.status_code == 200, project.text
        pid = project.json()["project"]["id"]
        project_path = Path(project.json()["project"]["path"])

        created = integration_client.post(
            f"/api/context/bootloader/file?token={_TOKEN}",
            json={
                "scope": "project",
                "project_id": pid,
                "path": "NOTES.md",
                "content": "# project ctx\n",
            },
        )
        assert created.status_code == 200, created.text
        assert created.json()["stored_path"] == "context/NOTES.md"
        assert created.json()["path"] == str(
            (project_path / "context" / "NOTES.md").resolve()
        )
        assert created.json()["files"] == [
            "context/PROJECT.md",
            "context/NOTES.md",
            "context/COORDINATION-MODEL.md",
        ]

        detail = integration_client.get(f"/api/projects/{pid}?token={_TOKEN}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["context_files"] == created.json()["files"]
        assert json.loads(detail.json()["bootloader_files"]) == []

    def test_project_attach_rejects_false_arbitrary_selection(self, integration_client):
        project = integration_client.post(
            f"/api/projects?token={_TOKEN}",
            json={"name": _unique("ctx-project-attach")},
        ).json()["project"]
        candidate = Path(project["path"]) / "shared" / "candidate.md"
        candidate.write_text("not canonical")

        attached = integration_client.post(
            f"/api/context/bootloader/attach?token={_TOKEN}",
            json={
                "scope": "project",
                "project_id": project["id"],
                "path": str(candidate),
            },
        )

        assert attached.status_code == 400
        assert "context/" in attached.json()["detail"]

    def test_thread_create_attaches_without_retiring_any_continuation(
        self,
        integration_client,
        monkeypatch,
    ):
        """Task 3: a bootloader change notifies; it never busts the cache.

        The retirement is asserted absent at its own source rather than at the
        API's import, so re-adding it by any route fails this test.
        """
        import thread.runtime_boundary as runtime_boundary
        from infra.database import get_db

        resp = integration_client.post(
            f"/api/threads?token={_TOKEN}",
            json={"title": _unique("ctx-thread")},
        )
        assert resp.status_code == 200, resp.text
        sid = resp.json()["thread_id"]
        retirements: list[str] = []

        async def _fake_retire(thread_id: str, **kwargs):
            retirements.append(thread_id)
            return {}

        monkeypatch.setattr(
            runtime_boundary,
            "retire_harness_continuations",
            _fake_retire,
        )

        created = integration_client.post(
            f"/api/context/bootloader/file?token={_TOKEN}",
            json={
                "scope": "thread",
                "thread_id": sid,
                "path": "thread-context.md",
                "content": "# thread ctx\n",
            },
        )
        assert created.status_code == 200, created.text
        stored = created.json()["stored_path"]
        assert Path(stored).is_absolute()
        # Thread bootloader files root at .threads/{id}/context (durable,
        # dir-scanned) — not the legacy working/{id} scratch.
        assert str(Path(".threads") / sid / "context" / "thread-context.md") in stored
        assert retirements == []

        db = get_db()
        try:
            row = db.execute(
                "SELECT bootloader_files FROM threads WHERE id = ?",
                (sid,),
            ).fetchone()
            events = db.execute(
                "SELECT scope, target_id, action, files_json FROM context_bootloader_events "
                "WHERE scope = 'thread' AND target_id = ?",
                (sid,),
            ).fetchall()
            changes = db.execute(
                "SELECT object_kind,object_id,change_kind,summary,details_json "
                "FROM context_change_journal WHERE object_kind='thread_context' "
                "AND object_id=? ORDER BY seq",
                (sid,),
            ).fetchall()
        finally:
            db.close()

        assert stored in json.loads(row["bootloader_files"])
        assert len(changes) == 1
        assert changes[0]["change_kind"] == "create"
        assert changes[0]["summary"] == "Thread context updated"
        assert stored in json.loads(changes[0]["details_json"])["files"]
        assert events
        assert events[-1]["action"] == "create"
        assert stored in json.loads(events[-1]["files_json"])

    def test_invalid_bootloader_paths_fail_loud(self, integration_client):
        create_resp = integration_client.post(
            f"/api/threads?token={_TOKEN}",
            json={"title": _unique("ctx-invalid")},
        )
        assert create_resp.status_code == 200, create_resp.text
        sid = create_resp.json()["thread_id"]

        for bad in ("/etc/passwd", "../escape.md", "script.py"):
            resp = integration_client.post(
                f"/api/context/bootloader/attach?token={_TOKEN}",
                json={"scope": "thread", "thread_id": sid, "path": bad},
            )
            assert resp.status_code == 400, f"{bad}: {resp.text}"


def test_target_from_body_thread_root_workspace_and_project(monkeypatch, tmp_path):
    """_target_from_body resolves the thread bootloader root to
    .threads/{id}/context under the workspace (no project) and under the project
    planning dir (project-scoped) — the same dir the dir-scan reader uses."""
    import api.context_bootloader as cb
    from infra import config

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT, path TEXT)")
    workspace = tmp_path / "workspace"
    project = workspace / "projects" / "corsia"
    project.mkdir(parents=True)
    monkeypatch.setattr(cb.config, "WORKSPACE", workspace)
    select_workspace(monkeypatch, workspace)
    conn.execute("INSERT INTO projects (id, name, path) VALUES ('p1', 'CORSIA', ?)", (project_ref("corsia"),))

    # Workspace-scoped thread (no project).
    monkeypatch.setattr(cb, "get_thread_for_user", lambda thread_id, uid, db=None: {"project_id": None})
    ws_target = cb._target_from_body({"scope": "thread", "thread_id": "sw"}, conn, "u")
    assert ws_target.root == config.WORKSPACE / ".threads" / "sw" / "context"

    # Project-scoped thread → under the project planning dir (projects/corsia).
    monkeypatch.setattr(cb, "get_thread_for_user", lambda thread_id, uid, db=None: {"project_id": "p1"})
    pj_target = cb._target_from_body({"scope": "thread", "thread_id": "sp"}, conn, "u")
    assert pj_target.root == project / ".threads" / "sp" / "context"
    conn.close()


def test_target_from_body_rejects_unresolved_project_thread(monkeypatch, tmp_path):
    from fastapi import HTTPException
    import api.context_bootloader as cb

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT, path TEXT)")
    conn.execute("INSERT INTO projects (id, name) VALUES ('p1', 'Missing')")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(cb.config, "WORKSPACE", workspace)
    monkeypatch.setattr(cb, "get_thread_for_user", lambda thread_id, uid, db=None: {"project_id": "p1"})

    with pytest.raises(HTTPException, match="unresolved"):
        cb._target_from_body({"scope": "thread", "thread_id": "sp"}, conn, "u")
    conn.close()
