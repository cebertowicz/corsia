"""Schema 222 -> 223: the page claim table, and the answered, edit-checked and given columns, added to existing rows.

An edit already delivered before the step is not owed a check and keeps an unknown check time;
everything else keeps its values.
"""
import sqlite3

from infra.database_migrations import ADDITIVE_STEPS, MIGRATIONS
from infra.doc_feedback_schema import DOC_FEEDBACK_SCHEMA_SQL
from infra.migration_222_to_223_page_claims import migrate_222_to_223
from infra.schema import SCHEMA_VERSION
from tests.plan_writer_authorizer import _original_connect

_EDIT_CHECKED = (",\n        -- The edit this batch held was checked at the clean end of the run it was given to.\n        edit_checked_at TEXT,"
                 "\n        -- The run this batch was last given to: a side run's fork id, or 'main' for the main run (any of its turns).\n        given_run TEXT,"
                 "\n        -- The input that carried it live to the main run: the turn that takes that input was given it.\n        given_message_id TEXT,"
                 "\n        -- 0 only for an edit delivered before schema 223 had a check step: no run is asked to check it,"
                 "\n        -- and its check time is unknown.\n        check_owed INTEGER NOT NULL DEFAULT 1")
_ANSWERED = "\n        -- The recipient replied in the item's thread, resolved, decided or acknowledged it.\n        answered_at TEXT,"


def _version_222() -> sqlite3.Connection:
    old = DOC_FEEDBACK_SCHEMA_SQL.replace(_EDIT_CHECKED, "").replace(_ANSWERED, "")
    assert old.count("edit_checked_at") == 0 and old.count("answered_at") == 0 and old.count("given_run") == 0 and old.count("given_message_id") == 0 and old.count("check_owed") == 0
    # A bare stand-in schema on an unguarded, disposable connection, as the additive-step proof uses.
    db = _original_connect(":memory:")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
        CREATE TABLE artifact_identities (id TEXT PRIMARY KEY);
        CREATE TABLE doc_comments (id TEXT PRIMARY KEY);
        CREATE TABLE plan_nodes (id TEXT PRIMARY KEY);
        CREATE TABLE threads (id TEXT PRIMARY KEY);
        INSERT INTO artifact_identities(id) VALUES ('a');
        INSERT INTO doc_comments(id) VALUES ('c1'), ('c2');
        INSERT INTO plan_nodes(id) VALUES ('n');
    """)
    db.executescript(old)
    db.execute(
        "INSERT INTO doc_feedback_batches(id,artifact_id,author_kind,author_id,recipient_id,state,opened_at,"
        "last_item_at,closes_at,closed_reason,item_count,delivered_node_id,delivery_outcome,attempts,created_at,updated_at)"
        " VALUES ('b','a','agent','reviewer','owner','delivered','t1','t2','t3','submit',2,'n','node',1,'t0','t4')")
    db.execute("INSERT INTO doc_feedback_batch_items(batch_id,comment_id) VALUES ('b','c1')")
    db.execute("INSERT INTO doc_feedback_batch_items(batch_id,comment_id,event,event_at,event_by) VALUES ('b','c2','reopened','t5','ui')")
    # 'e' was delivered holding an edit and a comment (its edit row is gone); 'w' holds an edit still waiting.
    for batch_id, state, count in (('e', 'delivered', 2), ('w', 'open', 1)):
        db.execute(
            "INSERT INTO doc_feedback_batches(id,artifact_id,author_kind,author_id,recipient_id,state,opened_at,"
            "last_item_at,closes_at,item_count,created_at,updated_at) VALUES (?,'a','user','ui','owner',?,'t1','t2','t3',?,'t0','t4')",
            (batch_id, state, count))
    db.execute("INSERT INTO doc_feedback_batch_items(batch_id,comment_id) VALUES ('e','c1')")
    db.commit()
    return db


def _rows(db, table):
    return [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]


def test_the_step_is_registered_with_the_full_check_and_the_version_is_current():
    assert MIGRATIONS[222] is migrate_222_to_223
    # It writes existing rows (the delivered-edit backfill), so it is not additive.
    assert 222 not in ADDITIVE_STEPS
    assert SCHEMA_VERSION == 234


def test_the_claim_table_and_its_indexes_exist():
    db = _version_222()
    migrate_222_to_223(db)
    db.commit()
    columns = [row[1] for row in db.execute("PRAGMA table_info(doc_page_claims)")]
    assert columns == ["node_id", "thread_id", "holder", "fork_id", "claimed_at", "blocked_by"]
    indexes = {row[1]: row[2] for row in db.execute("PRAGMA index_list(doc_page_claims)")}
    assert indexes["idx_doc_page_claims_thread"] == 0
    assert indexes["idx_doc_page_claims_fork"] == 1
    assert [tuple(row)[2:] for row in db.execute("PRAGMA foreign_key_list(doc_page_claims)")] == [
        ("plan_nodes", "node_id", "id", "NO ACTION", "CASCADE", "NONE")]


def test_the_batches_get_an_index_by_page_task():
    db = _version_222()
    migrate_222_to_223(db)
    db.commit()
    indexes = {row[1]: row[2] for row in db.execute("PRAGMA index_list(doc_feedback_batches)")}
    assert indexes["idx_doc_feedback_batches_delivered_node"] == 0
    assert [row[2] for row in db.execute("PRAGMA index_info(idx_doc_feedback_batches_delivered_node)")] == [
        "delivered_node_id"]


def test_existing_rows_keep_their_values_with_the_new_columns_empty():
    db = _version_222()
    batches, items = _rows(db, "doc_feedback_batches"), _rows(db, "doc_feedback_batch_items")
    migrate_222_to_223(db)
    db.commit()
    assert [row[1] for row in db.execute("PRAGMA table_info(doc_feedback_batches)")][-4:] == [
        "edit_checked_at", "given_run", "given_message_id", "check_owed"]
    after = _rows(db, "doc_feedback_batches")
    assert [row[:-4] for row in after] == batches
    added = {row[0]: row[-4:] for row in after}
    # Only the edit delivered before the step is not owed a check; no check time is made up and nothing is given.
    assert added["e"] == (None, None, None, 0)
    assert added["b"] == (None, None, None, 1) and added["w"] == (None, None, None, 1)
    assert _rows(db, "doc_feedback_batch_items") == [row + (None,) for row in items]
    assert _rows(db, "doc_page_claims") == []
    assert _rows(db, "doc_page_news") == []
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_second_run_changes_nothing():
    db = _version_222()
    migrate_222_to_223(db)
    once = list(db.iterdump())
    # An edit delivered after the step is left for its run to check, even if the step runs again.
    db.execute("UPDATE doc_feedback_batches SET state='delivered' WHERE id='w'")
    migrate_222_to_223(db)
    assert tuple(db.execute("SELECT edit_checked_at, check_owed FROM doc_feedback_batches WHERE id='w'").fetchone()) == (None, 1)
    db.execute("UPDATE doc_feedback_batches SET state='open' WHERE id='w'")
    assert list(db.iterdump()) == once


def test_one_claim_per_page_task_and_a_fork_holder_names_its_fork():
    db = _version_222()
    migrate_222_to_223(db)
    db.execute("INSERT INTO doc_page_claims(node_id,thread_id,holder,claimed_at) VALUES ('n','agent','main','t')")
    claim = "INSERT INTO doc_page_claims(node_id,thread_id,holder,fork_id,claimed_at) VALUES (?,?,?,?,'t')"
    assert db.execute(claim.replace("INSERT", "INSERT OR IGNORE"), ("n", "agent", "fork", "f1")).rowcount == 0
    db.execute("INSERT INTO plan_nodes(id) VALUES ('m')")
    for holder, fork_id in (("fork", None), ("main", "f1"), ("blocked", "f1"), ("other", None)):
        try:
            db.execute(claim, ("m", "agent", holder, fork_id))
        except sqlite3.IntegrityError:
            continue
        raise AssertionError(f"{holder} with fork {fork_id} was accepted")


def test_the_page_news_table_is_keyed_to_its_thread_and_page_task_and_goes_with_the_thread():
    db = _version_222()
    migrate_222_to_223(db)
    assert [row[1] for row in db.execute("PRAGMA table_info(doc_page_news)")] == [
        "id", "thread_id", "node_id", "kind", "batch_id", "text", "created_at"]
    assert {row[1]: row[2] for row in db.execute("PRAGMA index_list(doc_page_news)")}["idx_doc_page_news_thread"] == 0
    assert sorted(tuple(row)[2:] for row in db.execute("PRAGMA foreign_key_list(doc_page_news)")) == [
        ("plan_nodes", "node_id", "id", "NO ACTION", "CASCADE", "NONE"),
        ("threads", "thread_id", "id", "NO ACTION", "CASCADE", "NONE")]
    db.execute("INSERT INTO threads(id) VALUES ('agent')")
    news = "INSERT INTO doc_page_news(id,thread_id,node_id,kind,batch_id,text,created_at) VALUES (?,'agent','n',?,?,'x','t')"
    db.execute(news, ("1", "landed", "b"))
    db.execute(news, ("2", "side_run", None))
    try:
        db.execute(news, ("3", "other", None))
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("an unknown kind was accepted")
    db.execute("DELETE FROM threads WHERE id='agent'")
    assert _rows(db, "doc_page_news") == []
