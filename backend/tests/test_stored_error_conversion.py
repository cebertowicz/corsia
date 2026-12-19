# Script errors stored before #4212 was fixed (the conversion is removed under #4247): that
# code cut a failed run's stderr before sanitizing it, so a row written then can hold the
# rest of a credential the cut split. A startup pass redacts the one shape that can be
# recognized, a key's body with its END line and no BEGIN line, and clears the stored error
# of cancelled schedules, which nothing else would ever replace.

from __future__ import annotations

import sqlite3

import pytest

from automation import script_readings
from automation import script_schedules as store
from automation.script_sandbox import ScriptRun
from automation import schedules
from automation import stored_error_conversion as conversion
from automation.stored_error_conversion import (
    clear_cancelled_errors,
    convert_stored_errors,
    redact_headless_key,
    redact_stored_key_errors,
)
from host_access.credential_sanitizer import sanitize_credential_text
from infra.schema import SCHEMA_SQL

NOW = "2026-01-01T12:00:00+00:00"
# A made-up credential-shaped value, so the test can see the sanitizer took it out.
FAKE_VALUE = "abcdefghijklmnopqrstuvwxyz0123456789"


def stored_by_old_code(stderr, code=1):
    # What the code before the fix stored: the last 300 characters of stderr, sanitized.
    tail = sanitize_credential_text(stderr.strip()[-300:])
    return sanitize_credential_text(f"exited with code {code}: {tail}")[:500]


def key(label="PRIVATE KEY", body_lines=10):
    # The markers are built in two pieces, as the other script tests do.
    begin = "-----BEGIN " + label + "-----"
    end = "-----END " + label + "-----"
    body = "\n".join(FAKE_VALUE.upper() + str(i) * 30 for i in range(body_lines))
    return begin, end, body


def headless_stderr(label="PRIVATE KEY"):
    # The key starts before the last 300 characters, so the old cut falls inside its body.
    begin, end, body = key(label)
    return "starting\n" + begin + "\n" + body + "\n" + end + "\nboom: it failed"


def test_a_headless_key_body_is_converted():
    stored = stored_by_old_code(headless_stderr())
    # The fixture reproduces the defect: the old cut left the body in the stored error.
    assert FAKE_VALUE.upper()[:12] in stored
    assert key()[0] not in stored

    new = redact_headless_key(stored)

    assert new is not None
    assert FAKE_VALUE.upper()[:12] not in new
    assert new.startswith("exited with code 1: ")
    assert new.endswith("boom: it failed")
    assert "[REDACTED]" in new


@pytest.mark.parametrize("label", [
    "PRIVATE KEY", "RSA PRIVATE KEY", "EC PRIVATE KEY", "OPENSSH PRIVATE KEY",
])
def test_every_key_label_is_converted(label):
    new = redact_headless_key(stored_by_old_code(headless_stderr(label)))

    assert new is not None
    assert FAKE_VALUE.upper()[:12] not in new
    assert new.startswith("exited with code 1: ")


def test_a_killed_run_converts_too():
    new = redact_headless_key(stored_by_old_code(headless_stderr(), code=-9))

    assert new is not None
    assert FAKE_VALUE.upper()[:12] not in new
    assert new.startswith("exited with code -9: ")


def whole_key_stderr():
    # A key short enough to sit inside the last 300 characters: the old code redacted it.
    begin, end, body = key(body_lines=2)
    return "starting\n" + begin + "\n" + body + "\n" + end + "\nboom: it failed"


def test_a_key_the_old_code_already_redacted_is_left_alone():
    assert redact_headless_key(stored_by_old_code(whole_key_stderr())) is None


def test_an_ordinary_error_is_left_alone():
    assert redact_headless_key("exited with code 1: boom: no such file") is None


def test_a_body_with_no_end_line_is_left_alone():
    # Unrecognized: nothing marks the body's end, so nothing says where the key stopped.
    begin, _end, body = key()
    stored = stored_by_old_code("starting\n" + begin + "\n" + body)
    assert redact_headless_key(stored) is None


def test_text_with_no_run_prefix_is_left_alone():
    begin, end, body = key()
    assert redact_headless_key("the script printed " + body + "\n" + end) is None


def test_a_converted_row_no_longer_matches():
    new = redact_headless_key(stored_by_old_code(headless_stderr()))
    assert new is not None
    assert redact_headless_key(new) is None


def test_a_second_key_in_the_same_error_is_converted_too():
    begin, end, body = key()
    second_begin, second_end, second_body = key(body_lines=2)
    stderr = (
        "starting\n" + begin + "\n" + body + "\n" + end + "\n"
        + second_begin + "\n" + second_body + "\n" + second_end + "\nboom: it failed"
    )
    stored = stored_by_old_code(stderr)
    # The cut left the first key's later body lines and the whole second key.
    left = [line for line in body.split("\n") if line in stored]
    assert left

    new = redact_headless_key(stored)

    assert new is not None
    assert new.endswith("boom: it failed")
    for line in left:
        assert line not in new
    assert FAKE_VALUE.upper()[:12] not in new


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("body_lines", [3, 10])
def test_every_old_cut_through_a_key_converts_to_the_whole_redacted_form(body_lines, newline):
    # The old cut sweeps across the key: through its body, and for the short key through its
    # BEGIN line and the text before it. A row with body in front of its END line reads
    # afterwards exactly as a whole redacted key reads; a row with none is left alone.
    begin, end, body = key(body_lines=body_lines)
    prefix = "exited with code 1: "
    converted = 0
    for pad in range(400):
        stderr = "starting\n" + begin + "\n" + body + "\n" + end + "\n" + "z" * pad
        stored = stored_by_old_code(stderr.replace("\n", newline))
        before, found, after = stored.removeprefix(prefix).partition(end)
        new = redact_headless_key(stored)
        if not found or begin in before or not before.strip():
            assert new is None, pad
            continue
        assert new == prefix + sanitize_credential_text(begin + "\nx\n" + end) + after, pad
        converted += 1
    assert converted > 100


def stored_by_fixed_code(schedule, stderr):
    # What the fixed code stores: build_report's error, as record_run keeps it.
    run = ScriptRun(1, b"", stderr.encode(), False)
    error = script_readings.build_report(schedule, run, run_id="run").error
    return sanitize_credential_text(error)[:store.MAX_ERROR_CHARS]


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_no_row_the_fixed_code_writes_is_converted(setup_db, newline):
    # The fixed code cuts after sanitizing, so its tail can start anywhere inside a block the
    # sanitizer redacted: in the BEGIN line, in the marker, at the END line. Such a row has an
    # END line with no BEGIN line before it, and holds no body.
    _connection, schedule = setup_db
    begin, end, body = key()
    starts_inside_a_block = 0
    for pad in range(400):
        stderr = "starting\n" + begin + "\n" + body + "\n" + end + "\n" + "z" * pad
        stored = stored_by_fixed_code(schedule, stderr.replace("\n", newline))
        assert FAKE_VALUE.upper()[:12] not in stored
        starts_inside_a_block += end in stored and begin not in stored
        assert redact_headless_key(stored) is None, pad
    # The sweep did cross the block, so the rows above include the ones in question.
    assert starts_inside_a_block > 20


def make_script(connection, tmp_path, name):
    path = tmp_path / name
    path.write_text("pass")
    return store.create_script(
        "owner", "__workspace__", script_path=path, script_sha256=store.file_sha256(path),
        cadence_seconds=None, series=[], timeout_seconds=5, now=NOW, db=connection,
        settle_name="review",
    )


@pytest.fixture
def setup_db(tmp_path, monkeypatch):
    # An in-memory database with one script schedule, as the runner's own tests build one.
    connection = sqlite3.connect(":memory:", isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA_SQL)
    connection.execute(
        "INSERT INTO threads (id,user_id,created_at,updated_at) VALUES ('owner','user','t','t')"
    )
    monkeypatch.setattr(
        "infra.conductor.get_scope_coordinator", lambda scope, db=None: "owner",
    )
    schedule = make_script(connection, tmp_path, "run.py")
    yield connection, schedule
    connection.close()


def set_error(connection, schedule_id, error):
    connection.execute(
        "UPDATE automation_schedules SET last_error=? WHERE id=?", (error, schedule_id),
    )


def read_error(connection, schedule_id):
    row = connection.execute(
        "SELECT last_error FROM automation_schedules WHERE id=?", (schedule_id,),
    ).fetchone()
    return None if row is None else row["last_error"]


def test_a_stored_headless_key_converts_once(setup_db):
    connection, schedule = setup_db
    set_error(connection, schedule.id, stored_by_old_code(headless_stderr()))

    assert redact_stored_key_errors(db=connection) == 1

    converted = read_error(connection, schedule.id)
    assert FAKE_VALUE.upper()[:12] not in converted
    assert converted.endswith("boom: it failed")
    assert redact_stored_key_errors(db=connection) == 0
    assert read_error(connection, schedule.id) == converted


def test_rows_with_nothing_to_convert_stay(setup_db, tmp_path):
    connection, schedule = setup_db
    ordinary = "exited with code 1: boom: no such file"
    whole = stored_by_old_code(whole_key_stderr())
    set_error(connection, schedule.id, ordinary)
    second = make_script(connection, tmp_path, "second.py")
    set_error(connection, second.id, whole)

    assert convert_stored_errors(db=connection) == (0, 0)
    assert read_error(connection, schedule.id) == ordinary
    assert read_error(connection, second.id) == whole


def test_a_row_that_no_longer_holds_the_stored_text_is_not_replaced(setup_db):
    connection, schedule = setup_db
    set_error(connection, schedule.id, "exited with code 1: boom: no such file")

    assert conversion._replace_error(schedule.id, "not what is stored", "x", db=connection) is False
    assert read_error(connection, schedule.id) == "exited with code 1: boom: no such file"


class InfoLines:
    def __init__(self):
        self.lines = []

    def info(self, message, *args):
        self.lines.append(message.format(*args))


def test_a_cancelled_schedule_loses_its_stored_error_and_no_other_does(setup_db, tmp_path, monkeypatch):
    # A cancelled schedule never runs again, so nothing would replace its stored error, and
    # automation_list hands it to the owning agent on every call. Each row gets its state
    # through the product's own path.
    connection, active = setup_db
    cancelled = make_script(connection, tmp_path, "cancelled.py")
    owner_gone = make_script(connection, tmp_path, "owner_gone.py")
    stopped = make_script(connection, tmp_path, "stopped.py")
    text = "exited with code 1: " + FAKE_VALUE + " then the rest of the error"
    for schedule in (active, cancelled, owner_gone, stopped):
        set_error(connection, schedule.id, text)
    assert schedules.cancel(cancelled.id, thread_id="owner", actor_id="owner", db=connection)
    store.cancel_for_missing_owner(owner_gone.id, now=NOW, db=connection)
    store.stop_runs(stopped.id, status="hash_mismatch", error="changed on disk", now=NOW, db=connection)
    listed = {row.id: row for row in schedules.list_for_actor(thread_id="owner", actor_id="owner", db=connection)}
    assert [listed[s.id].state for s in (cancelled, owner_gone, stopped)] == ["cancelled", "cancelled", "paused"]
    # The reader in question: a cancelled row's text does come back before the pass.
    assert listed[cancelled.id].last_error == text
    log = InfoLines()
    monkeypatch.setattr(conversion, "logger", log)

    assert convert_stored_errors(db=connection) == (2, 0)

    assert read_error(connection, cancelled.id) is None
    assert read_error(connection, owner_gone.id) is None
    assert read_error(connection, active.id) == text
    assert read_error(connection, stopped.id) == "changed on disk"
    # The log line carries the count and never the text.
    assert log.lines == ["stored error conversion: cleared 2 cancelled script schedules"]
    # A second start changes nothing and opens no write.
    assert convert_stored_errors(db=connection) == (0, 0)
    assert clear_cancelled_errors(db=connection) == 0
    assert len(log.lines) == 1


def test_a_cancelled_schedule_of_another_kind_keeps_its_row(setup_db):
    connection, schedule = setup_db
    set_error(connection, schedule.id, "kept")
    connection.execute(
        "UPDATE automation_schedules SET kind='cadence', state='cancelled', next_run_at=? WHERE id=?",
        (NOW, schedule.id),
    )

    assert clear_cancelled_errors(db=connection) == 0
    assert read_error(connection, schedule.id) == "kept"


class FakeLogger:
    def __init__(self):
        self.exceptions = []

    def exception(self, message, *args):
        self.exceptions.append(message)


def test_a_failed_conversion_is_logged_and_does_not_stop_the_start(monkeypatch):
    import app_startup_init

    def boom(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(conversion, "convert_stored_errors", boom)
    fake = FakeLogger()

    app_startup_init._convert_stored_errors(fake)

    assert len(fake.exceptions) == 1
