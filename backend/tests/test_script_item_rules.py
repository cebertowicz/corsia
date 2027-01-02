"""Which rule-started runs of a script with saved items get them: only the rules the person's approval names,
each unchanged since. Real intake, evaluation, runner and settlement; only the sandboxed process is faked."""
from __future__ import annotations

from dataclasses import dataclass

import pytest

from automation import schedules, script_decisions, script_rule_binding, script_runner, script_schedules, script_tree
from automation.script_readings import ITEMS_WITHHELD
from automation.script_sandbox import ScriptRun
from infra import key_store
from infra.database import get_db
from tests.test_event_rules_run_script import OWNER, _emit, _outcomes, _rule, _sweep, world  # noqa: F401

NAME = "billing-key"
VALUE = "Fake-billing-value-0123456789"  # gitleaks:allow - a test fixture, not a credential
_SAVED = [{"name": NAME, "label": "Billing key", "place": "api.example.com"}]


def test_worker_result_trigger_label_names_the_agent():
    from events.connectors import readable
    from events.connectors import worker

    assert readable(worker.NAMESPACE, worker.RESULT, [])['event_label'] == (
        'the agent finishes with a result'
    )
    assert readable(worker.NAMESPACE, worker.NO_RESULT, [])['event_label'] == (
        'the agent stops without a result'
    )


@dataclass
class Call:
    rule_id: str | None
    withheld: bool | None


@pytest.fixture
def pending(world, tmp_path, monkeypatch):  # noqa: F811 - the imported fixture
    """A script with a saved item, registered and waiting for the person; every run's items recorded."""
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setattr("infra.config.STATE_ROOT", root)
    key_store.add_entry(NAME, "Billing key", "", added_by_thread_id=None, added_by_name=None)
    key_store.set_value(NAME, VALUE)
    folder = tmp_path / "script"
    folder.mkdir()
    path = folder / "uses.sh"
    path.write_text("# uses an item\n")
    auth = {"state": "pending", "application_hash": "a" * 64, "purpose": "work", "user_request": "please",
            "trigger": {"cadence_seconds": None}, "review": {"reason": "fine"}, "saved_items": _SAVED,
            "tree_sha256": script_tree.tree_sha256(script_tree.read_tree(path))}
    db = get_db()
    try:
        db.execute("INSERT INTO projects (id,name,status,created_at,updated_at) VALUES (?,?,?,?,?)",
                   ("project-a", "Project A", "active", "t", "t"))
        schedule = script_schedules.create_script(
            OWNER, "project-a", script_path=path, script_sha256=script_schedules.file_sha256(path),
            cadence_seconds=None, series=[], timeout_seconds=30, now="2026-01-01T00:00:00+00:00", db=db,
            authentication=auth)
        db.commit()
        user = db.execute("SELECT user_id FROM threads WHERE id=?", (OWNER,)).fetchone()[0]
    finally:
        db.close()
    calls: list[Call] = []
    exits: list[int] = []
    stderr: list[bytes] = []

    async def fake(thread_id, project_id, script, *, run_id, timeout_seconds, authenticated=False,
                   saved_items=None, stdin=None, trace=(), rule_id=None, github_repo=None):
        assert authenticated
        calls.append(Call(rule_id, None if saved_items is None else saved_items.withheld))
        return ScriptRun(exits[0] if exits else 0, b"", stderr[0] if stderr else b"", False)

    monkeypatch.setattr(script_runner, "run_script", fake)
    return {"id": schedule.id, "user": user, "calls": calls, "exits": exits, "stderr": stderr}


def _loaded(pending) -> dict:  # noqa: F811
    return next(row for row in script_decisions.pending(pending["user"], None) if row["id"] == pending["id"])


@pytest.mark.parametrize("title", ["Release checks", "", None])
def test_script_chat_matches_its_trigger_writer(pending, title):
    _rule(pending["id"])
    db = get_db()
    try:
        db.execute("UPDATE threads SET title=? WHERE id=?", (title, OWNER))
        db.commit()
    finally:
        db.close()
    loaded = _loaded(pending)
    assert loaded["script_chat"] == (title or None)
    assert loaded["script_chat"] == (loaded["rules"][0]["written_by"] or None)


def test_missing_project_refuses_saved_item_scope(world):
    from automation.script_items import require_scope

    with pytest.raises(ValueError, match="isn't available"):
        require_scope(OWNER, 'item', NAME, 'Billing key')


def test_a_rule_on_a_pending_script_is_accepted_and_starts_no_run(pending):
    rule = _rule(pending["id"])
    assert rule["script_id"] == pending["id"]
    _emit()
    _sweep()
    assert pending["calls"] == []
    assert _outcomes(rule["id"])[0][0] != "ran"


def test_approval_binds_the_rules_it_was_shown(pending):
    rule = _rule(pending["id"])
    loaded = _loaded(pending)
    assert loaded["saved_items"] == [{"label": "Billing key", "place": "api.example.com"}]
    db = get_db()
    try:
        writer = db.execute("SELECT title FROM threads WHERE id=?", (OWNER,)).fetchone()[0]
        bound = script_rule_binding.bindings_for([pending["id"]], db)[pending["id"]]
    finally:
        db.close()
    # The panel lists each rule it binds, and its hash is the one decide() checks.
    assert loaded["rules"] == [{"connector": "qa", "event_type": "route", "written_by": writer,
                                "match": [{"field": "code", "op": "present", "value": None}],
                                "source_label": None, "event_label": None, "field_labels": {}, "field_phrases": {},
                                 "value_labels": {}}]
    assert loaded["rules_hash"] == script_rule_binding.rules_hash(bound) and bound[0][0] == rule["id"]
    added = _rule(pending["id"], event_type="two")  # a rule added after the panel loaded
    with pytest.raises(ValueError, match=script_decisions.NOT_CURRENT):
        script_decisions.decide(pending["id"], pending["user"], "a" * 64, True, loaded["rules_hash"])
    loaded = _loaded(pending)
    script_decisions.decide(pending["id"], pending["user"], "a" * 64, True, loaded["rules_hash"])
    db = get_db()
    try:
        stored = schedules.get(pending["id"], db=db).payload["authentication"]
    finally:
        db.close()
    assert stored["state"] == "approved"
    assert sorted(r["id"] for r in stored["rules"]) == sorted([rule["id"], added["id"]])
    assert all(len(r["fingerprint"]) == 64 for r in stored["rules"])


def test_a_deny_needs_no_rules_match(pending):
    loaded = _loaded(pending)
    _rule(pending["id"])
    assert script_decisions.decide(pending["id"], pending["user"], "a" * 64, False, loaded["rules_hash"])[1] == "denied"


def test_only_an_approved_unchanged_rule_gets_the_items(pending):
    approved = _rule(pending["id"])
    script_decisions.decide(pending["id"], pending["user"], "a" * 64, True, _loaded(pending)["rules_hash"])
    _emit(code="first")
    _sweep()
    assert pending["calls"] == [Call(approved["id"], False)]

    later = _rule(pending["id"], event_type="two")  # added after the approval
    _emit(event_type="qa.two", code="second")
    _sweep()
    assert pending["calls"][-1] == Call(later["id"], True)

    db = get_db()
    db.execute("UPDATE event_rules SET \"match\"=? WHERE id=?",
               ('[{"field":"code","op":"eq","value":"third"}]', approved["id"]))
    db.commit()
    db.close()
    _emit(code="third")
    _sweep()
    assert pending["calls"][-1] == Call(approved["id"], True)  # changed since the approval


def test_turning_a_rule_off_and_on_keeps_it_approved(pending):
    approved = _rule(pending["id"])
    script_decisions.decide(pending["id"], pending["user"], "a" * 64, True, _loaded(pending)["rules_hash"])
    db = get_db()
    db.execute("UPDATE event_rules SET enabled=0 WHERE id=?", (approved["id"],))
    db.execute("UPDATE event_rules SET enabled=1 WHERE id=?", (approved["id"],))
    db.commit()
    db.close()
    _emit()
    _sweep()
    assert pending["calls"] == [Call(approved["id"], False)]


def test_a_withheld_run_that_fails_says_why_in_its_rule_run(pending):
    # As a missing GitHub login does: the note explains a failed run, and is noise on one that worked.
    _rule(pending["id"])
    script_decisions.decide(pending["id"], pending["user"], "a" * 64, True, _loaded(pending)["rules_hash"])
    later = _rule(pending["id"], event_type="two")
    pending["exits"].append(1)
    _emit(event_type="qa.two")
    _sweep()
    [(outcome, reason)] = _outcomes(later["id"])
    assert outcome == "failed" and ITEMS_WITHHELD in reason


def test_a_withheld_run_that_fails_keeps_the_end_of_a_long_error(pending):
    # The note follows the error in the rule run's reason and both share its limit: the error's
    # tail is short enough that the note never pushes out the script's own last line.
    _rule(pending["id"])
    script_decisions.decide(pending["id"], pending["user"], "a" * 64, True, _loaded(pending)["rules_hash"])
    later = _rule(pending["id"], event_type="two")
    pending["exits"].append(1)
    pending["stderr"].append(b"x" * 2000 + b"\nlast line of the script")
    _emit(event_type="qa.two")
    _sweep()
    [(outcome, reason)] = _outcomes(later["id"])
    assert outcome == "failed"
    assert reason.endswith(f"last line of the script; {ITEMS_WITHHELD}")


def test_rule_names_read_as_their_source_declares_them():
    from events.connectors import get_manifest, readable
    assert readable("github", "pr.opened", ["repo", "sha"]) == {
        "source_label": "GitHub", "event_label": "a pull request is opened", "field_labels": {"repo": "the repository"},
        "field_phrases": {}, "value_labels": {}}
    assert readable("microsoft", "email.received", ["from_domain"]) == {
        "source_label": "Outlook", "event_label": "an email arrives", "field_labels": {"from_domain": "the sender’s domain"},
        "field_phrases": {}, "value_labels": {}}
    # A true/false fact carries its phrase for each value; a list of labels reads as any one of them.
    assert readable("github", "issue.labeled", ["draft", "labels"]) == {
        "source_label": "GitHub", "event_label": "an issue gets a label",
        "field_labels": {"draft": "draft", "labels": "any of its labels"},
        "field_phrases": {"draft": ["it’s a draft", "it isn’t a draft"]}, "value_labels": {}}
    # A source CORSIA doesn't declare shows its own names: the drawer falls back to them.
    assert readable("qa", "route", ["code"], {"code": ["x"]}) == {
        "source_label": None, "event_label": None, "field_labels": {}, "field_phrases": {}, "value_labels": {}}
    # Every built-in source names itself and each of its events.
    for name in ("document", "github", "gmail", "library", "mailhost", "measurement", "microsoft", "plan", "worker"):
        manifest = get_manifest(name)
        assert manifest.label and set(manifest.event_labels) == set(manifest.event_types), name


def test_a_tested_value_its_source_names_reads_in_words():
    import sqlite3

    from events.connectors import readable
    # GitHub's role codes read as words; a code GitHub doesn't define stays as sent.
    expected_roles = {
        "OWNER": "the owner", "MEMBER": "a member of the organization that owns it",
        "COLLABORATOR": "an invited collaborator", "CONTRIBUTOR": "a past contributor",
        "FIRST_TIME_CONTRIBUTOR": "a first-time contributor", "FIRST_TIMER": "someone new to GitHub",
        "MANNEQUIN": "a placeholder for an unclaimed account", "NONE": "none",
    }
    roles = readable("github", "issue_comment.created", ["author_association"],
                     {"author_association": [*expected_roles, "SOMETHING_NEW"]})
    assert roles["value_labels"] == {"author_association": expected_roles}
    # A report's scope names the workspace, a project or an agent by name, read from the database.
    db = sqlite3.connect(":memory:")
    db.executescript("CREATE TABLE threads (id TEXT, title TEXT); CREATE TABLE projects (id TEXT, name TEXT);"
                     "INSERT INTO threads VALUES ('t1', 'Forecast questions');"
                     "INSERT INTO projects VALUES ('p1', 'Weather');")
    scope = readable("measurement", "measurement.movement_digest", ["scope"],
                     {"scope": ["workspace", "p1", "agent:t1", "agent:gone", "p-gone"]}, db)
    assert scope["field_labels"] == {"scope": "the scope it measures"}
    assert scope["value_labels"] == {"scope": {
        "workspace": "the workspace", "p1": "the project “Weather”", "agent:t1": "the agent “Forecast questions”"}}
    # With no database only the workspace has a name.
    assert readable("measurement", "measurement.movement_digest", ["scope"], {"scope": ["workspace", "p1"]})[
        "value_labels"] == {"scope": {"workspace": "the workspace"}}
