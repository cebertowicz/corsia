"""Rules disconnected before #3125 was fixed: at startup their writer is told once, with what to do.

Real rules, schedules and inputs; nothing runs the scripts."""
from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

import pytest
from loguru import logger

from automation import disconnected_rule_notice as notice
from automation import script_schedules
from infra.database import get_db
from infra.send_types import SendRejected
from infra.thread_recovery import recover_threads
from infra.time import utc_now_iso
from tests.event_routing_helpers import mk_thread
from tests.test_event_rules_run_script import (  # noqa: F401 - shared fixtures
    _START,
    OTHER,
    OWNER,
    _rule,
    _tool,
    world,
)


def _run(sql: str, *args) -> None:
    db = get_db()
    try:
        db.execute(sql, args)
        db.commit()
    finally:
        db.close()


def _register(world, name: str, day: int) -> str:
    """Register the file ``name`` on ``day``, as its owner does again after it changed."""
    path = world["tmp"] / name
    path.write_text(f"# {name} {day}\n")
    db = get_db()
    try:
        return script_schedules.create_script(
            OWNER, "project-a", script_path=path, script_sha256=script_schedules.file_sha256(path),
            cadence_seconds=None, series=[], timeout_seconds=30,
            now=(_START + timedelta(days=day)).isoformat(), db=db,
        ).id
    finally:
        db.close()


def _cancel(script_id: str) -> None:
    _run("UPDATE automation_schedules SET state='cancelled' WHERE id=?", script_id)


def _left_behind(world, name: str = "watch.sh", event_type: str = "route") -> tuple[dict, str, str]:
    """What following the old message left: a rule on a cancelled registration, and the new one."""
    old = _register(world, name, 0)
    rule = _rule(old, event_type=event_type)
    _cancel(old)
    return rule, old, _register(world, name, 1)


def _told(thread: str = OWNER) -> list[dict]:
    db = get_db()
    try:
        rows = db.execute("SELECT content FROM messages WHERE thread_id=? AND content LIKE ?",
                          (thread, f"[EVENT: {notice.EVENT}]%")).fetchall()
    finally:
        db.close()
    return [json.loads(row["content"][row["content"].index("{"):]) for row in rows]


def test_the_writer_is_told_once_with_every_rule_and_its_new_id(world):
    first, old_first, new_first = _left_behind(world)
    second, old_second, new_second = _left_behind(world, "other.sh", "two")

    assert notice.tell_owners_of_disconnected_rules() == 1
    [told] = _told()
    assert {rule["rule_id"]: (rule["event"], rule["old_script_id"], rule["new_script_id"])
            for rule in told["rules"]} == {
        first["id"]: ("qa.route", old_first, new_first),
        second["id"]: ("qa.two", old_second, new_second),
    }

    assert notice.tell_owners_of_disconnected_rules() == 0
    assert len(_told()) == 1


def test_the_same_start_delivers_it(world):
    """The pass runs before any loop, so it only queues; boot recovery then starts the writer's Turn."""
    _left_behind(world)
    notice.tell_owners_of_disconnected_rules()
    recovered = recover_threads(
        boot_epoch="this-boot", recovered_at=utc_now_iso(), successor_id=lambda thread_id: f"next-{thread_id}")
    assert [batch.thread_id for batch in recovered.batches] == [OWNER]


def test_the_newest_registration_is_the_one_named(world):
    _, _, middle = _left_behind(world)
    _cancel(middle)
    newest = _register(world, "watch.sh", 2)
    notice.tell_owners_of_disconnected_rules()
    assert [rule["new_script_id"] for rule in _told()[0]["rules"]] == [newest]


def test_following_the_message_leaves_nothing_to_tell(world):
    rule, _, new = _left_behind(world)
    _rule(new)
    assert notice.tell_owners_of_disconnected_rules() == 0, "made again, though the old one is still on"
    _tool(OWNER, operation="disable", rule_id=rule["id"])
    assert notice.tell_owners_of_disconnected_rules() == 0


def test_a_new_registration_waiting_for_approval_counts(world):
    """A rule may already name it, so its owner can make the rule again now."""
    _, _, new = _left_behind(world)
    _run("UPDATE automation_schedules SET state='paused', "
         "payload_json=json_set(payload_json, '$.authentication', json('{\"state\": \"pending\"}')) WHERE id=?", new)
    assert notice.tell_owners_of_disconnected_rules() == 1


@pytest.mark.parametrize("change", [
    "UPDATE event_rules SET enabled=0 WHERE id=:rule",
    "UPDATE event_rules SET origin='rule_set:github@1.0.0' WHERE id=:rule",
    "UPDATE automation_schedules SET state='active' WHERE id=:old",
    "UPDATE automation_schedules SET state='cancelled' WHERE id=:new",
    "UPDATE automation_schedules SET script_path='/elsewhere.sh' WHERE id=:new",
    "UPDATE threads SET project_id='project-b' WHERE id=:owner",
    "UPDATE threads SET lifecycle_state='purged' WHERE id=:owner",
], ids=["rule off", "kept by CORSIA's installer", "old one still runs", "new one cancelled",
        "another script", "writer left the project", "writer gone"])
def test_nobody_is_told_when_there_is_nothing_to_make_again(world, change):
    rule, old, new = _left_behind(world)
    values = {"rule": rule["id"], "old": old, "new": new, "owner": OWNER}
    db = get_db()
    try:
        db.execute(change, values)
        db.commit()
    finally:
        db.close()
    assert notice.tell_owners_of_disconnected_rules() == 0
    assert _told() == []


def test_another_agents_registration_of_the_same_file_is_not_the_new_one(world):
    _, _, new = _left_behind(world)
    mk_thread("run-third", project_id="project-a")
    _run("UPDATE automation_schedules SET thread_id='run-third' WHERE id=?", new)
    assert notice.tell_owners_of_disconnected_rules() == 0


def test_one_agent_whose_message_is_refused_does_not_keep_the_next_from_being_told(world, monkeypatch):
    refused, old, new = _left_behind(world, "other.sh")
    _run('UPDATE event_rules SET created_by=?, "to"=? WHERE id=?', OTHER, f"thread:{OTHER}", refused["id"])
    _run("UPDATE automation_schedules SET thread_id=? WHERE id IN (?,?)", OTHER, old, new)
    _left_behind(world)
    assert OTHER < OWNER, "agents are told in this order, so the refused one comes first"
    send = notice.enqueue_event_wake

    def refuse_other(thread_id, *args, **kwargs):
        if thread_id == OTHER:
            raise SendRejected(409, "the model's context cap is too small for a checkpoint")
        return send(thread_id, *args, **kwargs)

    logged: list[str] = []
    sink = logger.add(logged.append, level="ERROR")
    monkeypatch.setattr(notice, "enqueue_event_wake", refuse_other)
    try:
        assert notice.tell_owners_of_disconnected_rules() == 1
    finally:
        logger.remove(sink)
    assert (len(_told(OTHER)), len(_told())) == (0, 1)
    assert len(logged) == 1 and OTHER in logged[0], "the log names the agent that was not told"

    monkeypatch.setattr(notice, "enqueue_event_wake", send)
    assert notice.tell_owners_of_disconnected_rules() == 1, "the next start tries it again"
    assert (len(_told(OTHER)), len(_told())) == (1, 1)


def _clone(db: sqlite3.Connection, table: str, row: sqlite3.Row, **changes) -> None:
    values = {**dict(row), **changes}
    db.execute(f"INSERT INTO {table} ({','.join(json.dumps(name) for name in values)}) "
               f"VALUES ({','.join('?' * len(values))})", tuple(values.values()))


def test_twice_the_disconnected_rules_take_about_twice_the_work(world):
    """Comparing every pair of rules takes four times the work, and half a minute at 10,000 rules."""
    rule, old, new = _left_behind(world)
    db = get_db()
    [rule_row] = db.execute("SELECT * FROM event_rules WHERE id=?", (rule["id"],))
    [old_row] = db.execute("SELECT * FROM automation_schedules WHERE id=?", (old,))
    [new_row] = db.execute("SELECT * FROM automation_schedules WHERE id=?", (new,))
    work: list[int] = []

    def count() -> int:
        work[-1] += 1
        return 0

    try:
        for start, end in ((1, 300), (300, 600)):
            for n in range(start, end):
                _clone(db, "automation_schedules", old_row, id=f"old{n}", script_path=f"/{n}.sh")
                _clone(db, "automation_schedules", new_row, id=f"new{n}", script_path=f"/{n}.sh")
                _clone(db, "event_rules", rule_row, id=f"rule{n}", script_id=f"old{n}")
            work.append(0)
            db.set_progress_handler(count, 100)
            assert len(db.execute(notice._DISCONNECTED).fetchall()) == end
            db.set_progress_handler(None, 0)
    finally:
        db.close()
    assert work[1] < 3 * work[0], work


def test_a_failed_pass_is_logged_and_does_not_stop_the_start(monkeypatch):
    import app_startup_init

    class Logger:
        logged: list[str] = []

        def exception(self, message, *_args):
            self.logged.append(message)

    def boom():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(notice, "tell_owners_of_disconnected_rules", boom)
    app_startup_init._tell_owners_of_disconnected_rules(Logger())
    assert len(Logger.logged) == 1
