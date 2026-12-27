"""What ``model_catalog`` gives an agent: each model, account and server once, small enough to see whole.

A tool result over ``HARNESS_TOOL_RESULT_BUDGET_TOKENS`` is cut in the middle, so a longer view would
hide models from the agent that has to choose one.
"""
from __future__ import annotations

import hashlib
import json

import pytest

from core.token_estimation import _estimate_tokens
from core.tool_result_projection import HARNESS_TOOL_RESULT_BUDGET_TOKENS
from llm.account_catalog import _apply_locality, _runnable_status
from tools.model_catalog import agent_model_view

VIEW_TOKENS = 3_000  # Leaves a quarter of what an agent sees for installs bigger than the fixture.
RESET = "2026-12-19T00:00:00.017808+00:00"


def _account_id(name: str) -> str:
    return hashlib.md5(name.encode(), usedforsecurity=False).hexdigest()


def _window(kind: str, used: float | None, *, state: str = "reported", resets_at: str | None = RESET) -> dict:
    return {"kind": kind, "observed_at": "2026-12-14T23:04:25.884077+00:00", "resets_at": resets_at,
            "scope_model": None, "source": "discovery", "state": state, "used_percent": used}


def _entry(name: str, *, selected=False, status="ready", reason=None, resets_at=None, windows=()) -> dict:
    return {"account_id": _account_id(name), "selected": selected, "status": status, "status_reason": reason,
            "resets_at": resets_at,
            "usage": {"facts": {"planType": "pro"}, "check": {"outcome": "allowed"}, "windows": list(windows)}}


def _limited(name: str, *, selected=False, windows=()) -> dict:
    return _entry(name, selected=selected, status="unavailable", reason="usage_limited", resets_at=RESET,
                  windows=windows)


def _harness(connection: str, model: str, entries: list[dict], *, levels=("low", "high"), **extra) -> dict:
    selector = f"{connection}/{model}"
    row = {"id": selector, "selector": selector, "litellm_model": selector, "connection": connection,
           "status": "ready", "status_reason": None, "is_local": False, "context_window": 1_000_000,
           "resolved_identity": f"{model}-full-id", **extra,
           "capabilities": {"supports_vision": True, "supports_tools": True, "context_window_max": 258_400,
                            "reasoning_config": {"values": list(levels), "default": "high"}},
           "runs_on": entries}
    return {**row, "runnable": _runnable_status(row)}


def _local(server: str, model: str, *, status="ready") -> dict:
    selector = f"omlx@{server}/{model}"
    return {"id": selector, "selector": selector, "litellm_model": selector, "connection": "omlx", "provider": "omlx",
            "status": status, "is_local": True, "server_name": "Desk Mac", "context_window": 262_144,
            "capabilities": {"supports_vision": True, "supports_tools": False, "context_window_max": 262_144,
                             "reasoning_config": {"values": ["low", "medium", "xhigh"], "default": None}}}


def _payload(models: list[dict], load: dict | None = None) -> dict:
    return {"models": models, "active_local_threads": 0, "local_server_load": load or {}}


def _size(view: dict) -> int:
    return _estimate_tokens(json.dumps(view))


def _install(*, local: int, loaded: int, servers: int, claude_accounts: int, codex_accounts: int) -> dict:
    """An install's whole list, in the live list's proportions: aliases name their model, literal names repeat it."""
    ids = [f"ns-{_account_id(f'server{i}')[:10]}" for i in range(servers)]
    models = [_local(ids[i % servers], f"Qwen4-35B-A3B-oQ{i}h-mtp", status="ready" if i < loaded else "available")
              for i in range(local)]
    for connection, accounts, kinds, names in (
        ("claude-code", claude_accounts, ("five_hour", "seven_day"),
         {**{f"sonnet-{i}": f"claude-sonnet-{i}-5" for i in range(4)},
          **{f"claude-opus-{i}-5-20261201": f"claude-opus-{i}-5-20261201" for i in range(4)}}),
        ("codex", codex_accounts, ("codex_primary",), {f"gpt-6.{i}-terra": f"gpt-6.{i}-terra" for i in range(4)}),
    ):
        entries = [(_limited if i and i == accounts - 1 else _entry)(
            f"{connection}{i}", selected=i == 0, windows=[_window(kind, 10 + i) for kind in kinds],
        ) for i in range(accounts)]
        models += [_harness(connection, name, entries, levels=("low", "medium", "high", "xhigh", "max"),
                            resolved_identity=identity) for name, identity in names.items()]
    load = {server: {"server_name": f"Mac {i}", "active_requests": i, "waiting_requests": 0,
                     "read_at": "2026-12-14T23:37:24.123403Z"} for i, server in enumerate(ids)}
    return _payload(models, load)


def test_a_big_install_fits_what_an_agent_sees():
    view = agent_model_view(_install(local=40, loaded=8, servers=4, claude_accounts=13, codex_accounts=5))

    assert (len(view["models"]), len(view["not_loaded"])) == (20, 32)
    assert [len(accounts) for accounts in view["accounts"].values()] == [13, 5]
    assert _size(view) <= VIEW_TOKENS < HARNESS_TOOL_RESULT_BUDGET_TOKENS


def test_another_account_adds_its_own_line_and_nothing_to_any_model():
    """The old result repeated every account under every model, so it grew with models times accounts."""
    few = agent_model_view(_install(local=1, loaded=1, servers=1, claude_accounts=2, codex_accounts=1))
    many = agent_model_view(_install(local=1, loaded=1, servers=1, claude_accounts=12, codex_accounts=1))

    assert many["models"] == few["models"]
    assert (_size(many) - _size(few)) / 10 < 120


def test_a_model_line_says_whether_a_worker_would_run_on_its_selected_account():
    view = agent_model_view(_payload([
        _harness("codex", "terra", [_limited("first", selected=True), _entry("spare")]),
    ]))

    (line,) = view["models"]
    assert (line["account"], line["status"], line["status_reason"], line["resets_at"]) == (
        _account_id("first"), "unavailable", "usage_limited", "2026-12-19T00:00Z")
    assert (line["effort"], line["context_window"], "vision" in line) == (["low", "high"], 258_400, False)
    assert view["accounts"]["codex"][_account_id("spare")]["status"] == "ready"


def test_a_model_its_account_runs_reads_ready_whatever_the_rows_own_status():
    row = _harness("codex", "terra", [_entry("first", selected=True)], status="unavailable",
                   status_reason="discovered_model_unavailable")

    (line,) = agent_model_view(_payload([row]))["models"]
    assert (line["status"], line["account"], "status_reason" in line) == ("ready", _account_id("first"), False)


def test_a_reset_stored_with_the_vendors_offset_reads_in_utc():
    stored = "2026-12-18T16:00:00-08:00"
    view = agent_model_view(_payload([_harness("claude-code", "opus", [_entry(
        "first", selected=True, status="unavailable", reason="usage_limited", resets_at=stored,
        windows=[_window("five_hour", 100, resets_at=stored)])])]))

    assert view["models"][0]["resets_at"] == "2026-12-19T00:00Z"
    assert view["accounts"]["claude-code"][_account_id("first")]["limits"] == {
        "five_hour": "100% used, resets 2026-12-19T00:00Z"}


def test_an_unreadable_reset_costs_only_that_time():
    view = agent_model_view(_payload([_harness("claude-code", "opus", [_entry(
        "first", selected=True, status="unavailable", reason="usage_limited", resets_at="soon",
        windows=[_window("five_hour", 100, resets_at="soon")])])]))

    (line,) = view["models"]
    assert (line["status_reason"], "resets_at" in line) == ("usage_limited", False)
    assert view["accounts"]["claude-code"][_account_id("first")]["limits"] == {"five_hour": "100% used"}


@pytest.mark.parametrize("entry", [_entry("first", selected=True), _limited("first", selected=True)])
def test_with_cloud_models_off_a_model_says_why_and_nothing_more(entry):
    """Its account still says ready, or limited until a reset that would change nothing."""
    row = _harness("claude-code", "opus", [entry])
    _apply_locality(row, "project_cloud_off")
    view = agent_model_view(_payload([row]))

    assert view["models"] == [{"selector": "claude-code/opus", "status": "unavailable",
                               "status_reason": "project_cloud_off", "resolved_identity": "opus-full-id"}]


def test_a_limit_on_one_model_shows_under_except_and_not_as_the_accounts_state():
    ready = _entry("first", selected=True, windows=[_window("seven_day", 40)])
    opus = _limited("first", selected=True, windows=[_window("seven_day", 40), _window("seven_day_opus", 100)])
    view = agent_model_view(_payload([
        _harness("claude-code", "sonnet", [ready]), _harness("claude-code", "haiku", [ready]),
        _harness("claude-code", "opus", [opus]),
    ]))

    account = view["accounts"]["claude-code"][_account_id("first")]
    assert account["status"] == "ready"
    assert account["except"] == {"claude-code/opus": {
        "status": "unavailable", "status_reason": "usage_limited", "resets_at": "2026-12-19T00:00Z"}}
    assert account["limits"] == {"seven_day": "40% used, resets 2026-12-19T00:00Z",
                                 "seven_day_opus": "100% used, resets 2026-12-19T00:00Z"}


def test_a_model_no_account_offers_is_not_listed_under_each_account():
    gone = [_entry(name, selected=name == "first", status="unavailable", reason="discovered_model_unavailable")
            for name in ("first", "second")]
    view = agent_model_view(_payload([
        _harness("claude-code", "sonnet", [_entry("first", selected=True), _entry("second")]),
        _harness("claude-code", "old", gone),
    ]))

    assert view["accounts"]["claude-code"] == {_account_id(name): {"status": "ready"} for name in ("first", "second")}
    assert view["models"][1]["status_reason"] == "discovered_model_unavailable"


def test_a_percentage_read_before_its_limit_reset_is_left_out():
    entry = _entry("first", selected=True, windows=[
        _window("five_hour", 97, state="unknown"), _window("seven_day", 0, resets_at=None)])
    view = agent_model_view(_payload([_harness("claude-code", "sonnet", [entry])]))

    assert view["accounts"]["claude-code"][_account_id("first")]["limits"] == {"seven_day": "0% used"}


def test_a_loaded_local_models_selector_finds_its_servers_load_and_an_unloaded_one_is_only_named():
    load = {"ns-1": {"server_name": "Desk Mac", "active_requests": 3, "waiting_requests": 1, "read_at": "now"}}
    view = agent_model_view(_payload([
        _local("ns-1", "qwen"), _local("ns-1", "gemma", status="available"),
    ], load))

    (ready,) = view["models"]
    server_id = ready["selector"].removeprefix("omlx@").partition("/")[0]
    assert (ready["is_local"], ready["tools"], "server" in ready) == (True, False, False)
    assert view["local_server_load"][server_id]["active_requests"] == 3
    assert view["not_loaded"] == ["omlx@ns-1/gemma"]


def test_an_identity_the_selector_already_says_is_not_repeated():
    row = _harness("codex", "gpt-6.3-astra", [_entry("first", selected=True)], resolved_identity="gpt-6.3-astra")

    assert "resolved_identity" not in agent_model_view(_payload([row]))["models"][0]


def test_an_alias_is_left_out_because_its_target_is_listed():
    entry = _entry("first", selected=True)
    view = agent_model_view(_payload([
        _harness("claude-code", "sonnet", [entry]),
        _harness("claude-code", "sonnet-old", [entry], alias_of="claude-code/sonnet"),
    ]))

    assert [line["selector"] for line in view["models"]] == ["claude-code/sonnet"]
    assert "except" not in view["accounts"]["claude-code"][_account_id("first")]
