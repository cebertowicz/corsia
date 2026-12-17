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
    with pytest.raises(ValueError, match="saved_items must be an array of Settings › Credentials item names"):
        command_items.declared(OWNER, raw)


def test_more_than_the_cap_is_refused_before_any_lookup(world, monkeypatch):
    from infra import saved_item_fills
    from infra.host_access_lease_types import MAX_SAVED_ITEMS

    looked_up: list[str] = []
    real = saved_item_fills.usable_item

    def counting(thread_id, name):
        looked_up.append(name)
        return real(thread_id, name)

    monkeypatch.setattr(saved_item_fills, "usable_item", counting)
    with pytest.raises(ValueError, match=r"^saved_items lists at most 20 items\.$"):
        command_items.declared(OWNER, [NAME] * (MAX_SAVED_ITEMS + 1))
    assert looked_up == []
    assert command_items.declared(OWNER, [NAME] * MAX_SAVED_ITEMS) == [{"name": NAME, "label": "Billing key"}]
    assert looked_up == [NAME]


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


def test_both_reviewers_refuse_a_value_printed_saved_or_reshaped_and_name_the_fix():
    from host_access.review_policy import ACTION_REVIEW_POLICY, APPLICATION_REVIEW_SYSTEM_POLICY

    for policy in (ACTION_REVIEW_POLICY, APPLICATION_REVIEW_SYSTEM_POLICY):
        assert "prints, saves, logs, pipes or reshapes the value" in policy
        for example in ("echo", "tee", "base64", "xxd"):
            assert example in policy
        assert "into the program's input as exactly printf '%s' \"$(corsia item NAME)\" | PROGRAM" in policy
        assert "so the value never enters any process's argument list" in policy
        assert ("redefining or disabling printf by any route (a function, enable, alias, or inside eval or "
                "bash -c text), and a receiver that turns its input into arguments (xargs or similar)") in policy
        assert ('Its reason says to pass "$(corsia item NAME)" straight to the program\'s argument, '
                "or through that one printf pipe.") in policy


# --- The gate -----------------------------------------------------------------------------------------------


def _gate_lease(items=()):
    return {"id": "lease-1", "revision": 4, "application_hash": "a" * 64, "state": "active",
            "saved_items": [{"name": name, "label": name.title()} for name in items]}


@pytest.fixture
def gate(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from tools import host_access_gate

    calls = SimpleNamespace(resolved=[], reviews=[], lease=_gate_lease([NAME]), tmp=tmp_path, module=host_access_gate)

    async def resolve(thread_id):
        calls.resolved.append(thread_id)
        return calls.lease

    async def review(lease_id, **kwargs):
        calls.reviews.append(kwargs)
        return {"lease": calls.lease, "review": {
            "lease_id": lease_id, "lease_revision": 4, "thread_id": "thread-1", "tool_name": "bash",
            "action_hash": kwargs["action_hash"], "verdict": "allow", "permit_id": "permit-1",
            "permit_expires_at": "2026-07-18T12:00:10+00:00"}}

    monkeypatch.setattr(host_access_gate, "_resolve_active_lease", resolve)
    monkeypatch.setattr(host_access_gate, "_review_host_action", review)
    return calls


async def _authorize(gate, **params):
    from types import SimpleNamespace

    tool = SimpleNamespace(_workspace=None, _allowed_dir=None, working_dir=str(gate.tmp), default_timeout=120)
    return await gate.module.authorize_host_action(
        thread_id="thread-1", project_id=None, tool=tool, tool_name="bash", params=params)


_DEPLOY = 'deploy --token "$' + '(corsia item ' + NAME + ')"'
_S1 = ("Saved items reach only host-access commands. Ask for host access with billing-key in saved_items, "
       "then run this command with host: true.")
_S2 = ("A command that uses a saved item runs only in the foreground, so CORSIA can hide the value in its output. "
       "Run it again without background or long_running.")
_S3 = ('Write a saved item exactly as "$(corsia item NAME)", in its own double quotes with nothing else inside '
       'them, for example --token "$(corsia item NAME)" or --password="$(corsia item NAME)". To give it to a '
       "program's input instead, write exactly printf '%s' \"$(corsia item NAME)\" | PROGRAM, with the bare "
       "printf first and the pipe straight into the program; then the value never enters any process's argument "
       "list. Any other use of corsia item, or of printf with one, is refused.")
_TO_FILE = ("A command that uses a saved item can't write its output to a file; CORSIA hides the value only in "
            "what it returns to you. Drop the redirect.")
_QUOTED = '"$' + '(corsia item ' + NAME + ')"'


@pytest.mark.asyncio
@pytest.mark.parametrize("with_lease", [False, True])
async def test_an_ordinary_shell_is_refused_with_the_one_line(gate, with_lease):
    gate.lease = _gate_lease([NAME]) if with_lease else None
    with pytest.raises(gate.module.HostAccessBlocked) as refused:
        await _authorize(gate, command=_DEPLOY)
    assert str(refused.value) == _S1
    assert gate.reviews == [] and gate.resolved == []


@pytest.mark.asyncio
async def test_an_ordinary_shell_without_an_item_is_unchanged(gate):
    authorization = await _authorize(gate, command="git status")
    assert authorization._permit is None and gate.resolved == []


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["background", "long_running"])
async def test_a_host_command_with_an_item_runs_only_in_the_foreground(gate, flag):
    with pytest.raises(gate.module.HostAccessBlocked) as refused:
        await _authorize(gate, command=_DEPLOY, host=True, **{flag: True})
    assert str(refused.value) == _S2
    assert gate.reviews == []


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [
    "corsia item billing-key > key.txt",
    "deploy --token $" + "(corsia item billing-key)",
    _DEPLOY + " && corsia item billing-key",
])
async def test_a_host_command_using_corsia_item_any_other_way_is_refused(gate, command):
    with pytest.raises(gate.module.HostAccessBlocked) as refused:
        await _authorize(gate, command=command, host=True)
    assert str(refused.value) == _S3
    assert gate.reviews == []


@pytest.mark.asyncio
async def test_a_host_command_naming_an_item_the_lease_does_not_list_is_refused_before_review(gate):
    gate.lease = _gate_lease(["deploy-token"])
    with pytest.raises(gate.module.HostAccessBlocked) as refused:
        await _authorize(gate, command=_DEPLOY, host=True)
    assert str(refused.value) == ("This host access doesn't list the saved item billing-key. "
                                  "Ask for host access that lists it in saved_items.")
    assert gate.reviews == []
    gate.lease = _gate_lease()
    with pytest.raises(gate.module.HostAccessBlocked, match="doesn't list the saved item billing-key"):
        await _authorize(gate, command=_DEPLOY, host=True)


@pytest.mark.asyncio
async def test_a_listed_item_goes_to_review_with_its_name_visible(gate):
    authorization = await _authorize(gate, command=_DEPLOY, host=True)
    assert authorization._permit is not None
    (review,) = gate.reviews
    assert "$" + "(corsia item billing-key)" in review["redacted_descriptor"]["command"]["tokens"]


# The guard holds the exact quoted text anywhere, a word of its own or joined to text before it; a pipe out of
# the program, a here-string or echo reaches the reviewer, whose rule refuses what exposes the value.
@pytest.mark.asyncio
@pytest.mark.parametrize("command", [
    "flyctl secrets set SMTP_PASSWORD=" + _QUOTED,
    "prog <<< " + _QUOTED,
    _DEPLOY + " | jq .",
    "echo " + _QUOTED + " | prog",
])
async def test_the_guard_passes_the_quoted_form_anywhere_and_leaves_its_use_to_the_reviewer(gate, command):
    authorization = await _authorize(gate, command=command, host=True)
    assert authorization._permit is not None and len(gate.reviews) == 1


@pytest.mark.asyncio
async def test_text_inside_the_same_quotes_is_refused(gate):
    with pytest.raises(gate.module.HostAccessBlocked) as refused:
        await _authorize(gate, command='"V=$' + '(corsia item ' + NAME + ')"', host=True)
    assert str(refused.value) == _S3
    assert gate.reviews == []


@pytest.mark.asyncio
@pytest.mark.parametrize("redirect", [
    "> out.txt", ">out.txt", ">> out.txt", "&> out.txt", "&>> out.txt", ">| out.txt", "1> out.txt",
    "2> err.txt", "2>> err.txt", ">& out.txt", "1<> out.txt", "> >(tee out.txt)", '> "$OUT"',
])
async def test_a_command_with_an_item_cannot_write_its_output_to_a_file(gate, redirect):
    with pytest.raises(gate.module.HostAccessBlocked) as refused:
        await _authorize(gate, command=f"{_DEPLOY} {redirect}", host=True)
    assert str(refused.value) == _TO_FILE
    assert gate.reviews == []


@pytest.mark.asyncio
@pytest.mark.parametrize("redirect", [
    "2>&1", ">&2", "2>&-", ">/dev/null", "2> /dev/null", "&> /dev/null", "< input.txt",
    '">" out.txt', "'>' out.txt", "a\\>b", "--sep='a>b'",
])
async def test_descriptors_dev_null_input_and_quoted_angle_brackets_are_not_file_writes(gate, redirect):
    authorization = await _authorize(gate, command=f"{_DEPLOY} {redirect}", host=True)
    assert authorization._permit is not None


def test_a_redirect_without_an_item_is_not_this_guards_business():
    assert command_items.refusal_before_lease("make > build.log", host=True, background=False,
                                              long_running=False) is None


# --- The input form -----------------------------------------------------------------------------------------

_INPUT = "printf '%s' " + _QUOTED


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [
    _INPUT + " | gh auth login --with-token",
    "printf '%s\\n' " + _QUOTED + " | gh auth login --with-token",
    _INPUT + "|prog",
    "cd site && " + _INPUT + " | prog --stdin | jq .",
    _INPUT + " | X=1 prog",
])
async def test_the_exact_input_form_goes_to_review(gate, command):
    authorization = await _authorize(gate, command=command, host=True)
    assert authorization._permit is not None and len(gate.reviews) == 1
    assert "$" + "(corsia item billing-key)" in gate.reviews[0]["redacted_descriptor"]["command"]["tokens"]


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [
    "/usr/bin/" + _INPUT + " | prog",
    "command " + _INPUT + " | prog",
    "env " + _INPUT + " | prog",
    "builtin " + _INPUT + " | prog",
    "\\" + _INPUT + " | prog",
    "p'rint'f '%s' " + _QUOTED + " | prog",
    "X=1 " + _INPUT + " | prog",
    _INPUT + " " + _QUOTED + " | prog",
    "printf '%s' extra " + _QUOTED + " | prog",
    "printf " + _QUOTED + " | prog",
    'printf "%s" ' + _QUOTED + " | prog",
    "printf 'V=%s\\n' " + _QUOTED + " | prog",
    "printf -v copy '%s' " + _QUOTED + "; prog",
    _INPUT,
    _INPUT + "; prog",
    _INPUT + " |& prog",
    _INPUT + " 2>&1 | prog",
    _INPUT + " | tee copy | prog",
    _INPUT + " | /usr/bin/tee copy",
    _INPUT + " | printf '%s' x",
    _INPUT + " | " + _INPUT + " | prog",
    "feed | " + _INPUT + " | prog",
    "(" + _INPUT + ") | prog",
    "{ " + _INPUT + "; } | prog",
])
async def test_any_other_printf_of_an_item_is_refused_before_review(gate, command):
    with pytest.raises(gate.module.HostAccessBlocked) as refused:
        await _authorize(gate, command=command, host=True)
    assert str(refused.value) == _S3
    assert gate.reviews == []


_WRAP = '{ /usr/bin/printf "$@"; }'


# Each of these would put the value in a process's argument list: a printf function or alias that runs the
# program, printf turned off as a builtin so PATH finds the program, or a receiver that makes its input arguments.
@pytest.mark.asyncio
@pytest.mark.parametrize("command", [
    "printf() " + _WRAP + "; " + _INPUT + " | cat",
    "printf () " + _WRAP + "; " + _INPUT + " | cat",
    "function printf " + _WRAP + "; " + _INPUT + " | cat",
    "function  printf() " + _WRAP + "; " + _INPUT + " | cat",
    "printf() " + _WRAP + "\n" + _INPUT + " | cat",
    "enable -n printf; " + _INPUT + " | cat",
    "builtin enable -n printf; " + _INPUT + " | cat",
    "alias printf=/usr/bin/printf\n" + _INPUT + " | cat",
    _INPUT + " | xargs echo",
    _INPUT + " | /usr/bin/xargs -0 prog",
])
async def test_a_printf_that_would_not_be_the_builtin_or_a_receiver_that_makes_arguments_is_refused(gate, command):
    with pytest.raises(gate.module.HostAccessBlocked) as refused:
        await _authorize(gate, command=command, host=True)
    assert str(refused.value) == _S3
    assert gate.reviews == []


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [
    _DEPLOY + " --feature enable",
    _DEPLOY + " --alias prod",
    "tool 'printf(x)' --token " + _QUOTED,
])
async def test_the_words_only_as_arguments_are_not_refused(gate, command):
    authorization = await _authorize(gate, command=command, host=True)
    assert authorization._permit is not None and len(gate.reviews) == 1


def test_enable_or_a_printf_function_without_an_item_is_not_this_guards_business():
    for command in ("enable -n printf; printf hi", "printf() { :; }; printf x"):
        assert command_items.refusal_before_lease(command, host=True, background=False, long_running=False) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("redirect", ["> out.txt", ">> out.txt", "2> err.txt"])
async def test_the_input_form_still_cannot_write_its_output_to_a_file(gate, redirect):
    with pytest.raises(gate.module.HostAccessBlocked) as refused:
        await _authorize(gate, command=f"{_INPUT} | prog {redirect}", host=True)
    assert str(refused.value) == _TO_FILE
    assert gate.reviews == []
