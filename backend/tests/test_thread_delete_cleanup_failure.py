"""A post-commit cleanup failure cannot strand a thread close."""

import pytest


@pytest.mark.asyncio
async def test_cleanup_failure_finishes_close_and_returns_success(isolated_db, monkeypatch, tmp_path):
    from api import thread_deletion
    from automation.managed_process_events import on_background_transition
    from host_access import processes
    from infra.database import get_db

    db = get_db()
    try:
        db.execute(
            "INSERT INTO threads (id,user_id,agent_enabled,model,created_at,updated_at) "
            "VALUES ('root','user',0,'native/test','t','t')"
        )
        db.commit()
    finally:
        db.close()

    owner = processes.ProcessOwner(runtime_dir=tmp_path / "runtime")
    owner.configure_transition_callback(on_background_transition)
    monkeypatch.setattr(processes, "PROCESS_OWNER", owner)

    async def quiesce(_thread_id, *, user_id):
        return {}

    def fail_cleanup(_records):
        raise RuntimeError("cleanup failed")

    monkeypatch.setattr(thread_deletion.runtime_boundary, "quiesce_thread_runtimes", quiesce)
    monkeypatch.setattr(thread_deletion, "_remove_worker_start_records", fail_cleanup)
    assert await thread_deletion.delete_owned_thread("root", "user", []) == "ok"
    assert owner._closing_threads == set()
    db = get_db()
    try:
        assert db.execute("SELECT 1 FROM threads WHERE id='root'").fetchone() is None
    finally:
        db.close()
