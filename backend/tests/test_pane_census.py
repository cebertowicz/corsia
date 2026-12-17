"""TEMPORARY with registry/pane_census.py: the census counts exactly the rows file lists show."""

from __future__ import annotations

import pytest

from infra import config
from infra.database import get_db
from infra.platform_paths import WorkspaceSelection
from plans import service as plans
from registry import models, pane_census, pinning, view
from tests.registry_helpers import make_session

_PROJECT = "workspace://ws-1/projects/alpha"
_OLD = "2020-01-01T00:00:00"
_AGES = (".<7d", ".7-30d", ".>=30d")


@pytest.fixture()
def db(isolated_db, tmp_path, monkeypatch):
    workspace = (tmp_path / "workspace").resolve()
    (workspace / "projects" / "alpha").mkdir(parents=True)
    monkeypatch.setattr(config, "WORKSPACE", workspace)
    monkeypatch.setattr(
        config, "WORKSPACE_SELECTION",
        WorkspaceSelection(workspace_id="ws-1", root=workspace, name="Test workspace"),
    )
    connection = get_db()
    connection.execute(
        "INSERT INTO projects (id,name,path,created_at,updated_at) VALUES (?,?,?,'t0','t0')",
        ("alpha", "alpha", _PROJECT),
    )
    connection.commit()
    return connection


def _row(db, thread_id: str, name: str, *, node_id: str | None = None,
         created: str | None = None, **identity) -> dict:
    fields = {
        "integration": "workspace", "type": "document",
        "external_id": f"{_PROJECT}/.threads/{thread_id}/{name}",
        "path": f"/tmp/{thread_id}/{name}",
        "retention": "durable", "metadata": {"zone": "workspace"},
    }
    fields.update(identity)
    artifact = models.register_artifact(parent_thread_id=thread_id, title=name, db=db, **fields)
    if node_id is not None:
        db.execute(
            "UPDATE artifact_registrations SET origin_plan_node_id=? "
            "WHERE artifact_id=? AND parent_thread_id=?",
            (node_id, artifact["id"], thread_id),
        )
    if created is not None:
        db.execute(
            "UPDATE artifact_registrations SET created_at=? "
            "WHERE artifact_id=? AND parent_thread_id=?",
            (created, artifact["id"], thread_id),
        )
    db.commit()
    return artifact


def _seed(db) -> tuple[str, str]:
    chat = make_session(db, prefix="chat")
    worker = make_session(db, prefix="worker")
    db.execute("UPDATE threads SET parent_thread_id=? WHERE id=?", (chat, worker))
    db.commit()
    plan = plans.ensure_plan("thread", chat, db=db)
    open_node = plans.add_node(plan.id, kind="task", title="Write", acceptance_criteria="Done", db=db)

    pinned = _row(db, chat, "pinned.md")
    pinning.update_pinned(pinned["id"], pinned=True, parent_thread_id=chat, db=db)
    _row(db, chat, "old-taskless.md", created=_OLD)
    _row(db, chat, "new-taskless.md")
    _row(db, chat, "open-task.md", node_id=open_node.id)
    _row(db, chat, "gone-task.md", node_id="node-that-was-deleted", created=_OLD)
    hidden = _row(db, chat, "hidden.md")
    db.execute(
        "UPDATE artifact_registrations SET surfacing='settled' WHERE artifact_id=?",
        (hidden["id"],),
    )
    db.commit()
    _row(db, worker, "worker-taskless.md")
    return chat, worker


def test_census_classes_every_visible_row_once_and_skips_hidden_rows(db):
    chat, worker = _seed(db)

    counts = pane_census.count(db)

    shown = len(view._artifacts_for_thread(db, chat)) + len(view._artifacts_for_thread(db, worker))
    classed = sum(value for key, value in counts.items() if key.endswith(_AGES))
    assert classed == shown == 6
    assert counts["pinned.<7d"] == 1
    assert counts["taskless_chat.>=30d"] == 1
    assert counts["taskless_chat.<7d"] == 1
    assert counts["task_open.<7d"] == 1
    assert counts["task_ended.>=30d"] == 1
    assert counts["taskless_worker.<7d"] == 1
    assert counts["threads"] == 2
    assert counts["thread_max"] == 5
    assert counts["threads_ge_50"] == 0
    # The open check stats hidden owner rows too, so it counts one more than the list shows.
    assert counts["reconcile_total"] == 7
    assert counts["reconcile_thread_max"] == 6


def test_census_splits_unseen_threads_and_open_pull_requests_by_repository(db):
    chat, _ = _seed(db)
    gone = make_session(db, prefix="gone")
    _row(db, gone, "left-behind.md")
    db.execute("UPDATE threads SET lifecycle_state='archived' WHERE id=?", (gone,))
    db.commit()
    for number in (7, 8):
        _row(db, chat, f"pr-{number}", integration="github", type="pull-request",
             external_id=f"acme/app#{number}", path=None, metadata={})
    _row(db, chat, "pr-9", integration="github", type="pull-request",
         external_id="acme/site#9", path=None, metadata={})

    counts = pane_census.count(db)

    # The archived thread's row is counted in its class and again as unseen; nothing else is unseen.
    assert counts["taskless_chat.<7d"] == 2
    assert {key: value for key, value in counts.items() if key.startswith("unseen.")} == {
        "unseen.taskless_chat": 1,
    }
    assert counts["open_pr.<7d"] == 3
    assert {key: value for key, value in counts.items() if key.startswith("open_pr_repo.")} == {
        "open_pr_repo.acme/app": 2, "open_pr_repo.acme/site": 1,
    }


def _delivery(db, delivery_id: str, repo: str, action: str, status: str, created_at: str) -> None:
    db.execute(
        "INSERT INTO webhook_deliveries (id,event_type,action,delivery_id,repo,payload_hash,status,created_at)"
        " VALUES (?,'pull_request',?,?,?,'h',?,?)",
        (f"row-{delivery_id}", action, delivery_id, repo, status, created_at),
    )
    db.commit()


def test_census_lists_open_pull_requests_and_whether_their_webhooks_arrive(db):
    from datetime import UTC, datetime, timedelta

    chat, worker = _seed(db)
    pr = {"integration": "github", "type": "pull-request", "path": None, "metadata": {}}
    _row(db, chat, "pr-12", external_id="acme/app#12", **pr)
    _row(db, chat, "pr-8", external_id="acme/app#8", **pr)
    shared = _row(db, worker, "pr-8", external_id="acme/app#8", **pr)
    # One pull request on two lists: the worker's row counts as its own, not a subscriber.
    db.execute(
        "UPDATE artifact_registrations SET relationship_state=("
        " SELECT relationship_state FROM artifact_registrations WHERE artifact_id=? AND parent_thread_id=?)"
        " WHERE artifact_id=? AND parent_thread_id=?",
        (shared["id"], chat, shared["id"], worker),
    )
    db.commit()
    _row(db, chat, "pr-9", external_id="acme/site#9", **pr)
    now = datetime.now(UTC)
    recent = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _delivery(db, "d-1", "Acme/App", "closed", "dispatched", recent)
    _delivery(db, "d-2", "acme/app", "opened", "dispatched", recent)
    _delivery(db, "gh-poll:d-3", "acme/app", "closed", "dispatched", recent)  # polled, not a webhook
    _delivery(db, "d-4", "acme/site", "closed", "dispatched", "2020-01-01T00:00:00Z")  # too old

    counts = pane_census.count(db)

    assert counts["open_pr_repo.acme/app"] == 3
    assert counts["open_pr_prs.acme/app"] == 2
    assert counts["open_pr_numbers.acme/app"] == "8,12"
    assert counts["open_pr_numbers.acme/site"] == "9"
    assert counts["pr_webhooks_30d.acme/app"] == 2
    assert counts["pr_webhook_last_30d.acme/app"] == recent[:10]
    assert counts["pr_closed_7d.acme/app"] == 1
    assert counts["pr_closed_7d.acme/app.dispatched"] == 1
    assert counts["pr_webhooks_30d.acme/site"] == 0
    assert counts["pr_webhook_last_30d.acme/site"] == "none"
    assert counts["pr_closed_7d.acme/site"] == 0


def test_census_line_holds_counts_only(db):
    from loguru import logger

    chat, _ = _seed(db)
    lines: list[str] = []
    sink = logger.add(lines.append, level="INFO", format="{name} {message}")
    try:
        pane_census.log_census()
    finally:
        logger.remove(sink)

    census = [line for line in lines if "pane_census:" in line]
    assert len(census) == 1
    assert census[0].startswith("registry.pane_census pane_census: elapsed_ms=")
    assert chat not in census[0]
    assert ".md" not in census[0]


def test_census_line_puts_number_lists_after_every_count(db, monkeypatch):
    from loguru import logger

    counts = {
        "open_pr_numbers.acme/app": "8,12",
        "open_pr_prs.acme/app": 2,
        "open_pr_numbers.acme/site": "9",
        "pr_webhooks_30d.acme/site": 0,
        "threads": 1,
    }
    monkeypatch.setattr(pane_census, "count", lambda _db: counts)
    lines: list[str] = []
    sink = logger.add(lines.append, level="INFO", format="{message}")
    try:
        pane_census.log_census()
    finally:
        logger.remove(sink)

    census = next(line for line in lines if "pane_census:" in line)
    keys = [field.split("=", 1)[0] for field in census.split()[2:]]
    assert keys == [
        "open_pr_prs.acme/app",
        "pr_webhooks_30d.acme/site",
        "threads",
        "open_pr_numbers.acme/app",
        "open_pr_numbers.acme/site",
    ]


def test_census_failure_never_stops_startup(db, monkeypatch):
    def broken(_db):
        raise RuntimeError("boom")

    monkeypatch.setattr(pane_census, "count", broken)
    pane_census.log_census()


async def test_startup_schedules_the_census_on_the_bulk_lane_and_does_not_wait(monkeypatch):
    import asyncio
    import threading

    import app_startup_runtime
    import infra.app_loop as app_loop

    monkeypatch.setattr(app_loop, "_LOOP", asyncio.get_running_loop())
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    ran_on: list[str] = []

    def blocked_census():
        ran_on.append(threading.current_thread().name)
        started.set()
        release.wait(timeout=10)
        finished.set()

    # A hang guard, not a latency budget: about 5 s (100 polls of 0.05 s) is
    # generous for a loaded CI runner, and shorter than blocked_census's 10 s
    # release timeout, so a stuck scan fails the test rather than passing late.
    async def wait_for(event: threading.Event) -> bool:
        for _ in range(100):
            if event.is_set():
                return True
            await asyncio.sleep(0.05)
        return event.is_set()

    monkeypatch.setattr(pane_census, "log_census", blocked_census)

    # Scheduling returns before the scan runs, so startup never waits on it.
    app_startup_runtime._schedule_pane_census()
    try:
        assert await wait_for(started)
        assert ran_on[0].startswith("db-bulk")
        assert not finished.is_set()
    finally:
        release.set()  # never leave a shared bulk-lane thread blocked
    assert await wait_for(finished)
