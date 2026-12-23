"""Schema v112 adds image-region anchors to document comments (DCOL-FR13.3/13.4)."""

from __future__ import annotations

import sqlite3

import pytest

from infra.database_migrations import MIGRATIONS
from infra.migration_111_to_112_image_regions import REGION_COLUMNS, migrate_111_to_112
from infra.migration_133_to_134_doc_stranded_suggestions import migrate_133_to_134
from infra.migration_134_to_135_doc_decision_bulk import migrate_134_to_135
from infra.migration_149_to_150_doc_insert_after import migrate_149_to_150
from infra.migration_179_to_180_comment_replies_index import migrate_179_to_180
from infra.migration_181_to_182_comment_tagged_user import migrate_181_to_182
from infra.migration_183_to_184_comment_acks import migrate_183_to_184
from infra.migration_206_to_207_suggestion_history import migrate_206_to_207
from infra.migration_207_to_208_comment_source_snapshots import migrate_207_to_208
from infra.schema import SCHEMA_SQL, SCHEMA_VERSION
from tests.v041_database import fresh_database, upgraded_v041, v041_database

_V111_DOC_COMMENTS = """
    CREATE TABLE doc_comments (
        id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL, parent_id TEXT, author TEXT NOT NULL,
        author_kind TEXT NOT NULL DEFAULT 'user', author_thread_id TEXT, body TEXT NOT NULL,
        anchor_text TEXT, from_off INTEGER, to_off INTEGER, anchor_prefix TEXT, anchor_suffix TEXT,
        review INTEGER NOT NULL DEFAULT 0, resolved INTEGER NOT NULL DEFAULT 0, acked INTEGER NOT NULL DEFAULT 0,
        replacement TEXT, decision TEXT, decided_by TEXT, decided_by_thread_id TEXT, decided_at TEXT,
        decision_event_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )
"""
_TOKEN_PLAN = "https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"


def _columns(db: sqlite3.Connection) -> list[str]:
    return [row[1] for row in db.execute("PRAGMA table_info(doc_comments)")]


def test_registered_as_the_current_step():
    assert SCHEMA_VERSION == 230
    assert MIGRATIONS[111] is migrate_111_to_112


def test_an_upgraded_text_comment_has_no_region():
    db = upgraded_v041()
    row = db.execute(
        "SELECT body, region_number, region_x, image_rev, image_src FROM doc_comments WHERE id='comment-1'"
    ).fetchone()
    assert tuple(row) == ("Why here?", None, None, None, None)


@pytest.mark.parametrize("build", [fresh_database, upgraded_v041])
def test_one_number_per_image_is_enforced(build):
    db = build()
    db.execute("PRAGMA foreign_keys=OFF")
    insert = (
        "INSERT INTO doc_comments (id,artifact_id,author,body,created_at,updated_at,region_number,image_src) "
        "VALUES (?,?,?,?,?,?,?,?)"
    )
    db.execute(insert, ("c1", "a1", "you", "b", "t", "t", 1, None))
    db.execute(insert, ("c2", "a1", "you", "b", "t", "t", 1, "shots/one.png"))
    db.execute(insert, ("c3", "a2", "you", "b", "t", "t", 1, None))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(insert, ("c4", "a1", "you", "b", "t", "t", 1, None))


def test_fresh_schema_matches_a_migrated_one():
    fresh, migrated = fresh_database(), upgraded_v041()
    assert _columns(fresh) == _columns(migrated)
    index = "idx_doc_comments_region_number"
    assert fresh.execute("SELECT 1 FROM sqlite_master WHERE name=?", (index,)).fetchone()
    assert migrated.execute("SELECT 1 FROM sqlite_master WHERE name=?", (index,)).fetchone()


def test_a_database_without_doc_comments_passes():
    db = sqlite3.connect(":memory:")
    migrate_111_to_112(db)
    assert db.execute("SELECT 1 FROM sqlite_master WHERE name='doc_comments'").fetchone() is None


def test_an_upgrade_keeps_an_endpoints_agent_use_terms(isolated_db):
    import json

    from infra.database import get_db
    from infra.database_migrations import migrate_to_current
    from llm.endpoint_policy import endpoint_agent_use

    old = v041_database()
    for sid, terms in (("restricted", {"agent_use_restriction": "interactive_only"}), ("ordinary", {})):
        old.execute(
            "INSERT INTO network_servers (id,provider,kind,instance_id,instance_name,port,status,last_seen_at,created_at,updated_at,metadata_json) "
            "VALUES (?,'external','external',?,'Example',443,'online','t','t','t',?)",
            (sid, sid, json.dumps({"base_url": "https://api.example.com/v1", **terms})),
        )
    old.commit()
    migrate_to_current(old, SCHEMA_VERSION)

    # The reader opens the install's own database, so hand it the upgraded rows.
    db = get_db()
    rows = old.execute("SELECT * FROM network_servers").fetchall()
    names = ",".join(rows[0].keys())
    db.executemany(f"INSERT INTO network_servers ({names}) VALUES ({','.join('?' * len(rows[0]))})", map(tuple, rows))
    db.commit()
    assert endpoint_agent_use("external@restricted/glm-5.3") == "interactive_only"
    assert endpoint_agent_use("external@ordinary/glm-5.3") == "allowed"
