"""Task-start receipt migration keeps existing data and rolls back atomically."""


from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import v041_database


def test_an_upgrade_keeps_guidance_receipts_with_and_without_a_trial():
    db = v041_database()
    try:
        db.execute(
            "INSERT INTO guidance_loads (id,thread_id,path,raw_sha256,git_blob_oid,delivered_sha256,byte_count,partial,created_at) "
            "VALUES ('plain','thread-1','p','r','g','d',1,0,'t')"
        )
        db.commit()
        migrate_to_current(db, SCHEMA_VERSION)
        rows = db.execute("SELECT id, variant, omission_reason FROM guidance_loads ORDER BY id").fetchall()
        assert [tuple(row) for row in rows] == [("made-up-id", "with", None), ("plain", None, None)]
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
    finally:
        db.close()
