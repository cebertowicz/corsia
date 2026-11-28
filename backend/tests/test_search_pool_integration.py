"""SearchHistory pool parity and its content-read security boundary."""
import json

import pytest

from infra import agent_pool, search_pool_route
from infra.database import get_db
from infra.db_fts import _init_comment_fts, _init_messages_fts
from infra.thread_confinement import Reader
from tools.query_helpers import (format_history_results, history_match_digest,
                                 hydrate_history_matches, search_messages_fts)
from tools.query_search import SearchHistoryTool


@pytest.fixture
def search_db(isolated_db):
    db = get_db()
    db.execute("INSERT INTO threads(id,user_id,title,created_at,updated_at) VALUES ('t','u',?,'t','t')", ("T" * (1024 * 1024 + 1),))
    _init_messages_fts(db)
    _init_comment_fts(db)
    metadata = json.dumps({"reply_context": {"comments": [{"cid": "c", "seq": 1, "quote": "é", "note": "日本語"}]}})
    db.execute("INSERT INTO messages(id,thread_id,role,content,metadata,created_at,seq) VALUES (?,?,?,?,?,?,1)",
               ("unusual-id-✨", "t", "user", "needle é日本語 " + "x" * 600, metadata, "unusual-date"))
    db.commit()
    return db


@pytest.mark.asyncio
@pytest.mark.parametrize("force_like", [False, True])
async def test_pool_matches_original_format(search_db, monkeypatch, force_like):
    if force_like:
        search_db.execute("DROP TABLE messages_fts")
        search_db.commit()
    monkeypatch.setattr(search_pool_route, "_use_pool", True)
    monkeypatch.setattr(agent_pool, "core_ceiling", lambda: 2)
    expected = format_history_results(search_messages_fts(search_db, "needle", reader=Reader.agent()), "needle", None)
    try:
        actual = await SearchHistoryTool().execute("needle")
        assert actual == expected
    finally:
        await agent_pool.shutdown()


def test_reused_rowid_does_not_return_new_message(search_db):
    original = search_db.execute("SELECT rowid,id,content,role FROM messages").fetchone()
    matches = [(original[0], history_match_digest(*original[1:]), None)]
    search_db.execute("DELETE FROM messages WHERE rowid=?", (original[0],))
    search_db.execute("INSERT INTO messages(id,thread_id,role,content,created_at,seq) VALUES ('new','t','user','secret','t',2)")
    assert search_db.execute("SELECT rowid FROM messages WHERE id='new'").fetchone()[0] == original[0]
    assert hydrate_history_matches(search_db, matches, Reader.agent()) == []


@pytest.mark.parametrize("column,value", [("content", "no longer matches"), ("role", "assistant")])
def test_changed_match_basis_is_not_returned(search_db, column, value):
    original = search_db.execute("SELECT rowid,id,content,role FROM messages").fetchone()
    matches = [(original[0], history_match_digest(*original[1:]), None)]
    search_db.execute(f"UPDATE messages SET {column}=? WHERE id=?", (value, original[1]))
    assert hydrate_history_matches(search_db, matches, Reader.agent()) == []


def test_match_digest_distinguishes_null_empty_and_field_boundaries():
    assert history_match_digest("id", None, "") != history_match_digest("id", "", None)
    assert history_match_digest("id", "ab", "c") != history_match_digest("id", "a", "bc")


def test_content_read_rechecks_confinement(search_db):
    original = search_db.execute("SELECT rowid,id,content,role FROM messages").fetchone()
    matches = [(original[0], history_match_digest(*original[1:]), None)]
    search_db.execute("UPDATE threads SET confinement='untrusted' WHERE id='t'")
    assert hydrate_history_matches(search_db, matches, Reader.agent("other")) == []
