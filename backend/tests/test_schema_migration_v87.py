"""Schema 87 moves document-level reply views onto each comment thread."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from doceditor.feedback_state import annotate_thread_attention, unread_item_ids
from infra.database_migrations import migrate_to_current
from infra.migration_86_to_87_doc_comment_thread_views import migrate_86_to_87
from infra.schema import SCHEMA_VERSION
from tests.v041_database import v041_database

_V86 = """
    CREATE TABLE doc_comments (
        id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL, parent_id TEXT,
        author_kind TEXT NOT NULL, resolved INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL, replacement TEXT, review INTEGER NOT NULL DEFAULT 0,
        -- Not v86-era: the one unread definition reads the person-tag mark, so this fixture needs
        -- that column to read unread here. The proof below is the v87 stamp carry, untouched.
        tagged_user_id TEXT,
        -- Not v86-era either: thread attention also reads the comments delivered to the person,
        -- so the fixture carries the columns and tables that read joins. They stay empty here.
        author_thread_id TEXT, decision TEXT
    );
    CREATE TABLE doc_comment_views (
        user_id TEXT NOT NULL, artifact_id TEXT NOT NULL,
        viewed_at TEXT NOT NULL, PRIMARY KEY (user_id, artifact_id)
    );
    CREATE TABLE threads (id TEXT PRIMARY KEY, user_id TEXT);
    CREATE TABLE doc_feedback_batches (id TEXT PRIMARY KEY, artifact_id TEXT, recipient_id TEXT);
    CREATE TABLE doc_feedback_batch_items (batch_id TEXT, comment_id TEXT);
"""
SEEN = '2026-10-02T00:00:00+00:00'


def _v86() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(_V86)
    db.executemany(
        "INSERT INTO doc_comments (id,artifact_id,parent_id,author_kind,resolved,created_at) VALUES (?,?,?,?,0,?)",
        [
            ('root-a', 'doc-1', None, 'user', '2026-10-01T00:00:00+00:00'),
            ('a-seen', 'doc-1', 'root-a', 'agent', SEEN),
            ('root-b', 'doc-1', None, 'user', '2026-10-01T00:00:00+00:00'),
            ('b-new', 'doc-1', 'root-b', 'agent', '2026-10-02T01:00:00+00:00'),
            ('root-c', 'doc-2', None, 'user', '2026-10-01T00:00:00+00:00'),
            ('c-new', 'doc-2', 'root-c', 'agent', '2026-10-02T01:00:00+00:00'),
        ],
    )
    db.execute("INSERT INTO doc_comment_views VALUES ('ui', 'doc-1', ?)", (SEEN,))
    return db


def test_an_upgrade_keeps_what_each_comment_thread_has_seen():
    later = '2026-10-02T01:00:00+00:00'
    with closing(v041_database()) as db:
        db.execute("DELETE FROM doc_comments")
        db.execute("DELETE FROM doc_comment_thread_views")
        db.executemany(
            "INSERT INTO doc_comments (id,artifact_id,parent_id,author,author_kind,body,created_at,updated_at) "
            "VALUES (?,?,?,'a',?,'b',?,?)",
            [
                (cid, doc, parent, kind, at, at) for cid, doc, parent, kind, at in (
                    ('root-a', 'doc-1', None, 'user', '2026-10-01T00:00:00+00:00'),
                    ('a-seen', 'doc-1', 'root-a', 'agent', SEEN),
                    ('root-b', 'doc-1', None, 'user', '2026-10-01T00:00:00+00:00'),
                    ('b-new', 'doc-1', 'root-b', 'agent', later),
                    ('root-c', 'doc-2', None, 'user', '2026-10-01T00:00:00+00:00'),
                    ('c-new', 'doc-2', 'root-c', 'agent', later),
                )
            ],
        )
        stamps = [('ui', 'root-a', SEEN, 'a-seen'), ('ui', 'root-b', SEEN, '')]
        db.executemany(
            "INSERT INTO doc_comment_thread_views (user_id,root_id,seen_at,seen_reply_id) VALUES (?,?,?,?)", stamps,
        )
        db.commit()
        migrate_to_current(db, SCHEMA_VERSION)

        kept = db.execute("SELECT user_id,root_id,seen_at,seen_reply_id FROM doc_comment_thread_views ORDER BY root_id")
        assert [tuple(row) for row in kept] == stamps
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='doc_comment_views'").fetchone() is None
        assert unread_item_ids(db, 'ui') == {'doc-1', 'doc-2'}
        threads = [{'id': 'root-a'}, {'id': 'root-b'}]
        annotate_thread_attention(db, 'ui', 'doc-1', threads)
        assert [t['new_reply_ids'] for t in threads] == [[], ['b-new']]


def test_v87_is_idempotent_without_the_old_table():
    with closing(_v86()) as db:
        migrate_86_to_87(db)
        migrate_86_to_87(db)
        assert db.execute("SELECT COUNT(*) FROM doc_comment_thread_views").fetchone()[0] == 2


def unread_item_ids_before_thread_views(db) -> set[str]:
    """The prior rule: a non-user reply after the document stamp is waiting."""
    rows = db.execute(
        """SELECT DISTINCT root.artifact_id FROM doc_comments reply
           JOIN doc_comments root ON root.id=reply.parent_id
           LEFT JOIN doc_comment_views view
             ON view.user_id='ui' AND view.artifact_id=root.artifact_id
           WHERE reply.author_kind<>'user' AND root.resolved=0
             AND reply.created_at>COALESCE(view.viewed_at, '')""",
    ).fetchall()
    return {row[0] for row in rows}
