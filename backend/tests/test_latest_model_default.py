"""By default the lists offer the latest model of each tier; what a person switched on or off always wins.

The lists here are shaped like the ones Codex and Claude Code return: a name carries its tier and
version, and Codex also names the model an old one upgrades to.
"""

from __future__ import annotations

import asyncio

import pytest

from connections.harness_model_rows import normalize_codex_models
from test_added_account_catalog import _discover
from vendor_account_fixtures import accounts  # noqa: F401

_SEEDED = {"codex/test", "codex/gpt-5-codex"}  # rows the fixtures store, which no account lists
_LATEST = {"gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna"}
_OLDER = {"gpt-6.2-astra", "gpt-6-astra", "gpt-6.1-sol", "gpt-6-sol", "gpt-5.6-sol", "gpt-5.6-terra",
          "gpt-5.6-luna", "gpt-5.5"}
#: Codex names a successor for these; ``gpt-5.5`` has no tier in its name, so this is all that places it.
_UPGRADES = {"gpt-5.6-sol": "gpt-6-sol", "gpt-5.6-terra": "gpt-6-sol", "gpt-5.6-luna": "gpt-6-luna",
             "gpt-5.5": "gpt-6-sol"}


def _listed(*names: str, upgrades: dict[str, str] | None = None) -> list[dict]:
    known = _UPGRADES if upgrades is None else upgrades
    return normalize_codex_models(
        {"data": [{"id": name, "model": name, "displayName": name, "hidden": False, "upgrade": known.get(name),
                   "contextMetadata": {"context_window": 272_000}} for name in names]},
        harness_version="1", timestamp="2026-12-22T00:00:00+00:00")


def _offered(**scope) -> set[str]:
    from llm.model_status import get_model_status_rows, scoped_status_rows

    rows = scoped_status_rows(**scope) if scope else get_model_status_rows()
    return {row["id"].partition("/")[2] for row in rows
            if row["connection"] == "codex" and row["id"] not in _SEEDED}


def _settings() -> dict[str, tuple[bool, bool]]:
    """What Settings reads for each Codex model: (switched on, discovered)."""
    from llm.catalog import list_models

    return {row["provider_model_id"]: (bool(row["enabled"]), bool(row["available"]))
            for row in list_models(provider="codex") if row["id"] not in _SEEDED}


def test_a_fresh_install_offers_the_latest_of_each_tier_and_settings_keeps_the_rest(accounts):  # noqa: F811
    db, default, _, _ = accounts
    _discover(db, "codex", default, _listed(*sorted(_LATEST | _OLDER)))

    assert _offered() == _LATEST
    assert _offered(account_id=default["id"]) == _LATEST
    assert _settings() == {**dict.fromkeys(_LATEST, (True, True)), **dict.fromkeys(_OLDER, (False, True))}


def test_a_newer_release_replaces_the_older_model_and_its_withdrawal_brings_it_back(accounts):  # noqa: F811
    db, default, _, _ = accounts
    _discover(db, "codex", default, _listed("gpt-6.1-sol", "gpt-6-luna"))
    assert _offered() == {"gpt-6.1-sol", "gpt-6-luna"}

    _discover(db, "codex", default, _listed("gpt-6.2-sol", "gpt-6.1-sol", "gpt-6-luna"))
    assert _offered() == {"gpt-6.2-sol", "gpt-6-luna"}

    _discover(db, "codex", default, _listed("gpt-6.1-sol", "gpt-6-luna"))
    assert {name for name, (on, listed) in _settings().items() if on and listed} == {"gpt-6.1-sol", "gpt-6-luna"}


def test_what_a_person_switched_stays_through_later_releases(accounts):  # noqa: F811
    from llm.catalog import update_model

    db, default, _, _ = accounts
    _discover(db, "codex", default, _listed("gpt-6.2-sol", "gpt-6.1-sol", "gpt-6-luna"))
    update_model("codex/gpt-6.1-sol", {"enabled": 1})
    update_model("codex/gpt-6-luna", {"enabled": 0})
    assert _offered() == {"gpt-6.2-sol", "gpt-6.1-sol"}

    _discover(db, "codex", default, _listed("gpt-6.3-sol", "gpt-6.2-sol", "gpt-6.1-sol", "gpt-6-luna"))
    assert _offered() == {"gpt-6.3-sol", "gpt-6.1-sol"}


def test_an_existing_install_gets_the_short_list_and_keeps_what_was_switched_off(accounts):  # noqa: F811
    """Earlier versions stored every model switched on, so only a stored off was anyone's choice."""
    db, default, _, _ = accounts
    for name, enabled in (("gpt-6.2-sol", 1), ("gpt-6.1-sol", 1), ("gpt-6-luna", 0)):
        db.execute(
            "INSERT INTO models(id,display_name,litellm_model,provider,provider_model_id,harness,backend,source,enabled,"
            "metadata_json,created_at,updated_at) VALUES (?,?,?,'codex',?,'codex','codex','account_discovery',?,'{}','t','t')",
            (f"codex/{name}", name, f"codex/{name}", name, enabled))
    db.commit()
    _discover(db, "codex", default, _listed("gpt-6.2-sol", "gpt-6.1-sol", "gpt-6-luna"))

    assert _offered() == {"gpt-6.2-sol"}


def test_a_newer_model_that_cannot_start_does_not_replace_the_one_that_can(accounts):  # noqa: F811
    db, default, _, _ = accounts
    rows = _listed("gpt-6.2-sol", "gpt-6.1-sol")
    rows[0]["context_window"] = None
    _discover(db, "codex", default, rows)

    assert _settings()["gpt-6.1-sol"] == (True, True)


def test_an_older_model_stays_while_an_account_has_nothing_newer(accounts):  # noqa: F811
    db, default, second, _ = accounts
    _discover(db, "codex", default, _listed("gpt-6.2-sol", "gpt-6.1-sol"))
    _discover(db, "codex", second, _listed("gpt-6.1-sol"))
    assert "gpt-6.1-sol" in _offered()

    _discover(db, "codex", second, _listed("gpt-6.2-sol", "gpt-6.1-sol"))
    assert _offered() == {"gpt-6.2-sol"}


@pytest.mark.parametrize("names, upgrades, offered", [
    (("sol-next", "sol"), {}, {"sol-next", "sol"}),  # no version to compare
    (("gpt-6-sol", "gpt-6-sol-mini"), {}, {"gpt-6-sol", "gpt-6-sol-mini"}),  # two tiers, not two versions
    (("gpt-6.10-sol", "gpt-6.9-sol"), {}, {"gpt-6.10-sol"}),  # versions compare as numbers
    (("gpt-6-sol", "gpt-5.6-terra"), None, {"gpt-6-sol", "gpt-5.6-terra"}),  # successor in another tier
    (("gpt-6-sol", "gpt-5.5"), None, {"gpt-6-sol"}),  # successor's name extends this one
    (("gpt-6-sol", "gpt-5.5"), {"gpt-5.5": "gpt-7-sol"}, {"gpt-6-sol", "gpt-5.5"}),  # successor not offered here
])
def test_only_a_known_successor_in_the_same_list_switches_a_model_off(accounts, names, upgrades, offered):  # noqa: F811
    db, default, _, _ = accounts
    _discover(db, "codex", default, _listed(*names, upgrades=upgrades))

    assert _offered() == offered


@pytest.mark.parametrize("scoped", [True, False])
def test_a_worker_named_an_older_model_starts_unless_a_person_switched_it_off(accounts, scoped):  # noqa: F811
    """A policy that names a model must not break on the day the vendor releases the next one."""
    from connections import harness_usage
    from connections.account_receipts import capture_receipt
    from llm.catalog import update_model
    from llm.delegation_model import eligible_delegation_model

    db, default, _, _ = accounts
    _discover(db, "codex", default, _listed("gpt-6.2-sol", "gpt-6.1-sol"))
    receipt = capture_receipt("codex", account_id=default["id"], db=db)
    harness_usage.record_allowed(provider="codex", receipt=receipt, source="discovery", db=db)
    db.commit()
    scope = {"account_id": default["id"]} if scoped else {}
    assert _offered() == {"gpt-6.2-sol"}

    assert eligible_delegation_model("codex/gpt-6.1-sol", **scope) == ("codex/gpt-6.1-sol", None)

    update_model("codex/gpt-6.1-sol", {"enabled": 0})
    selected, refusal = eligible_delegation_model("codex/gpt-6.1-sol", **scope)
    assert selected is None and "hidden" in refusal
    # A chat already set to it keeps running, so a worker on that chat's own model starts.
    assert eligible_delegation_model("codex/gpt-6.1-sol", own=True, **scope) == ("codex/gpt-6.1-sol", None)


def test_a_chosen_reviewer_still_reads_as_in_the_catalog_after_a_release(accounts):  # noqa: F811
    from api.system_reviewer import reviewer_row
    from llm.catalog import update_model

    db, default, _, _ = accounts
    _discover(db, "codex", default, _listed("gpt-6.2-sol", "gpt-6.1-sol"))

    assert reviewer_row("codex/gpt-6.1-sol")["id"] == "codex/gpt-6.1-sol"
    update_model("codex/gpt-6.1-sol", {"enabled": 0})
    assert reviewer_row("codex/gpt-6.1-sol") is None


@pytest.fixture
def claude(isolated_db):
    from connections.models import upsert_connection
    from infra.database import get_db
    from vendor_account_fixtures import signed_in_default

    upsert_connection(type="cli", provider="claude-code", status="available", config={"binary": "/bin/test"})
    db = get_db()
    yield db, signed_in_default("claude-code", db=db)
    db.close()


def _claude_listed(version: str) -> list[dict]:
    """What Claude Code lists for ``opus`` at one version, with the other names CORSIA found it accepts."""
    from connections.claude_unlisted import ALIAS_KEY
    from connections.harness_model_rows import normalize_claude_models

    identity = f"claude-opus-{version}"
    usage = {"rawMaxTokens": 1_000_000, "maxTokens": 1_000_000}
    return normalize_claude_models({"models": [
        {"value": "opus", "resolvedModel": identity, "displayName": "Opus", "contextUsage": usage},
        {"value": "opus[1m]", "resolvedModel": f"{identity}[1m]", "displayName": "Opus (1M context)",
         "contextUsage": usage, ALIAS_KEY: "opus"},
    ]}, harness_version="2.1.354", timestamp="2026-12-22T00:00:00+00:00")


def _names_offered() -> set[str]:
    from llm.model_status import get_model_status_rows

    return {row["id"] for row in get_model_status_rows()
            if row["connection"] == "claude-code" and row["status"] == "ready" and not row.get("alias_of")}


def test_a_second_name_is_left_out_only_while_the_listed_name_is_offered(claude):
    from llm.catalog import update_model

    db, default = claude
    _discover(db, "claude-code", default, _claude_listed("5-5"))
    assert _names_offered() == {"claude-code/opus"}

    _discover(db, "claude-code", default, _claude_listed("5-6"))
    assert _names_offered() == {"claude-code/opus"}

    # Only the listed name is off, as an earlier version saved it: the second name is the one left to start.
    db.execute("UPDATE models SET enabled=0 WHERE id='claude-code/opus'")
    db.commit()
    assert _names_offered() == {"claude-code/opus[1m]"}

    update_model("claude-code/opus", {"enabled": 1})
    assert _names_offered() == {"claude-code/opus"}


def test_switching_a_model_off_covers_its_second_names(claude):
    """Otherwise the model someone just switched off comes straight back under its other name."""
    from llm.catalog import update_model
    from llm.delegation_model import eligible_delegation_model

    db, default = claude
    _discover(db, "claude-code", default, _claude_listed("5-6"))

    update_model("claude-code/opus", {"enabled": 0})
    assert _names_offered() == set()
    selected, refusal = eligible_delegation_model("claude-code/opus[1m]")
    assert selected is None and "hidden" in refusal

    update_model("claude-code/opus", {"enabled": 1})
    assert _names_offered() == {"claude-code/opus"}


def test_a_refusal_suggests_each_ready_model_once(claude):
    from llm.delegation_model import eligible_delegation_model

    db, default = claude
    _discover(db, "claude-code", default, _claude_listed("5-6"))

    _, refusal = eligible_delegation_model("claude-code/not-a-model")
    assert refusal is not None and refusal.endswith("choose a ready selector: claude-code/opus.")


def test_a_chat_keeps_its_own_model_in_its_list_after_a_release(accounts):  # noqa: F811
    """The composer reads the chat's list; a model missing from it shows as unavailable though it still runs."""
    from llm.catalog import update_model
    from llm.model_catalog_projection import model_catalog_projection

    db, default, _, _ = accounts
    _discover(db, "codex", default, _listed("gpt-6.2-sol", "gpt-6.1-sol", "gpt-6-sol"))
    db.execute("UPDATE threads SET model='codex/gpt-6.1-sol' WHERE id='destination'")
    db.commit()

    def listed(**scope) -> set[str]:
        return {row["id"] for row in model_catalog_projection([], **scope)["models"]
                if row["connection"] == "codex"} - _SEEDED

    assert listed(thread_id="destination") == {"codex/gpt-6.2-sol", "codex/gpt-6.1-sol"}
    assert listed() == {"codex/gpt-6.2-sol"}
    update_model("codex/gpt-6.1-sol", {"enabled": 0})
    assert listed(thread_id="destination") == {"codex/gpt-6.2-sol"}


def test_an_accounts_state_is_read_from_the_models_it_offers(accounts):  # noqa: F811
    """An older model nobody can pick must not make a limited account read as ready."""
    from connections.corsia_agent_account import _vendor_rows
    from llm.catalog import update_model

    db, default, _, _ = accounts
    _discover(db, "codex", default, _listed("gpt-6.2-sol", "gpt-6.1-sol"))

    def counted() -> set[str]:
        return {row["litellm_model"] for row in _vendor_rows("codex", db=db)[0]} - _SEEDED

    assert counted() == {"codex/gpt-6.2-sol"}
    update_model("codex/gpt-6.1-sol", {"enabled": 1})
    assert counted() == {"codex/gpt-6.2-sol", "codex/gpt-6.1-sol"}
