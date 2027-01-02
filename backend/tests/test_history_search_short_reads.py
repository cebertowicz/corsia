"""A history search ranks from the text index, then reads message rows in short reads.

A common word matches a large share of all messages. One statement over their full rows kept a
single database read open for as long as that took, and the write log can't be reused past an
open read.
"""

from __future__ import annotations

import json
import re
import sqlite3

import pytest

from infra.thread_confinement import Reader
from tools import query_helpers
from tools.query_helpers import _MATCHES_PER_READ, search_messages_fts

MATCHES = 4 * _MATCHES_PER_READ
THREADS = ("t-one", "t-two")


@pytest.fixture
def search_db(isolated_db):  # noqa: ARG001 - isolated_db builds the schema
    """Four reads' worth of matching messages, mostly the assistant's, over two threads."""
    from infra import database
    from infra.db_connection import register_message_sql_functions
    from infra.db_fts import _init_comment_fts, _init_messages_fts

    db = database.get_db()
    for thread_id in THREADS:
        db.execute(
            "INSERT INTO threads(id,user_id,model,title,created_at,updated_at) VALUES (?,'u','m','T','t','t')",
            (thread_id,),
        )
    _init_messages_fts(db)
    _init_comment_fts(db)
    # Lengths differ, so scores do; every 40th message is a person's.
    db.executemany(
        "INSERT INTO messages(id,thread_id,role,content,created_at,delivery_state,seq) VALUES (?,?,?,?,'t','delivered',?)",
        [
            (f"m{index}", THREADS[index % 2], "user" if index % 40 == 0 else "assistant",
             "heron " + "filler " * (index * 7 % MATCHES), index)
            for index in range(MATCHES)
        ],
    )
    db.commit()
    db.close()
    connection = sqlite3.connect(database.DB_PATH)
    connection.row_factory = sqlite3.Row
    register_message_sql_functions(connection)
    yield connection
    connection.close()


@pytest.mark.parametrize("where, filters, limit", (
    ("1", {}, 20),
    ("m.role='user'", {"sender": "human"}, 14),
    ("m.role='user'", {"sender": "human"}, 50),  # more than there are
    ("m.thread_id='t-two'", {"thread_id": "t-two"}, 50),
    ("m.thread_id='t-one' AND m.role='user'", {"thread_id": "t-one", "sender": "human"}, 3),
))
def test_the_best_ranked_messages_that_pass_the_filters_are_returned_in_rank_order(search_db, where, filters, limit):
    expected = search_db.execute(
        "SELECT m.id, bm25(messages_fts) AS score FROM messages_fts JOIN messages m ON m.rowid=messages_fts.rowid "
        f"WHERE messages_fts MATCH 'heron' AND {where} ORDER BY score LIMIT ?", (limit,),
    ).fetchall()

    found = search_messages_fts(search_db, "heron", reader=Reader.person(), limit=limit, **filters)

    assert [row["id"] for row in found] == [row["id"] for row in expected]
    assert [row["bm25_score"] for row in found] == pytest.approx([row["score"] for row in expected])


def _rows_opened(db) -> list[list[int]]:
    """The message rowids each of a search's row reads opens, filled in as it runs."""
    reads: list[list[int]] = []

    def note(sql: str) -> None:
        if "match_rank" in sql:
            hits = re.search(r"json_each\('(.*?)'\)", sql)
            assert hits is not None
            reads.append([hit[0] for hit in json.loads(hits[1])])

    db.set_trace_callback(note)
    return reads


@pytest.mark.parametrize("sender, role", (("human", "user"), ("subagent_result", "user"), ("plan_wake", "system")))
def test_a_senders_search_opens_only_messages_stored_under_its_role(search_db, sender, role):
    reads = _rows_opened(search_db)

    search_messages_fts(search_db, "heron", reader=Reader.person(), sender=sender, limit=50)

    assert sorted(sum(reads, [])) == [
        row[0] for row in search_db.execute("SELECT rowid FROM messages WHERE role=? ORDER BY rowid", (role,))]


def test_a_search_for_a_roles_own_name_keeps_its_scores_with_a_sender(search_db):
    # The index holds the role as text, so this word matches every message of a person.
    every = search_messages_fts(search_db, "user", reader=Reader.person(), limit=50)
    persons = search_messages_fts(search_db, "user", reader=Reader.person(), sender="human", limit=50)

    assert len(persons) == MATCHES // 40
    assert [(row["id"], row["bm25_score"]) for row in persons] == [(row["id"], row["bm25_score"]) for row in every]


def test_a_search_stops_reading_messages_once_it_has_enough(search_db):
    statements: list[str] = []
    search_db.set_trace_callback(statements.append)

    assert len(search_messages_fts(search_db, "heron", reader=Reader.person(), limit=20)) == 20

    assert len([sql for sql in statements if "json_each" in sql and "m.content" in sql]) == 1


@pytest.mark.parametrize("per_sort", (query_helpers._MATCHES_PER_SORT, 70))
def test_a_search_that_passes_nothing_nears_one_pass_in_stored_order(search_db, monkeypatch, per_sort):
    # At 70 every stretch is sorted in several runs, whose merge has to give the same order.
    monkeypatch.setattr(query_helpers, "_MATCHES_PER_SORT", per_sort)
    # The sender's own role, so only the message rows can tell that none is from it.
    search_db.execute("UPDATE messages SET role='system'")
    search_db.commit()
    reads = _rows_opened(search_db)

    assert search_messages_fts(search_db, "heron", reader=Reader.person(), sender="plan_wake") == []

    # Three stretches of ranks, each as long as all before it: 200, 200 and 400 matches.
    assert [len(read) for read in reads] == [_MATCHES_PER_READ] * 4
    for stretch in (reads[0], reads[1], reads[2] + reads[3]):
        assert stretch == sorted(stretch)
    assert sorted(sum(reads, [])) == [row[0] for row in search_db.execute("SELECT rowid FROM messages ORDER BY rowid")]


def test_the_write_log_can_be_emptied_between_a_searchs_reads(search_db):
    from infra import database

    other = sqlite3.connect(database.DB_PATH, timeout=0)
    emptied: list[bool] = []

    def write_and_checkpoint(sql: str) -> None:
        """Runs as each of the search's statements starts, before it reads anything."""
        if "m.content" in sql:
            other.execute("UPDATE threads SET title=title || '.' WHERE id='t-one'")
            other.commit()
            emptied.append(other.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0)

    search_db.set_trace_callback(write_and_checkpoint)
    try:
        found = search_messages_fts(search_db, "heron", reader=Reader.person(), sender="assistant", limit=MATCHES)
    finally:
        search_db.set_trace_callback(None)
        other.close()

    assert len(found) == MATCHES - MATCHES // 40
    assert emptied == [True] * 4
