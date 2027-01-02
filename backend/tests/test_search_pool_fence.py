"""The second search read must retain the current project fence."""
import pytest

from infra.database import get_db
from infra.thread_confinement import Reader
from tools.query_helpers import history_match_digest, hydrate_history_matches


@pytest.fixture
def fence_world(isolated_db):
    db = get_db()
    for project in ("a", "b"):
        db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES (?,?,'t','t')", (project, project))
    for thread, project in (("caller", "a"), ("searched", "a"), ("secret", "b")):
        db.execute("INSERT INTO threads(id,user_id,title,project_id,created_at,updated_at) VALUES (?,'u',?,?,'t','t')", (thread, thread, project))
    db.execute("INSERT INTO messages(id,thread_id,role,content,created_at,seq) VALUES ('old','searched','user','visible','t',1)")
    db.commit()
    return db


def test_project_move_excludes_original_row(fence_world):
    db = fence_world
    rowid, message_id, content, role = db.execute("SELECT rowid,id,content,role FROM messages WHERE id='old'").fetchone()
    matches = [(rowid, history_match_digest(message_id, content, role), None)]
    assert len(hydrate_history_matches(db, matches, Reader.agent('caller'))) == 1
    db.execute("UPDATE threads SET project_id='b' WHERE id='searched'")
    assert hydrate_history_matches(db, matches, Reader.agent('caller')) == []


def test_reused_rowid_cannot_expose_fenced_message(fence_world):
    db = fence_world
    rowid, message_id, content, role = db.execute("SELECT rowid,id,content,role FROM messages WHERE id='old'").fetchone()
    matches = [(rowid, history_match_digest(message_id, content, role), None)]
    db.execute("DELETE FROM messages WHERE id='old'")
    db.execute("INSERT INTO messages(id,thread_id,role,content,created_at,seq) VALUES ('new','secret','user','private canary','t',1)")
    assert db.execute("SELECT rowid FROM messages WHERE id='new'").fetchone()[0] == rowid
    assert hydrate_history_matches(db, matches, Reader.agent('caller')) == []
