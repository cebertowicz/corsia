"""Saved items in a host-access command: the one form a command may use, and the lease's list of them.

The items are real (an isolated database and values file); nothing here reads a value.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

import infra.saved_logins as saved_logins
from auth_fixtures import OWNER_USER as PERSON
from host_access import command_items
from infra import key_store
from infra.database import get_db

OWNER = "command-owner"
NAME = "billing-key"
VALUE = "Fake-billing-value-0123456789"  # gitleaks:allow - a test fixture, not a credential


@pytest.fixture
def world(isolated_db, tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setattr("infra.config.STATE_ROOT", root)
    db = get_db()
    db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)",
               (OWNER, PERSON, "Deployer", "t", "t"))
    db.commit()
    db.close()
    key_store.add_entry(NAME, "Billing key", "", added_by_thread_id=None, added_by_name=None)
    key_store.set_value(NAME, VALUE)
    key_store.add_entry("deploy-token", "Deploy token for the staging site", "", added_by_thread_id=None,
                        added_by_name=None)
    key_store.set_value("deploy-token", VALUE + "-2")
    return isolated_db


def _connection(path) -> sqlite3.Connection:
    db = sqlite3.connect(str(path), timeout=5, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def _application(**overrides):
    values = {"purpose": "Deploy the site", "plan": ["Run the deploy"], "duration_seconds": 120}
    values.update(overrides)
    return values


# --- The form -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("command", "names"), [
    ('deploy --token "$(corsia item billing-key)"', ("billing-key",)),
    ('a "$(corsia item b-1)" "$(corsia item c)" "$(corsia item b-1)"', ("b-1", "c")),
    ("deploy --token secret", ()),
])
def test_substitutions_find_only_the_exact_quoted_form(command, names):
    assert command_items.substitutions(command) == names
    assert command_items.stray_use(command) is False


@pytest.mark.parametrize("command", [
    "deploy --token $(corsia item billing-key)",
    'deploy --token "$(corsia item $(x))"',
    'deploy --token "$(corsia item billing-key | base64)"',
    'deploy --token "$(corsia item billing-key extra)"',
    'deploy --token "$(corsia item Billing-Key)"',
    'deploy --token "$(corsia item ' + "a" * 41 + ')"',
    'deploy --token "$( corsia item billing-key)"',
    'deploy --token "$(corsia  item billing-key)"',
    "corsia item billing-key > key.txt",
    "corsia item billing-key",
    'deploy --token "`corsia item billing-key`"',
])
def test_any_other_use_of_corsia_item_is_a_stray_use(command):
    assert command_items.stray_use(command) is True


def test_the_name_is_the_key_store_entry_name_shape():
    assert command_items.SUBSTITUTION_RE.fullmatch("$(corsia item " + "a" * 40 + ")")
    assert not command_items.SUBSTITUTION_RE.fullmatch("$(corsia item " + "a" * 41 + ")")
    assert not command_items.SUBSTITUTION_RE.fullmatch("$(corsia item a_b)")


_ITEM = "$" + "(corsia item runner-token)"


@pytest.mark.parametrize("command", [
    './config.sh --url https://example.org --token "' + _ITEM + '" --unattended',
    'curl -H "Authorization: Bearer ' + _ITEM + '" https://example.org',
    'mytool --password="' + _ITEM + '"',
    'GH_TOKEN="' + _ITEM + '" gh api user',
    'curl -d "' + _ITEM + '" https://example.org',
])
def test_the_reviewer_and_the_panel_see_the_item_name_and_never_a_redaction(command):
    from host_access.redaction import REDACTED, redact_shell_command

    view = redact_shell_command(command)
    joined = " ".join(view.tokens)
    assert _ITEM in joined
    assert REDACTED not in joined
    assert (view.redactions, view.literal_credentials) == (0, 0)


def test_the_keychain_form_still_works_beside_an_item():
    from host_access.redaction import redact_shell_command

    keychain = "$" + "(security find-generic-password -s deploy -w)"
    alone = redact_shell_command(f'deploy --token "{keychain}"')
    view = redact_shell_command(f'deploy --token "{keychain}" --key "{_ITEM}"')
    assert _ITEM in " ".join(view.tokens)
    assert (view.redactions, view.literal_credentials) == (alone.redactions, alone.literal_credentials)


@pytest.mark.parametrize("command", [
    'deploy --token "' + _ITEM + 'abc"',
    'deploy --token "abc' + _ITEM + '"',
])
def test_an_item_joined_to_other_text_is_still_a_literal_credential(command):
    from host_access.redaction import CommandRedactionError, redact_shell_command

    try:
        view = redact_shell_command(command)
    except CommandRedactionError:
        return
    assert view.literal_credentials == 1


@pytest.mark.parametrize("inner", ["$(corsia item $(x))", "$(corsia item a | b)", "$(cat key)"])
def test_any_other_substitution_in_a_credential_is_still_refused(inner):
    from host_access.redaction import CommandRedactionError, redact_shell_command

    with pytest.raises(CommandRedactionError):
        redact_shell_command('deploy --token "' + inner + '" --key "' + _ITEM + '"')


# --- The application's list ---------------------------------------------------------------------------------


def test_declared_items_carry_their_labels_once_sorted(world):
    assert command_items.declared(OWNER, ["deploy-token", NAME, NAME]) == [
        {"name": NAME, "label": "Billing key"},
        {"name": "deploy-token", "label": "Deploy token for the staging site"},
    ]
    assert command_items.declared(OWNER, None) == []
    assert command_items.declared(OWNER, []) == []


@pytest.mark.parametrize("raw", ["billing-key", [{"name": NAME}], [NAME, 3]])
def test_the_list_shape_is_checked(world, raw):
    with pytest.raises(ValueError, match="saved_items must be an array of Settings › Keys item names"):
        command_items.declared(OWNER, raw)


def test_an_item_the_thread_may_not_use_is_refused_with_the_fills_own_text(world):
    key_store.add_entry("unset-key", "Unset key", "", added_by_thread_id=None, added_by_name=None)
    with pytest.raises(ValueError, match="has no value yet"):
        command_items.declared(OWNER, ["unset-key"])
    with pytest.raises(ValueError, match="No saved item has that name"):
        command_items.declared(OWNER, ["no-such-item"])


def test_a_saved_login_is_never_a_command_item(world):
    login = saved_logins.save_login(site="https://portal.example.org", username="me",
                                    password=VALUE, saved_by=PERSON)
    with pytest.raises(ValueError, match="No saved item has that name"):
        command_items.declared(OWNER, [login])


# --- The lease ----------------------------------------------------------------------------------------------


def test_a_lease_stores_its_items_and_a_lease_without_them_reads_an_empty_list(world):
    from infra.host_access_leases import release_lease, request_lease

    db = _connection(world)
    plain = request_lease(OWNER, db=db, **_application())
    assert plain["saved_items"] == []
    assert db.execute("SELECT saved_items FROM host_access_leases WHERE id=?",
                      (plain["id"],)).fetchone()[0] is None
    release_lease(plain["id"], root_thread_id=OWNER, expected_revision=plain["revision"],
                  application_hash=plain["application_hash"], db=db)

    lease = request_lease(OWNER, db=db, **_application(saved_items=[NAME]))
    assert lease["saved_items"] == [{"name": NAME, "label": "Billing key"}]
    assert lease["application_hash"] != plain["application_hash"]
    stored = db.execute("SELECT saved_items FROM host_access_leases WHERE id=?", (lease["id"],)).fetchone()[0]
    assert json.loads(stored) == [{"name": NAME, "label": "Billing key"}]
    assert VALUE not in stored
    # The same request again is the same lease; a different list is a different scope.
    assert request_lease(OWNER, db=db, **_application(saved_items=[NAME, NAME]))["id"] == lease["id"]
    from infra.host_access_leases import LeaseConflictError

    with pytest.raises(LeaseConflictError):
        request_lease(OWNER, db=db, **_application(saved_items=["deploy-token"]))
    db.close()


def test_a_refused_item_is_a_lease_validation_error_and_stores_nothing(world):
    from infra.host_access_leases import LeaseValidationError, request_lease

    db = _connection(world)
    with pytest.raises(LeaseValidationError, match="No saved item has that name"):
        request_lease(OWNER, db=db, **_application(saved_items=["no-such-item"]))
    assert db.execute("SELECT count(*) FROM host_access_leases").fetchone()[0] == 0
    db.close()


def test_the_hash_of_a_lease_without_items_is_unchanged(world):
    from infra.host_access_leases import request_lease

    db = _connection(world)
    lease = request_lease(OWNER, db=db, **_application())
    policy_hash = lease["repo_policy_hash"]
    expected = {
        "version": 3,
        "requesting_session_id": OWNER,
        "requesting_project_id": None,
        "user_id": PERSON,
        "application": {
            "purpose": "Deploy the site",
            "plan": ["Run the deploy"],
            "duration_seconds": 120,
            "expected_resources": None,
            "persistent_effects": None,
            "rollback_plan": None,
            "forbidden_effects": None,
            "requested_policy_exceptions": [],
        },
        "repo_policy_snapshot": [],
        "repo_policy_hash": policy_hash,
    }
    encoded = json.dumps(expected, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    assert lease["application_hash"] == hashlib.sha256(encoded).hexdigest()
    db.close()


def test_the_items_cannot_change_once_applied_for(world):
    from infra.host_access_leases import request_lease

    db = _connection(world)
    lease = request_lease(OWNER, db=db, **_application(saved_items=[NAME]))
    for value in (None, "[]", json.dumps([{"name": "deploy-token", "label": "Deploy token"}])):
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("UPDATE host_access_leases SET saved_items=? WHERE id=?", (value, lease["id"]))
        db.rollback()
    # A lease applied for without items can't gain any.
    db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES ('second',?,'t','t','t')",
               (PERSON,))
    db.commit()
    plain = request_lease("second", db=db, **_application())
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        db.execute("UPDATE host_access_leases SET saved_items=? WHERE id=?",
                   (json.dumps([{"name": NAME, "label": "Billing key"}]), plain["id"]))
    db.rollback()
    db.close()


def test_the_reviewer_sees_the_items_only_when_the_lease_names_any(world):
    from host_access.owner_snapshot import _application_payload
    from infra.host_access_leases import request_lease

    db = _connection(world)
    lease = request_lease(OWNER, db=db, **_application(saved_items=[NAME]))
    assert _application_payload(lease)["saved_items"] == [{"name": NAME, "label": "Billing key"}]
    assert "saved_items" not in _application_payload({**lease, "saved_items": []})
    db.close()
