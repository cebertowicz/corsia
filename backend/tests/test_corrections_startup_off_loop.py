"""The corrections classifier's two startup disk steps run off the loop's thread.

``recover_interrupted_install`` (path checks, maybe a rename) and the staging
cleanup (a check and maybe a folder-tree delete) both touch the disk; at every
server start they must not block the main event loop. Their order is unchanged:
the restore finishes before the step that verifies the folder it may replace,
and the cleanup runs before the worker's activation-notice retry and scan.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

from fastapi import FastAPI


def _fresh_worker(monkeypatch, tmp_path):
    from jobs import corrections_realtime

    fresh = corrections_realtime.CorrectionsWorker()
    monkeypatch.setattr(corrections_realtime, "WORKER", fresh)
    monkeypatch.setenv("CORSIA_CORRECTIONS_ASSET_DIR", str(tmp_path / "assets"))
    return fresh


async def test_startup_runtime_restores_the_interrupted_install_off_the_loop_thread(
    monkeypatch, tmp_path
):
    """The restore runs in a thread and finishes before the classifier reconcile is scheduled."""
    import app_lifecycle
    import app_startup_runtime
    import core.corrections_asset_download as asset_download
    from test_app_lifecycle_shutdown import _isolate_lifespan

    _isolate_lifespan(monkeypatch)
    # An interrupted swap: the parked version is on disk, the live root is gone.
    root = tmp_path / "assets" / "corrections-classifier"
    previous = tmp_path / "assets" / ".corrections-classifier.previous"
    previous.mkdir(parents=True)
    monkeypatch.setenv("CORSIA_CORRECTIONS_ASSET_DIR", str(root))

    events: list[tuple[str, int]] = []
    real_recover = asset_download.recover_interrupted_install

    def record_recover():
        events.append(("recover", threading.get_ident()))
        return real_recover()

    monkeypatch.setattr(asset_download, "recover_interrupted_install", record_recover)

    def record_schedule():
        events.append(("schedule", threading.get_ident()))

    monkeypatch.setattr(app_startup_runtime, "_schedule_current_corrections_classifier", record_schedule)

    async with app_lifecycle.lifespan(FastAPI()):
        pass

    steps = [name for name, _ in events]
    assert steps == ["recover", "schedule"]
    # The restore did the real work — the parked version is back — and did it
    # off the thread the event loop runs on.
    assert root.is_dir()
    assert dict(events)["recover"] != threading.get_ident()


async def test_startup_cleanup_runs_off_the_loop_thread_before_the_scan(monkeypatch, tmp_path):
    from jobs import corrections_realtime

    worker = _fresh_worker(monkeypatch, tmp_path)
    order: list[tuple[str, int]] = []

    def record_cleanup(_root):
        order.append(("cleanup", threading.get_ident()))

    async def record_retry():
        order.append(("retry", 0))

    async def record_run():
        order.append(("run", 0))

    monkeypatch.setattr(corrections_realtime, "cleanup_staging", record_cleanup)
    monkeypatch.setattr(corrections_realtime, "retry_pending_activation_notice", record_retry)
    monkeypatch.setattr(worker, "run", record_run)

    corrections_realtime.startup_scan()
    task = worker.task
    await asyncio.wait_for(task, timeout=5.0)

    steps = [name for name, _ in order]
    assert steps == ["cleanup", "retry", "run"]
    assert dict(order)["cleanup"] != threading.get_ident()


async def test_a_cleanup_error_is_logged_and_the_scan_still_runs(monkeypatch, tmp_path):
    from jobs import corrections_realtime

    worker = _fresh_worker(monkeypatch, tmp_path)
    logged: list[tuple[str, str]] = []
    order: list[str] = []

    def fail_cleanup(_root):
        raise OSError("staging folder unreadable")

    def record(level):
        def _log(message, *args, **kwargs):
            logged.append((level, message))

        return _log

    monkeypatch.setattr(
        corrections_realtime,
        "logger",
        SimpleNamespace(
            exception=record("exception"),
            info=record("info"),
            warning=record("warning"),
            debug=record("debug"),
        ),
    )

    async def record_retry():
        order.append("retry")

    async def record_run():
        order.append("run")

    monkeypatch.setattr(corrections_realtime, "cleanup_staging", fail_cleanup)
    monkeypatch.setattr(corrections_realtime, "retry_pending_activation_notice", record_retry)
    monkeypatch.setattr(worker, "run", record_run)

    corrections_realtime.startup_scan()
    await asyncio.wait_for(worker.task, timeout=5.0)

    assert ("exception", "corrections staging cleanup failed; the scan runs anyway") in logged
    assert order == ["retry", "run"]
