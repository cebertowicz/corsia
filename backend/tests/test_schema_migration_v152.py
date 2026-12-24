"""The person-step migration preserves existing updates and schema objects."""


from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import v041_database


def test_an_upgrade_keeps_updates_their_trigger_and_every_kind():
    db = v041_database()
    db.execute("CREATE TABLE audit(value TEXT)")
    db.execute("CREATE TRIGGER updates_audit AFTER INSERT ON thread_updates BEGIN INSERT INTO audit VALUES (NEW.kind); END")
    kinds = ("done", "done_follow_up", "failed", "closed", "blocked")
    for i, kind in enumerate(kinds):
        db.execute(
            "INSERT INTO thread_updates(thread_id,kind,source_kind,source_id,node_id,title,after_seq,created_at) "
            "VALUES ('thread-1',?,'plan_event',?,?,?,?,'2026-01-01')",
            (kind, str(i), str(i), kind, i),
        )
    rows = "SELECT kind,source_kind,source_id,node_id,title,after_seq FROM thread_updates ORDER BY id"
    before = [tuple(row) for row in db.execute(rows)]
    assert [row[0] for row in before] == ["marked", *kinds]
    db.commit()

    assert migrate_to_current(db, SCHEMA_VERSION).migrated is True

    assert [tuple(row) for row in db.execute(rows)] == before
    indexes = {row[1] for row in db.execute("PRAGMA index_list(thread_updates)")}
    assert {"idx_thread_updates_thread_time", "idx_thread_updates_thread_seq", "idx_thread_updates_node"} <= indexes
    db.execute(
        "INSERT INTO thread_updates(thread_id,kind,source_kind,source_id,node_id,title,after_seq,created_at) "
        "VALUES ('thread-1','person_step','plan_event','new','node','A step',0,'2026-01-01')"
    )
    assert db.execute("SELECT value FROM audit ORDER BY rowid DESC LIMIT 1").fetchone()[0] == "person_step"
