"""The user-message index: the correction reads answer from it on a fresh and an upgraded install."""

import json
import sqlite3
from contextlib import closing

import pytest

import infra.database_migrations as migrations
from core import correction_attribution as attribution
from core import correction_learning, correction_notes
from core.corrections_recording import (
    ACTIVE_VERSION_SETTING, SOURCE_KIND_MESSAGE, ClassifierVersion, CorrectionCandidate, version_attributes, version_key,
)
from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION
from infra.settings import set_setting

INDEX = "idx_measurement_user_messages"
BY_THREAD = "idx_measurement_human_messages_time"
STEP = 238
VERSION = ClassifierVersion("asset", "c1", "head", 0.5, "policy")
WINDOW = {"start": "2026-10-01", "end": "2026-11-01"}
READS = {
    "attributed": (attribution._ATTRIBUTED_SQL, {}),
    "first arrival": (attribution.FIRST_ARRIVAL_SQL, {}),
    "coverage": (attribution._COVERAGE_SQL, WINDOW),
}


def _connect() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    return db


def _previous(db) -> None:
    initialize_schema(db)
    db.execute(f"DROP INDEX {INDEX}")
    db.execute(f"PRAGMA user_version={STEP}")
    db.commit()


def _fact(db, subject: str) -> None:
    db.execute(
        "INSERT INTO outcome_events (id,dedupe_key,event_name,source,provenance,ts,observed_ts,subject_key,attributes) "
        "VALUES (?,?,'measurement.correction','corsia','instrumented','2026-10-15','2026-10-15',?,?)",
        (subject, subject, subject, json.dumps({"label": "correction", **version_attributes(VERSION)})))


def _message(db, message_id: str, *, role: str = "user", turn: str | None = None) -> None:
    db.execute("INSERT INTO messages (id,thread_id,role,content,created_at,active_turn_id) VALUES (?,'t',?,?,?,?)",
               (message_id, role, "x" * 9000, f"2026-10-{len(message_id) + 10} 10:00:00", turn))


def _seed(db) -> None:
    """Classified messages and chat comments, one of each whose message is gone, among other messages."""
    db.execute("PRAGMA foreign_keys=OFF")
    db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES ('t','u','x','t','t')")
    set_setting(ACTIVE_VERSION_SETTING, {"key": version_key(VERSION)}, db=db)
    for length in range(1, 7):
        _message(db, "m" * length, turn=f"turn-{length}" if length % 2 else None)
        _message(db, "a" * length, role="assistant")
        _message(db, "c" * length)
        _fact(db, f"message:{'m' * length}")
    for sender in ("c", "ccc", "gone"):
        db.execute("INSERT INTO chat_comments (thread_id,target_message_id,user_message_id,cid,created_at) "
                   "VALUES ('t','a',?,'c1','2026-10-20 10:00:00')", (sender,))
        _fact(db, f"chat-comment:c1:{sender}")
    _fact(db, "message:gone")
    db.commit()


def _without_the_index(sql: str) -> str:
    """The same read finding each message by its primary key, whatever its role."""
    plain = sql.replace(f" INDEXED BY {INDEX}", "").replace("m.role='user' AND ", "")
    assert plain.count("LEFT JOIN messages m") == sql.count(INDEX) == 2
    return plain


def _rows(db, sql: str, params: dict) -> list[tuple]:
    return sorted((tuple(row) for row in db.execute(sql, params)), key=repr)


def _plan(db, sql: str, params: dict) -> list[str]:
    return [row["detail"] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}", params)]


@pytest.fixture(params=["fresh", "upgraded"])
def db(request):
    with closing(_connect()) as connection:
        if request.param == "upgraded":
            _previous(connection)
            _seed(connection)
            migrations.migrate_to_current(connection, SCHEMA_VERSION)
        else:
            initialize_schema(connection)
            _seed(connection)
        yield connection


@pytest.mark.parametrize("analyzed", [False, True])
@pytest.mark.parametrize("read", READS)
def test_correction_reads_never_open_a_message(db, read, analyzed):
    if analyzed:
        db.execute("ANALYZE")
    plan = _plan(db, *READS[read])
    lookups = [line for line in plan if line.split()[1] == "m"]
    assert len(lookups) == 2, plan
    assert all(line.startswith(f"SEARCH m USING COVERING INDEX {INDEX} (id=?") for line in lookups), plan


@pytest.mark.parametrize("read", READS)
def test_correction_reads_answer_the_same_as_by_primary_key(db, read):
    sql, params = READS[read]
    rows = _rows(db, sql, params)
    assert rows == _rows(db, _without_the_index(sql), params)
    # Six messages and three comments; a source whose message or comment is gone keeps its row here,
    # and has no arrival to fall in a window.
    assert len(rows) == {"attributed": 10, "first arrival": 1, "coverage": 9}[read]


def test_a_classified_message_that_is_not_a_user_message_reads_as_one_that_is_gone(db):
    """The classifier never records one; if a row's role were changed later, it keeps its place, unattributed."""
    _fact(db, "message:aaa")
    by_id = {row["source_id"]: tuple(row)[2:3] + tuple(row)[4:] for row in db.execute(attribution._ATTRIBUTED_SQL)}
    assert by_id["aaa"] == by_id["gone"] == (None, None, None, None)


def test_reads_of_what_the_person_wrote_in_a_thread_still_use_the_older_index(db):
    """Both bind the role, so only running them shows it; without that index they walk the whole thread."""
    class Planned:
        plans: list[str] = []

        def execute(self, sql, params):
            self.plans += _plan(db, sql, params)
            return db.execute(sql, params)

    correction = CorrectionCandidate(SOURCE_KIND_MESSAGE, "m", "t", None, "x", "2026-10-11 10:00:00")
    assert correction_notes._newer_owner_message(Planned(), correction) is True
    assert correction_learning._corrected_work_start(Planned(), "t", "2026-10-13") == "2026-10-12 10:00:00"
    assert len(Planned.plans) == 2
    assert all(line.startswith(f"SEARCH m USING INDEX {BY_THREAD} (thread_id=?") for line in Planned.plans), Planned.plans


def test_an_upgrade_adds_the_fresh_index_and_changes_no_row():
    def indexes(db):
        return {row["name"]: row["sql"] for row in db.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='index' AND tbl_name='messages'")}

    def rows(db):
        return [tuple(row) for row in db.execute("SELECT * FROM messages ORDER BY id")]

    with closing(_connect()) as fresh, closing(_connect()) as db:
        initialize_schema(fresh)
        _previous(db)
        _seed(db)
        before = rows(db)
        assert INDEX not in indexes(db)
        migrations.migrate_to_current(db, SCHEMA_VERSION)
        assert indexes(db) == indexes(fresh)
        assert {INDEX, BY_THREAD} <= indexes(db).keys()
        assert rows(db) == before
        db.commit()
        dump, changes = list(db.iterdump()), db.total_changes
        migrations.MIGRATIONS[STEP](db)
        assert (list(db.iterdump()), db.total_changes) == (dump, changes)


def test_a_failed_step_leaves_the_dump_and_version_unchanged(monkeypatch):
    with closing(_connect()) as db:
        _previous(db)
        before = list(db.iterdump())
        real = migrations.MIGRATIONS[STEP]

        def failing(conn):
            real(conn)
            raise sqlite3.OperationalError("injected failure after the step's writes")

        monkeypatch.setitem(migrations.MIGRATIONS, STEP, failing)
        with pytest.raises(migrations.MigrationError, match="rolled back"):
            migrations.migrate_to_current(db, SCHEMA_VERSION)
        assert list(db.iterdump()) == before
        assert db.execute("PRAGMA user_version").fetchone()[0] == STEP
