"""The mock E2E backend skips startup's library index read and own-login lookup."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import importlib

import pytest

# A guard against a hang, not a budget: a replaced startup step returns at once,
# so anything past this left the real one running.
_HANG_GUARD_SECONDS = 5.0


@pytest.fixture
def e2e_app_module(tmp_path, monkeypatch):
    """``e2e_app`` imported against disposable roots, never production state."""
    state, workspace = tmp_path / "state", tmp_path / "workspace"
    state.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("CORSIA_STATE_DIR", str(state))
    monkeypatch.setenv("CORSIA_WORKSPACE", str(workspace))
    monkeypatch.setenv("CORSIA_TEST_MODE", "1")
    monkeypatch.setenv("CORSIA_E2E_MOCK", "1")
    monkeypatch.setenv("CORSIA_ANALYTICS_DISABLE", "1")
    return importlib.import_module("e2e_app")


@pytest.fixture
def recorded_startup_calls(monkeypatch):
    """Stand-ins for the two startup steps that reach outside, as startup sees them."""
    import app_startup_runtime

    calls: list[str] = []

    async def _recorded_refresh_loop() -> None:
        calls.append("library_refresh_loop")

    async def _recorded_own_login() -> None:
        calls.append("_start_github_ownership_refresh")

    monkeypatch.setattr(app_startup_runtime, "library_refresh_loop", _recorded_refresh_loop)
    monkeypatch.setattr(app_startup_runtime, "_start_github_ownership_refresh", _recorded_own_login)
    return calls


async def test_the_lifespan_stops_both_startup_calls_that_reach_outside(
    e2e_app_module, recorded_startup_calls, monkeypatch
):
    """Startup's library index read and own-login lookup are replaced inside the lifespan.

    Both names are replaced by the lifespan itself: without it the recorded
    stand-ins below run, which is what startup would have called.
    """
    import app_startup_runtime

    @asynccontextmanager
    async def _no_production_startup(_app):
        # The point of this test is what the E2E lifespan patches around startup,
        # so the production lifespan's own work stays out of it.
        yield

    monkeypatch.setattr(e2e_app_module.production_app.router, "lifespan_context", _no_production_startup)
    monkeypatch.setattr(e2e_app_module, "seed_mock_catalog", lambda: None)

    async with e2e_app_module._lifespan(e2e_app_module.app):
        await asyncio.wait_for(app_startup_runtime.library_refresh_loop(), timeout=_HANG_GUARD_SECONDS)
        await asyncio.wait_for(
            app_startup_runtime._start_github_ownership_refresh(), timeout=_HANG_GUARD_SECONDS
        )

    assert recorded_startup_calls == [], (
        f"the mock E2E backend reached outside at startup: {recorded_startup_calls}"
    )
