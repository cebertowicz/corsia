from __future__ import annotations

import json

import pytest

from delegation_fixtures import deleg_db  # noqa: F401
from tests.rule_worker_helpers import OWNER, world  # noqa: F401


def _row(model_id: str, status: str, **overrides) -> dict:
    row = {
        "id": model_id,
        "selector": model_id,
        "status": status,
        "usage": {"windows": [], "source": None, "observed_at": None, "stale": False},
    }
    row.update(overrides)
    return row


def test_scoped_delegation_keeps_the_api_label_after_an_earlier_removal(monkeypatch):
    import connections.vendor_accounts as accounts
    from llm.delegation_model import _account_label

    account = {
        "id": "default", "provider": "codex", "name": "Default", "source_home": "/home/example",
        "state": "signed_in", "is_default": True,
        "identity": {"plan": "Plus"},
    }
    calls = []
    monkeypatch.setattr(accounts, "get_account", lambda _id: account)
    monkeypatch.setattr(accounts, "list_accounts", lambda **kwargs: calls.append(kwargs) or [
        {"id": "removed", "provider": "codex", "state": "removed"}, account,
    ])

    assert _account_label("default") == "ChatGPT Plus"
    assert calls == [{"provider": "codex", "include_removed": True, "db": None}]


def test_scoped_refusal_names_the_canonical_label_and_account_id(deleg_db, monkeypatch):
    import llm.delegation_model as delegation_model

    monkeypatch.setattr(delegation_model, "_account_label", lambda account_id: "Personal")
    monkeypatch.setattr(delegation_model, "_scoped_rows", lambda *args: ([{
        "id": "codex/gpt-5-codex", "connection": "codex", "status": "ready",
        "runs_on": [{"account_id": "another-account", "selected": True, "status": "ready", "status_reason": None}],
    }], None))

    selected, refusal = delegation_model.eligible_delegation_model("codex/gpt-5-codex", account_id="account-42")

    assert selected is None
    assert "on account 'Personal' (account-42)" in refusal


def test_ready_selector_passes_through_as_canonical_id(deleg_db, monkeypatch):
    import llm.model_status as status
    from llm.delegation_model import eligible_delegation_model

    monkeypatch.setattr(status, "get_model_status_rows", lambda: [
        _row("anthropic/claude-3-5-sonnet", "ready"),
    ])

    selected, refusal = eligible_delegation_model("anthropic/claude-3-5-sonnet")

    assert (selected, refusal) == ("anthropic/claude-3-5-sonnet", None)


def test_unknown_usage_stays_eligible_but_limited_usage_refuses(deleg_db, monkeypatch):
    import llm.model_status as status
    from llm.delegation_model import eligible_delegation_model

    monkeypatch.setattr(status, "get_model_status_rows", lambda: [
        _row("anthropic/claude-3-5-sonnet", "ready", usage={"state": "unknown", "usable": True, "windows": []}),
        _row("anthropic/claude-3-5-opus", "unavailable", status_reason="usage_limited",
             usage={"state": "limited", "usable": False, "windows": []}),
    ])

    assert eligible_delegation_model("anthropic/claude-3-5-sonnet") == ("anthropic/claude-3-5-sonnet", None)
    selected, refusal = eligible_delegation_model("anthropic/claude-3-5-opus")
    assert selected is None
    assert "usage_limited" in refusal


def test_alias_selects_its_canonical_catalog_id(deleg_db, monkeypatch):
    import llm.model_status as status
    from llm.delegation_model import eligible_delegation_model

    deleg_db.execute(
        "INSERT INTO models (id,harness,provider,provider_model_id,litellm_model,display_name,"
        "backend,source,enabled,available,context_window,metadata_json,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("claude-code/sonnet-alias", "claude-code", "claude-code", "sonnet-alias",
         "claude-code/sonnet-alias", "Sonnet alias", "cc", "test", 1, 1, 200000,
         '{"alias_of":"claude-code/sonnet"}', "t", "t"),
    )
    deleg_db.commit()
    from vendor_account_fixtures import signed_in_default

    signed_in_default("claude-code", db=deleg_db)  # the Default lists the alias
    monkeypatch.setattr(status, "get_model_status_rows", lambda: [
        _row("claude-code/sonnet", "ready"),
    ])

    selected, refusal = eligible_delegation_model("claude-code/sonnet-alias")

    assert (selected, refusal) == ("claude-code/sonnet", None)


def _list_models(db, account: dict, models: dict[str, dict]) -> None:
    """What one signed-in Claude Code account lists now, stored as its discovery stores it."""
    from connections import harness_usage
    from connections.account_evidence import mark_discovery
    from connections.account_receipts import capture_receipt

    receipt = capture_receipt("claude-code", account_id=account["id"], db=db)
    evidence = {f"claude-code/{name}": {"available": True, "context_window": 200000, "display_name": name, **facts}
                for name, facts in models.items()}
    assert mark_discovery(account["id"], receipt=receipt, status="ready", models=evidence, db=db)
    db.commit()
    harness_usage.record_allowed(provider="claude-code", receipt=receipt, source="discovery", db=db)
    db.commit()


#: Claude Code 2.1.354 lists ``opus`` again; the full name 2.1.353 listed is kept as another name for it.
_LISTS_OPUS = {
    "opus": {"resolved_identity": "claude-opus-5-6"},
    "claude-opus-5-6": {"resolved_identity": "claude-opus-5-6", "alias_of": "opus"},
}


def _register_full_name(db, name: str = "opus") -> None:
    db.execute(
        "INSERT INTO models (id,harness,provider,provider_model_id,litellm_model,display_name,"
        "backend,source,enabled,available,metadata_json,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,1,0,'{}','t','t')",
        (f"claude-code/claude-{name}-5-6", "claude-code", "claude-code", f"claude-{name}-5-6",
         f"claude-code/claude-{name}-5-6", f"{name.title()} 5.6", "cc", "account_discovery"),
    )
    db.commit()


def _ready_claude_selectors(account_id: str | None = None) -> set[str]:
    from llm.account_catalog import effective_status
    from llm.model_status import get_model_status_rows, scoped_status_rows

    rows = get_model_status_rows() if account_id is None else scoped_status_rows(account_id=account_id)
    return {row["id"] for row in rows
            if row["connection"] == "claude-code" and effective_status(row)[0] == "ready"}


def test_a_ready_full_name_starts_when_the_short_name_is_hidden(deleg_db):
    """An update moved the listed name to ``opus``, whose stored row is hidden (#4472)."""
    from llm.delegation_model import eligible_delegation_model
    from vendor_account_fixtures import seed_default_account

    _register_full_name(deleg_db)
    _list_models(deleg_db, seed_default_account("claude-code", db=deleg_db), _LISTS_OPUS)
    assert eligible_delegation_model("claude-code/claude-opus-5-6") == ("claude-code/opus", None)

    deleg_db.execute("UPDATE models SET enabled=0 WHERE id='claude-code/opus'")
    deleg_db.commit()

    ready = _ready_claude_selectors()
    assert ready == {"claude-code/claude-opus-5-6"}
    for selector in ready:
        assert eligible_delegation_model(selector) == (selector, None)
    selected, refusal = eligible_delegation_model("claude-code/opus")
    assert selected is None and "hidden" in refusal


@pytest.mark.parametrize("own_model", ["claude-code/opus", "claude-code/claude-opus-5-6"])
def test_a_chats_own_switched_off_model_starts_under_either_of_its_names(deleg_db, own_model):
    """Switching off the listed name switches its second name off too; a chat set to either keeps its workers."""
    from llm.catalog import update_model
    from llm.delegation_model import eligible_delegation_model
    from vendor_account_fixtures import seed_default_account

    _register_full_name(deleg_db)
    _list_models(deleg_db, seed_default_account("claude-code", db=deleg_db), _LISTS_OPUS)
    assert update_model("claude-code/opus", {"enabled": 0})
    assert _ready_claude_selectors() == set()

    assert eligible_delegation_model(own_model, own=True) == (own_model, None)
    selected, refusal = eligible_delegation_model(own_model)
    assert selected is None and "hidden" in refusal


def test_a_switched_off_native_model_is_withdrawn_even_from_its_own_chat(deleg_db):
    from llm.delegation_model import eligible_delegation_model

    deleg_db.execute("UPDATE models SET enabled = 0 WHERE id = ?", ("anthropic/claude-3-5-sonnet",))
    deleg_db.commit()
    selected, refusal = eligible_delegation_model("anthropic/claude-3-5-sonnet", own=True)
    assert selected is None and "hidden" in refusal


def test_a_ready_full_name_starts_on_an_account_that_does_not_list_the_short_name(deleg_db):
    """One account was read after the update and another before it; each starts the name it lists."""
    from connections.vendor_accounts import add_account, get_account, set_account_state
    from llm.delegation_model import eligible_delegation_model
    from vendor_account_fixtures import seed_default_account

    _register_full_name(deleg_db)
    _list_models(deleg_db, seed_default_account("claude-code", db=deleg_db), _LISTS_OPUS)
    other = add_account("claude-code", "Not read since the update", db=deleg_db)
    deleg_db.commit()
    set_account_state(other["id"], "signed_in", expected_revision=other["revision"], db=deleg_db)
    deleg_db.commit()
    other = get_account(other["id"], db=deleg_db)
    _list_models(deleg_db, other, {"claude-opus-5-6": {"resolved_identity": "claude-opus-5-6"}})

    ready = _ready_claude_selectors(other["id"])
    assert ready == {"claude-code/claude-opus-5-6"}
    for selector in ready:
        assert eligible_delegation_model(selector, account_id=other["id"]) == (selector, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("in_project", [True, False])
@pytest.mark.parametrize("name", ["opus", "sonnet"])
async def test_the_full_name_model_catalog_offers_starts_a_worker_on_it(world, name, in_project):  # noqa: F811
    """What an agent does (#4472): read ``model_catalog``, then pass a ready selector to ``delegate_task``."""
    from infra.database import get_db
    from tests.test_effort_at_spawn import _wait_child_launch
    from tools.delegate_task import DelegateTaskTool
    from tools.model_catalog import ModelCatalogTool
    from vendor_account_fixtures import seed_default_account

    short, full, identity = f"claude-code/{name}", f"claude-code/claude-{name}-5-6", f"claude-{name}-5-6"
    db = get_db()
    _register_full_name(db, name)
    _list_models(db, seed_default_account("claude-code", db=db), {
        name: {"resolved_identity": identity},
        identity: {"resolved_identity": identity, "alias_of": name},
    })
    assert db.execute("UPDATE models SET enabled=0 WHERE id=?", (short,)).rowcount == 1
    if not in_project:
        db.execute("UPDATE threads SET project_id=NULL WHERE id=?", (OWNER,))
    db.commit()

    catalog = json.loads(await ModelCatalogTool().execute(_thread_id=OWNER))
    offered = [line["selector"] for line in catalog["models"]
               if line["selector"].startswith("claude-code/") and line["status"] == "ready"]
    assert offered == [full]

    receipt = json.loads(await DelegateTaskTool().execute(task="do it", model=full, _thread_id=OWNER))
    assert receipt["model"] == full
    child = get_db().execute("SELECT model FROM threads WHERE id=?", (receipt["thread_id"],)).fetchone()
    assert child["model"] == full
    argv = await _wait_child_launch(world, receipt["thread_id"])
    assert argv is not None, "the worker's process never started"
    assert argv[argv.index("--model") + 1] == identity


@pytest.mark.parametrize("status_name, reason", [
    ("unavailable", "usage_limited"),
    ("available", "available"),
])
def test_non_ready_selector_refuses_with_ready_usage(deleg_db, monkeypatch, status_name, reason):
    import llm.model_status as status
    from llm.delegation_model import eligible_delegation_model

    monkeypatch.setattr(status, "get_model_status_rows", lambda: [
        _row("anthropic/claude-3-5-sonnet", status_name, status_reason=reason),
        _row("anthropic/claude-3-5-opus", "ready", usage={
            "windows": [{"kind": "five_hour", "used_percent": 42}],
            "source": "reported", "observed_at": "now", "stale": False,
        }),
    ])

    selected, refusal = eligible_delegation_model("anthropic/claude-3-5-sonnet")

    assert selected is None
    assert reason in refusal
    assert 'anthropic/claude-3-5-opus (usage {"observed_at": "now", "source": "reported", "stale": false, "windows": [{"kind": "five_hour", "used_percent": 42}]})' in refusal


def test_hidden_and_unknown_selectors_refuse_distinctly(deleg_db, monkeypatch):
    import llm.model_status as status
    from llm.delegation_model import eligible_delegation_model

    monkeypatch.setattr(status, "get_model_status_rows", lambda: [
        _row("anthropic/claude-3-5-opus", "ready"),
    ])
    deleg_db.execute("UPDATE models SET enabled = 0 WHERE id = ?", ("anthropic/claude-3-5-sonnet",))
    deleg_db.commit()

    _, hidden = eligible_delegation_model("anthropic/claude-3-5-sonnet")
    _, unknown = eligible_delegation_model("does-not-exist")

    assert "hidden" in hidden
    assert "do not retry it" in hidden
    assert "unknown" in unknown


@pytest.mark.asyncio
async def test_all_delegation_tools_refuse_limited_selector(deleg_db, monkeypatch):
    import llm.model_status as status
    from tools.delegate_task import DelegateTaskTool
    from tools.delegation import DelegateCreateThreadTool
    from tools.delegation_model import DelegateSetModelTool

    def rows(**_scope):
        return [_row("anthropic/claude-3-5-sonnet", "unavailable", status_reason="usage_limited"),
                _row("anthropic/claude-3-5-opus", "ready")]

    monkeypatch.setattr(status, "get_model_status_rows", rows)
    monkeypatch.setattr(status, "scoped_status_rows", rows)

    create = await DelegateCreateThreadTool().execute(
        model="anthropic/claude-3-5-sonnet", _thread_id="sender-self",
    )
    task = await DelegateTaskTool().execute(
        task="do not dispatch", model="anthropic/claude-3-5-sonnet",
        plan_node_id="none", _thread_id="sender-self",
    )
    switch = await DelegateSetModelTool().execute(
        "missing-target", "anthropic/claude-3-5-sonnet", _thread_id="sender-self",
    )

    for result in (create, task, switch):
        assert "usage_limited" in result
        assert "anthropic/claude-3-5-opus" in result


@pytest.mark.asyncio
async def test_model_catalog_tool_returns_the_agent_view_of_the_shared_projection(monkeypatch):
    import api.models as api_models
    import llm.model_catalog_projection as projection
    from tools import model_catalog

    payload = {"models": [_row("m", "ready")], "local_server_load": {}}
    monkeypatch.setattr(api_models, "running_local_threads", lambda: 2)
    monkeypatch.setattr(projection, "model_catalog_projection", lambda: payload)

    assert json.loads(await model_catalog.ModelCatalogTool().execute()) == {
        "models": [{"selector": "m", "status": "ready", "vision": False}],
        "not_loaded": [], "accounts": {}, "active_local_threads": 2, "local_server_load": {},
    }
