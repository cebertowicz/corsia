"""Schema 87 moves document-level reply views onto each comment thread."""

from __future__ import annotations

from contextlib import closing

from doceditor.feedback_state import annotate_thread_attention, unread_item_ids
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import v041_database

SEEN = '2026-10-02T00:00:00+00:00'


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


