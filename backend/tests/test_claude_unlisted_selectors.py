"""A Claude Code update that stops listing a selector must not kill what is pinned to it."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest

from connections.claude_context_probe import SelectorRefused
from held_shell import END_WITH_TEST
from vendor_account_fixtures import (  # noqa: F401
    _accept,
    accounts,
    notification_owner,
    signed_in_default,
    vendors,
)


@pytest.fixture
def connections_db(tmp_path, monkeypatch):
    db_path = tmp_path / "connections.db"
    from tests.schema_template import new_database

    new_database(db_path)
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    from connections import models

    def _get_db():
        connection = sqlite3.connect(db_path)
        connection.row_factory = sqlite3.Row
        return connection

    monkeypatch.setattr(models, "get_db", _get_db)
    from connections.models import ConnectionStatus, ConnectionType, upsert_connection

    upsert_connection(
        type=ConnectionType.CLI, provider="claude-code",
        status=ConnectionStatus.AVAILABLE, config={"binary": "/bin/claude"}, db=db,
    )
    signed_in_default("claude-code", db=db)  # discovery runs for an account: there is no ambient login
    db.commit()
    yield db
    db.close()


def _model(value: str, resolved: str, name: str) -> dict:
    return {
        "value": value, "resolvedModel": resolved, "displayName": name,
        "supportsEffort": True, "supportedEffortLevels": ["low", "high"],
    }


# Claude Code 2.1.282 listed the 1M variants; 2.1.283 lists the base aliases.
OLD_LIST = [
    _model("opus[1m]", "claude-opus-5-5[1m]", "Opus (1M context)"),
    _model("fable[1m]", "claude-fable-5-1", "Fable"),
    _model("cc-update-required-1", "cc-update-required-1", "Fable 5.1 (disabled)"),
]
NEW_LIST = [
    _model("opus", "claude-opus-5-5", "Opus 5.5"),
    _model("claude-fable-5-1", "claude-fable-5-1", "Fable 5.1"),
]


def _rows(db) -> dict[str, dict]:
    """Each Claude Code row as readers see it: what the signed-in account lists now."""
    from llm.harness_catalog import project_stored_rows

    stored = db.execute("SELECT * FROM models WHERE harness = 'claude-code'").fetchall()
    return {row["provider_model_id"]: row for row in project_stored_rows(stored, db=db)}


async def _refresh(db, monkeypatch, listing, accepted: dict[str, str], window: int = 1_000_000,
                   unanswered: frozenset[str] = frozenset()):
    """Run one discovery; ``accepted`` maps selector -> model the CLI reports, at ``window``.

    A probe of an ``unanswered`` selector times out, as ``run_claude_control`` reports it.
    """
    import connections.harness_models as harness_models

    probed: list[str] = []

    async def _discover(_binary, context=None):
        from connections.account_discovery_types import StagedDiscovery

        return StagedDiscovery(payload={"models": [dict(raw) for raw in listing]})

    async def _probe(_binary, selector, context=None):
        probed.append(selector)
        if selector in unanswered:
            raise RuntimeError(f"Claude Code context discovery for {selector} timed out")
        if selector not in accepted:
            raise SelectorRefused(f"Claude Code rejected selector {selector}")
        return {"model": accepted[selector], "maxTokens": window, "rawMaxTokens": window}

    async def _version(_binary, env=None):
        return "2.1.283"

    monkeypatch.setitem(
        harness_models._ADAPTERS, "claude-code",
        (_discover, harness_models.normalize_claude_models, harness_models.CLAUDE_SOURCE),
    )
    monkeypatch.setattr("connections.claude_discovery._discover_claude_context", _probe)
    monkeypatch.setattr(harness_models, "binary_version", _version)
    result = await harness_models.refresh_provider(
        "claude-code", reason="version_changed", db=db,
    )
    assert result["ok"] is True, result
    return probed


@pytest.mark.asyncio
async def test_accepted_unlisted_selector_keeps_running_as_an_alias(
    connections_db, monkeypatch,
):
    from llm.resolution import resolve_execution_target

    await _refresh(connections_db, monkeypatch, OLD_LIST, {})
    probed = await _refresh(
        connections_db, monkeypatch, NEW_LIST,
        {"opus[1m]": "claude-opus-5-5[1m]", "fable[1m]": "claude-fable-5-1[1m]"},
    )

    # The update-required placeholder names no model the CLI still lists; each
    # listed selector's own [1m] variant is probed unless an old row has it.
    assert sorted(probed) == ["claude-fable-5-1[1m]", "fable[1m]", "opus[1m]"]
    rows = _rows(connections_db)
    for selector, alias_of in (("opus[1m]", "opus"), ("fable[1m]", "claude-fable-5-1")):
        row = rows[selector]
        meta = json.loads(row["metadata_json"])
        # Discovery never writes the operator's show/hide; pickers read alias_of.
        assert (row["available"], row["enabled"]) == (1, 1)
        assert meta["alias_of"] == f"claude-code/{alias_of}"
        assert "availability_reason" not in meta
    assert json.loads(rows["opus[1m]"]["metadata_json"])[
        "resolved_identity"] == "claude-opus-5-5[1m]"
    placeholder = rows["cc-update-required-1"]
    assert (placeholder["available"], placeholder["enabled"]) == (0, 1)

    target = resolve_execution_target("claude-code/opus[1m]", db=connections_db)
    assert target.available is True
    assert target.transport_model == "opus[1m]"
    assert target.expected_reported_model == "claude-opus-5-5[1m]"


@pytest.mark.asyncio
async def test_a_selector_not_kept_says_why(connections_db, monkeypatch, caplog):
    await _refresh(connections_db, monkeypatch, OLD_LIST, {})
    await _refresh(
        connections_db, monkeypatch, NEW_LIST,
        {"opus[1m]": "claude-fable-5-1[1m]"},
    )

    rows = _rows(connections_db)
    remapped, rejected = rows["opus[1m]"], rows["fable[1m]"]
    for row in (remapped, rejected):
        assert row["available"] == 0
        assert json.loads(row["metadata_json"])["availability_reason"] == "not_returned_by_discovery"
    # No reader shows a retired row's probe error; the discovery log keeps it.
    assert "maps it to claude-fable-5-1[1m], not claude-opus-5-5[1m]" in caplog.text
    assert "SelectorRefused: Claude Code rejected selector fable[1m]" in caplog.text


FULL_NAME = "claude-opus-5-5"
FULL_NAME_LISTED = [_model(FULL_NAME, FULL_NAME, "Opus 5.5")]


def _runs(db, selector: str = FULL_NAME) -> bool:
    from llm.resolution import resolve_execution_target

    return resolve_execution_target(f"claude-code/{selector}", db=db).available


@pytest.mark.asyncio
async def test_a_probe_that_gets_no_answer_keeps_the_selector(connections_db, monkeypatch, caplog):
    """A timeout says nothing about the model, so a thread pinned to the full name keeps running."""
    accepted = {FULL_NAME: FULL_NAME, "opus[1m]": "claude-opus-5-5[1m]"}
    await _refresh(connections_db, monkeypatch, FULL_NAME_LISTED, {})
    await _refresh(connections_db, monkeypatch, NEW_LIST, accepted)
    before = _rows(connections_db)

    await _refresh(connections_db, monkeypatch, NEW_LIST, accepted, unanswered=frozenset({FULL_NAME, "opus[1m]"}))

    assert "context discovery for claude-opus-5-5 timed out (kept as it was)" in caplog.text
    after = _rows(connections_db)
    for selector in (FULL_NAME, "opus[1m]"):
        assert _runs(connections_db, selector)
        assert after[selector]["context_window"] == before[selector]["context_window"] == 1_000_000
        assert json.loads(after[selector]["metadata_json"])["alias_of"] == "claude-code/opus"

    # The next answer decides: this one is a refusal.
    probed = await _refresh(connections_db, monkeypatch, NEW_LIST, {})
    assert {FULL_NAME, "opus[1m]"} <= set(probed)
    assert not _runs(connections_db) and not _runs(connections_db, "opus[1m]")


_REFUSAL = json.dumps({"type": "control_response", "response": {
    "subtype": "error", "request_id": "corsia-set-model", "error": "no such model"}})


@pytest.mark.asyncio
@pytest.mark.parametrize("body, said, kept", [
    (f"while :; do {END_WITH_TEST}; sleep 0.01; done", "timed out", True),
    ("echo crashed >&2; exit 3", "failed: crashed", True),
    ("kill -9 $$", "failed: ", True),
    ("exit 0", "returned no context evidence", True),
    (None, "FileNotFoundError", True),
    (f"read -r _; echo '{_REFUSAL}'", "rejected selector", False),
], ids=["times-out", "exits-with-an-error", "is-killed", "exits-unanswered", "cannot-start", "refuses"])
async def test_only_a_refusal_from_a_real_process_drops_the_name(tmp_path, monkeypatch, body, said, kept):
    """Each way a CLI process can end without answering keeps the name; its refusal does not."""
    from connections import claude_discovery
    from connections.claude_unlisted import add_accepted_unlisted

    binary = tmp_path / "claude"
    if body is not None:
        binary.write_text(f"#!/bin/sh\n{body}\n")
        binary.chmod(0o755)
    if said == "timed out":
        wait_for = asyncio.wait_for
        monkeypatch.setattr(claude_discovery.asyncio, "wait_for", lambda awaitable, timeout: wait_for(
            awaitable, 0.1 if timeout == 30 else timeout))
    account = SimpleNamespace(account_id="acct-1", source_home=str(tmp_path / "account-home"))
    payload = {"models": [dict(raw) for raw in NEW_LIST]}
    held = {"selector": FULL_NAME, "resolved_identity": FULL_NAME, "display_name": "Opus 5.5"}

    errors = await add_accepted_unlisted(
        payload, [held], lambda selector: claude_discovery._discover_claude_context(
            str(binary), selector, context=account))

    assert said in errors[FULL_NAME]
    assert [raw["value"] for raw in payload["models"]] == [
        "opus", "claude-fable-5-1", *([FULL_NAME] if kept else [])]


@pytest.mark.asyncio
async def test_a_1m_variant_never_measured_is_not_kept_on_silence(connections_db, monkeypatch, caplog):
    await _refresh(connections_db, monkeypatch, NEW_LIST, {}, unanswered=frozenset({"opus[1m]"}))
    assert "opus[1m]" not in _rows(connections_db)
    assert "kept as it was" not in caplog.text


@pytest.mark.asyncio
async def test_a_registered_full_name_the_account_lost_comes_back(connections_db, monkeypatch):
    """The install still has the name on record, so the next refresh asks for it again."""
    await _refresh(connections_db, monkeypatch, FULL_NAME_LISTED, {})
    await _refresh(connections_db, monkeypatch, NEW_LIST, {})
    assert not _runs(connections_db)

    # No answer is not a yes: a name this account does not have stays out until the CLI accepts it.
    await _refresh(connections_db, monkeypatch, NEW_LIST, {}, unanswered=frozenset({FULL_NAME}))
    assert not _runs(connections_db)

    await _refresh(connections_db, monkeypatch, NEW_LIST, {FULL_NAME: "claude-fable-5-1"})
    assert not _runs(connections_db)

    await _refresh(connections_db, monkeypatch, NEW_LIST, {FULL_NAME: FULL_NAME})
    assert _runs(connections_db)
    assert json.loads(_rows(connections_db)[FULL_NAME]["metadata_json"])["alias_of"] == "claude-code/opus"


@pytest.mark.asyncio
async def test_a_registered_name_of_a_model_no_longer_listed_is_not_probed(connections_db, monkeypatch):
    retired = "claude-opus-5-1"
    await _refresh(connections_db, monkeypatch, [_model(retired, retired, "Opus 5.1")], {})
    probed = await _refresh(connections_db, monkeypatch, NEW_LIST, {retired: retired})
    assert retired not in probed


@pytest.mark.asyncio
async def test_a_chat_held_on_a_lost_name_starts_when_the_name_returns(
    vendors, notification_owner, monkeypatch,  # noqa: F811
):
    """Nobody presses anything: the refresh that restores the name releases the queued message."""
    from connections.account_policy import select_account
    from infra import unavailable_model_recovery as recovery
    from infra.thread_execution import drive_idle_thread

    db, bound = vendors
    await _refresh(db, monkeypatch, FULL_NAME_LISTED, {})
    db.execute("UPDATE threads SET model=? WHERE id='destination'", (f"claude-code/{FULL_NAME}",))
    db.commit()
    select_account("destination", "claude-code", account_id=bound["claude-code"]["id"], db=db)
    await _refresh(db, monkeypatch, NEW_LIST, {})
    _accept(db, "m")
    await drive_idle_thread("destination")
    assert notification_owner == []
    hold = db.execute("SELECT reason FROM thread_vendor_account_holds WHERE thread_id='destination'").fetchone()
    assert hold["reason"] == "account_model_not_discovered"

    await _refresh(db, monkeypatch, NEW_LIST, {FULL_NAME: FULL_NAME})
    for _ in range(50):
        if notification_owner:
            break
        await asyncio.sleep(0.02)

    assert recovery._TASK is not None
    [batch] = notification_owner
    assert [item.message_id for item in batch.items] == ["m"]
    assert batch.vendor_receipt.account_id == bound["claude-code"]["id"]


@pytest.mark.asyncio
async def test_a_fresh_catalog_keeps_the_1m_variant_as_a_hidden_alias(connections_db, monkeypatch):
    """No old row is needed: a main-base review and a larger-context workflow find ``opus[1m]``."""
    from llm.context_window import resolve_live_window_facts
    from llm.resolution import catalog_row, resolve_harness_selector

    probed = await _refresh(connections_db, monkeypatch, NEW_LIST, {"opus[1m]": "claude-opus-5-5[1m]"})

    assert sorted(probed) == ["claude-fable-5-1[1m]", "opus[1m]"]
    rows = _rows(connections_db)
    assert "claude-fable-5-1[1m]" not in rows
    meta = json.loads(rows["opus[1m]"]["metadata_json"])
    assert (rows["opus[1m]"]["available"], meta["alias_of"]) == (1, "claude-code/opus")
    assert meta["resolved_identity"] == "claude-opus-5-5[1m]"

    target = resolve_harness_selector("claude-code", "opus[1m]", db=connections_db)
    assert (target.catalog_id, target.transport_model) == ("claude-code/opus[1m]", "opus[1m]")
    # The [1m] row runs at the window the CLI reported, not the default checkpoint cap.
    row = catalog_row("claude-code/opus[1m]", db=connections_db)
    assert resolve_live_window_facts(row, db=connections_db).effective == 1_000_000


@pytest.mark.asyncio
async def test_a_rejected_1m_variant_leaves_no_row(connections_db, monkeypatch, caplog):
    from llm.resolution import ModelUnavailableError, resolve_harness_selector

    await _refresh(connections_db, monkeypatch, NEW_LIST, {})

    assert "opus[1m]" not in _rows(connections_db)
    assert "Claude Code does not list opus[1m], and probing it failed" in caplog.text
    with pytest.raises(ModelUnavailableError):
        resolve_harness_selector("claude-code", "opus[1m]", db=connections_db)


@pytest.mark.asyncio
async def test_a_1m_variant_the_cli_runs_smaller_leaves_no_row(connections_db, monkeypatch, caplog):
    """The CLI accepts ``opus[1m]`` but reports the plain model at 200k: a main-base review refuses."""
    from llm.resolution import ModelUnavailableError, resolve_harness_selector

    await _refresh(connections_db, monkeypatch, NEW_LIST, {"opus[1m]": "claude-opus-5-5"}, window=200_000)

    assert "opus[1m]" not in _rows(connections_db)
    assert "reports a 200000-token window for it, not 1M" in caplog.text
    with pytest.raises(ModelUnavailableError):
        resolve_harness_selector("claude-code", "opus[1m]", db=connections_db)


@pytest.mark.asyncio
async def test_a_kept_1m_variant_the_cli_later_runs_smaller_is_dropped(connections_db, monkeypatch, caplog):
    """A row kept at 1M is checked again on each refresh: losing 1M access retires it."""
    from llm.resolution import resolve_execution_target

    accepted = {"opus[1m]": "claude-opus-5-5[1m]"}
    await _refresh(connections_db, monkeypatch, NEW_LIST, accepted)
    assert resolve_execution_target("claude-code/opus[1m]", db=connections_db).available is True

    await _refresh(connections_db, monkeypatch, NEW_LIST, accepted, window=200_000)

    assert "reports a 200000-token window for it, not 1M" in caplog.text
    assert resolve_execution_target("claude-code/opus[1m]", db=connections_db).available is False


@pytest.mark.asyncio
async def test_discovery_never_undoes_an_operator_show_or_hide(connections_db, monkeypatch):
    await _refresh(connections_db, monkeypatch, OLD_LIST + NEW_LIST, {})
    connections_db.execute(
        "UPDATE models SET enabled = 0 WHERE provider_model_id = 'claude-fable-5-1'"
    )
    connections_db.commit()
    accepted = {"opus[1m]": "claude-opus-5-5[1m]", "fable[1m]": "claude-fable-5-1"}
    await _refresh(connections_db, monkeypatch, NEW_LIST, accepted)
    connections_db.execute(
        "UPDATE models SET enabled = 0 WHERE provider_model_id = 'opus[1m]'"
    )
    connections_db.commit()
    await _refresh(connections_db, monkeypatch, NEW_LIST, accepted)

    rows = _rows(connections_db)
    assert rows["opus[1m]"]["enabled"] == 0
    assert rows["fable[1m]"]["enabled"] == 1
    assert rows["claude-fable-5-1"]["enabled"] == 0

    await _refresh(connections_db, monkeypatch, OLD_LIST + NEW_LIST, {})

    rows = _rows(connections_db)
    assert (rows["opus[1m]"]["available"], rows["opus[1m]"]["enabled"]) == (1, 0)
    assert "alias_of" not in json.loads(rows["opus[1m]"]["metadata_json"])
    assert rows["claude-fable-5-1"]["enabled"] == 0

