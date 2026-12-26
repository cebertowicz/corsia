"""A stopped script's wake names the event rules that start it (#3125): registering the script again gives it
a new id, and those rules keep starting the old one. Real rules, intake, runner and settlement; only the
sandboxed process is faked."""
from __future__ import annotations

import json

import pytest

from automation import schedules
from automation.script_readings import _WAKE_NEXT
from automation.script_rule_binding import rules_left_behind
from automation.script_sandbox import ScriptRun
from infra.database import get_db
from tests.test_event_rules_run_script import (  # noqa: F401 - shared fixtures
    OWNER,
    _emit,
    _outcomes,
    _rule,
    _script,
    _sweep,
    _tool,
    runs,
    world,
)


def _next(kind: str) -> str:
    """What the owner's one wake of this kind tells it to do."""
    db = get_db()
    try:
        [row] = db.execute("SELECT content FROM messages WHERE thread_id=? AND content LIKE ?",
                           (OWNER, f"[EVENT: script.{kind}]%")).fetchall()
    finally:
        db.close()
    return json.loads(row["content"][row["content"].index("{"):])["next"]


def _change(world, name: str) -> None:
    (world["tmp"] / name).write_text("# changed\n")


def test_a_changed_scripts_wake_names_each_rule_that_starts_it(runs):
    script_id = _script(runs, "watch.sh")
    first, second = _rule(script_id), _rule(script_id, event_type="two")
    other = _rule(_script(runs, "other.sh"), event_type="three")
    _change(runs, "watch.sh")
    _emit()
    _sweep()
    told = _next("hash_mismatch")
    assert told.startswith(_WAKE_NEXT)
    assert first["id"] in told and second["id"] in told
    assert other["id"] not in told


def test_following_the_wake_keeps_the_event_starting_the_script(runs):
    old_script = _script(runs, "watch.sh")
    old_rule = _rule(old_script)
    _change(runs, "watch.sh")
    _emit()
    _sweep()
    assert old_rule["id"] in _next("hash_mismatch")
    runs["calls"].clear()

    new_rule = _rule(_script(runs, "watch.sh"))
    _tool(OWNER, operation="disable", rule_id=old_rule["id"])
    event_id = _emit(code="after")
    _sweep()
    assert [stdin["id"] for _name, stdin in runs["calls"]] == [event_id]
    assert _outcomes(new_rule["id"]) == [("ran", None)]


def test_a_failed_runs_wake_names_them_too(runs):
    """Its fix changes the file, and a second wake the same day is only a note, with no next step."""
    script_id = _script(runs, "fails.sh")
    rule = _rule(script_id)
    runs["outputs"]["fails.sh"] = ScriptRun(3, b"", b"boom", False)
    _emit()
    _sweep()
    assert rule["id"] in _next("error")


@pytest.mark.parametrize(("kind", "printed"), [
    ("breach", b'{"series": "free", "value": 1}\n'),
    ("no_data", b'{"series": "other", "value": 9}\n'),
])
def test_a_wake_about_one_series_says_nothing_of_registering_again(runs, kind, printed):
    """The script ran and its rules still start it; a file changed after this sends a wake of its own."""
    script_id = _script(runs, "disk.sh", cadence=600)
    rule = _rule(script_id)
    db = get_db()
    try:
        series = [{"key": key, "min": 5, "max": None, "unit": None} for key in ("free", "other")]
        db.execute("UPDATE automation_schedules SET payload_json=json_set(payload_json, '$.series', json(?)) "
                   "WHERE id=?", (json.dumps(series), script_id))
        db.commit()
    finally:
        db.close()
    runs["outputs"]["disk.sh"] = ScriptRun(0, printed, b"", False)
    _sweep()
    assert _next(kind) == _WAKE_NEXT

    _change(runs, "disk.sh")
    _emit()
    _sweep()
    assert rule["id"] in _next("hash_mismatch")


def test_the_rules_are_read_by_scope_not_by_reading_every_rule(runs):
    """The read runs inside the settlement's write, so it must not grow with other projects' rules."""
    db = get_db()
    try:
        schedule = schedules.get(_script(runs, "watch.sh"), db=db)
        ran: list[str] = []
        db.set_trace_callback(ran.append)
        rules_left_behind(schedule, db)
        db.set_trace_callback(None)
        [read] = [sql for sql in ran if "FROM event_rules" in sql]
        plan = " ".join(row["detail"] for row in db.execute(f"EXPLAIN QUERY PLAN {read}"))
    finally:
        db.close()
    assert "SEARCH event_rules USING INDEX idx_event_rules_scope (scope=?)" in plan


@pytest.mark.parametrize("change", [
    "UPDATE event_rules SET enabled=0 WHERE id=?",
    "UPDATE event_rules SET origin='rule_set:github@1.0.0' WHERE id=?",
], ids=["turned off", "kept by CORSIA's installer"])
def test_a_rule_the_owner_should_not_make_again_is_not_named(runs, change):
    script_id = _script(runs, "both.sh", cadence=600)
    rule = _rule(script_id)
    db = get_db()
    try:
        db.execute(change, (rule["id"],))
        db.commit()
    finally:
        db.close()
    _change(runs, "both.sh")
    _sweep()
    assert _next("hash_mismatch") == _WAKE_NEXT


def test_a_script_no_rule_starts_gets_the_same_next_step_as_before(runs):
    _script(runs, "alone.sh", cadence=600)
    _change(runs, "alone.sh")
    _sweep()
    assert _next("hash_mismatch") == _WAKE_NEXT
