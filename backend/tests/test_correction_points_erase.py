"""What agents recorded about a correction goes with its chat, or with its document (``core.correction_erase``)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from core.correction_learning import OUTCOME_EVENT, TRIAGE_EVENT
from core.thread_family import delete_thread_family, thread_family_ids
from core.thread_lifecycle import run_retention_sweep
from infra.database import get_db, write_transaction
from infra.outcome_events import TOMBSTONE
from registry import models as registry_models
from tests import correction_points_fixtures as seed
from tests.correction_points_fixtures import counts, subjects

INSTRUCTION = "Use the current price list."


@pytest.fixture
def db(isolated_db, tmp_path, monkeypatch):
    seed.use_workspace(monkeypatch, tmp_path)
    connection = get_db()
    seed.add_thread(connection, "agent")
    seed.add_thread(connection, "worker")
    connection.execute(
        "UPDATE threads SET agent_enabled=0,agent_status=NULL,agent_responsibility=NULL,spawned_by='agent' WHERE id='worker'",
    )
    seed.add_thread(connection, "neighbour")
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def instruction(tmp_path):
    """The file a correction was written into; it must be on disk, unchanged, after every erase."""
    path = tmp_path / "prices.md"
    path.write_text(INSTRUCTION)
    yield str(path)
    assert path.read_text() == INSTRUCTION


def _sorted_twice(db, subject: str, instruction: str) -> str:
    """Two points with a sentence, the first closed with the file its lesson went into."""
    seed.sort(db, subject, 1)
    seed.sort(db, subject, 2)
    seed.close(db, subject, 1, outcome="instruction", instruction_file=instruction)
    return subject


def _records(db, subject: str) -> list[tuple[bool, str]]:
    """Whether each sorting and closing record is withdrawn, and everything it still says."""
    return [(row["retracted_at"] is not None, row["attributes"]) for row in db.execute(
        "SELECT retracted_at,attributes FROM outcome_events WHERE subject_key=? AND event_name IN (?,?)",
        (subject, TRIAGE_EVENT, OUTCOME_EVENT),
    )]


def _erased(db, subject: str) -> bool:
    records = _records(db, subject)
    assert len(records) == 3  # the bare records stay, for the figures that ask only whether one exists
    assert len({withdrawn for withdrawn, _ in records}) == 1
    assert all((said == TOMBSTONE) == withdrawn for withdrawn, said in records)
    return records[0][0]


def _delete(db, thread: str) -> None:
    db.commit()
    with write_transaction(db, scope="test_delete_family"):
        delete_thread_family(db, thread_family_ids(db, thread))


def _sweep(db, workspace, *, days: int):
    db.commit()
    return run_retention_sweep(db, now=datetime.now(timezone.utc) + timedelta(days=days), workspace=workspace)


def test_deleting_a_chat_erases_what_was_recorded_about_corrections_made_in_it(db, tmp_path, instruction):
    letter = seed.document(db, "neighbour", tmp_path / "letter.md")
    made_here = [
        _sorted_twice(db, subject, instruction) for subject in
        (seed.message(db, "m1", "agent"), seed.chat_comment(db, "c1", "agent"), seed.decision_answer(db, "choice", "agent"))
    ]
    elsewhere = _sorted_twice(db, seed.message(db, "m2", "neighbour"), instruction)
    on_document = _sorted_twice(db, seed.doc_comment(db, "d1", "agent", letter), instruction)

    _delete(db, "agent")

    assert [_erased(db, subject) for subject in made_here] == [True] * 3
    assert not _erased(db, elsewhere)
    assert not _erased(db, on_document)  # it goes with the document


def test_a_worker_deleted_with_its_parent_has_its_corrections_erased(db, instruction):
    subject = _sorted_twice(db, seed.message(db, "m1", "worker"), instruction)

    _delete(db, "agent")

    assert db.execute("SELECT 1 FROM threads WHERE id='worker'").fetchone() is None
    assert _erased(db, subject)


def test_purging_a_chat_erases_what_was_recorded_about_corrections_made_in_it(db, tmp_path, instruction):
    subject = _sorted_twice(db, seed.message(db, "m1", "worker"), instruction)
    elsewhere = _sorted_twice(db, seed.message(db, "m2", "neighbour"), instruction)
    db.execute("UPDATE threads SET lifecycle_state='archived',archived_at=?,archived_reason='user' WHERE id='worker'", (seed.AT,))

    report = _sweep(db, tmp_path, days=400)

    assert report.purged == ["worker"]
    assert _erased(db, subject)
    assert not _erased(db, elsewhere)


def test_a_document_that_stays_gone_is_hidden_at_once_and_erased_after_the_trim_period(db, tmp_path, instruction):
    letter = seed.document(db, "neighbour", tmp_path / "letter.md")
    subject = _sorted_twice(db, seed.doc_comment(db, "d1", "agent", letter), instruction)
    unsorted = seed.doc_comment(db, "d2", "agent", letter)
    kept = _sorted_twice(db, seed.doc_comment(db, "d3", "agent", seed.document(db, "neighbour", tmp_path / "kept.md")), instruction)
    assert (subjects(db, "sorted"), subjects(db, "waiting")) == ([subject] * 2 + [kept] * 2, [unsorted])

    (tmp_path / "letter.md").unlink()
    registry_models.retire(letter, tombstone=True, cause="file_gone", db=db)
    assert (subjects(db, "sorted"), subjects(db, "waiting")) == ([kept] * 2, [])
    assert (counts(db)["sorted_corrections"], counts(db)["waiting"]) == (1, 0)

    assert _sweep(db, tmp_path, days=29).document_corrections_erased == 0
    assert not _erased(db, subject)

    assert _sweep(db, tmp_path, days=31).document_corrections_erased == 3
    assert _erased(db, subject)
    assert not _erased(db, kept)
    assert _sweep(db, tmp_path, days=32).document_corrections_erased == 0


def test_a_document_that_came_back_keeps_its_records_and_shows_them_again(db, tmp_path, instruction):
    letter = seed.document(db, "neighbour", tmp_path / "letter.md")
    subject = _sorted_twice(db, seed.doc_comment(db, "d1", "agent", letter), instruction)
    registry_models.retire(letter, tombstone=True, cause="file_gone", db=db)
    assert subjects(db, "sorted") == []

    assert seed.document(db, "neighbour", tmp_path / "letter.md") == letter
    assert _sweep(db, tmp_path, days=400).document_corrections_erased == 0
    assert not _erased(db, subject)
    assert subjects(db, "sorted") == [subject] * 2


def test_a_file_that_comes_back_as_the_sweep_starts_to_erase_keeps_its_records(db, tmp_path, instruction, monkeypatch):
    letter = seed.document(db, "neighbour", tmp_path / "letter.md")
    subject = _sorted_twice(db, seed.doc_comment(db, "d1", "agent", letter), instruction)
    registry_models.retire(letter, tombstone=True, cause="file_gone", db=db)

    def returned_first(connection, *, scope):
        seed.document(connection, "neighbour", tmp_path / "letter.md")
        connection.commit()
        return write_transaction(connection, scope=scope)

    monkeypatch.setattr("core.correction_erase.write_transaction", returned_first)
    assert _sweep(db, tmp_path, days=400).document_corrections_erased == 0
    assert not _erased(db, subject)


def test_a_document_erased_before_its_file_returned_neither_shows_nor_waits(db, tmp_path, instruction):
    letter = seed.document(db, "neighbour", tmp_path / "letter.md")
    subject = _sorted_twice(db, seed.doc_comment(db, "d1", "agent", letter), instruction)
    registry_models.retire(letter, tombstone=True, cause="file_gone", db=db)
    _sweep(db, tmp_path, days=31)

    assert seed.document(db, "neighbour", tmp_path / "letter.md") == letter
    assert _erased(db, subject)
    assert [subjects(db, name) for name in ("waiting", "sorted", "set_aside")] == [[], [], []]


def test_the_sentence_is_in_no_outcome_event_after_the_chat_is_deleted(db, instruction):
    _sorted_twice(db, seed.message(db, "m1", "agent"), instruction)
    _delete(db, "agent")

    stored = json.dumps([tuple(row) for row in db.execute("SELECT * FROM outcome_events")])
    assert seed.WRONG not in stored and instruction not in stored
