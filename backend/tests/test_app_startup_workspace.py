from __future__ import annotations

from types import SimpleNamespace


def _quiet_startup(monkeypatch, calls: list) -> None:
    from core import system_projection
    from infra import guidance_git
    from registry import shared_ownership_assignment

    monkeypatch.setattr(
        system_projection, "ensure_system_projection", lambda path: calls.append(("projection", path)),
    )
    monkeypatch.setattr(
        guidance_git, "startup_sweep", lambda path: calls.append(("sweep", path)),
    )
    monkeypatch.setattr(
        shared_ownership_assignment,
        "run_startup_assignment",
        lambda path: calls.append(("assignment", path)),
    )


def test_workspace_startup_runs_projection_sweep_then_assignment(tmp_path, monkeypatch):
    from app_startup_workspace import initialize_workspace

    calls: list = []
    _quiet_startup(monkeypatch, calls)
    initialize_workspace(tmp_path, SimpleNamespace(exception=lambda *_a: None))
    assert calls == [
        ("projection", tmp_path),
        ("sweep", tmp_path),
        ("assignment", tmp_path),
    ]


def test_workspace_startup_logs_assignment_failure_without_blocking(tmp_path, monkeypatch):
    from registry import shared_ownership_assignment
    from app_startup_workspace import initialize_workspace

    messages = []
    _quiet_startup(monkeypatch, [])

    def fail(_path):
        raise RuntimeError("assignment failed")

    monkeypatch.setattr(shared_ownership_assignment, "run_startup_assignment", fail)
    initialize_workspace(tmp_path, SimpleNamespace(exception=messages.append))
    assert messages == [
        "shared ownership assignment startup pass failed; retrying next start"
    ]


def test_workspace_startup_runs_every_step_in_order(tmp_path, monkeypatch):
    from app_startup_workspace import initialize_workspace
    from memory import knowledge_header_repair
    from plans import public

    calls: list = []
    _quiet_startup(monkeypatch, calls)
    monkeypatch.setattr(
        knowledge_header_repair, "run_startup_repair",
        lambda: calls.append(("header_repair", None)),
    )
    monkeypatch.setattr(
        public, "run_plan_cap_startup_spill", lambda: calls.append(("plan_cap", None)),
    )
    initialize_workspace(tmp_path, SimpleNamespace(exception=lambda *_a: None))
    assert [name for name, _path in calls] == [
        "projection", "sweep", "header_repair", "assignment", "plan_cap",
    ]
