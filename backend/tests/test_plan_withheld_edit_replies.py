"""A plan edit's reply says what a task waits on by the same rule as a plan read.

Two replies name another task's wait: the top of the plan an own add or insert gets back, and the
reason a task named to start next did not start.
"""

from __future__ import annotations

import json

import pytest

from infra.project_fence import WITHHELD_LOCAL_ONLY
from plans import service
from tests.plan_close_next_helpers import plan_update
from tests.test_current_plan_bounded_read import _tool_env
from tests.test_plan_conductor_task_adds import WORKSPACE_CONDUCTOR, db  # noqa: F401
from tests.test_plan_local_only_chat_notices import TITLE, _task
from tests.test_plan_local_only_status_words import OWN, _held, _models  # noqa: F401

ADDS = pytest.mark.parametrize("operation", ["add", "insert"])


def _reads_the_project(db) -> None:
    """Put the reader on the project's side of its rule."""
    db.execute("UPDATE threads SET local_only=1 WHERE id=?", (WORKSPACE_CONDUCTOR.thread_id,))
    db.commit()


def _placed(db, own, operation: str) -> str:
    """The row for the reader's waiting task, in the reply to its own top-level add or insert."""
    body = {"kind": "task", "title": "Sweep the floor", "acceptance_criteria": "Swept", "size": "S"}
    if operation == "insert":
        body["before_node_id"] = own.id
    reply = plan_update(db, own.plan_id, operation, body, actor=WORKSPACE_CONDUCTOR)
    [line] = [line for line in reply["top_of_plan"]["items"] if OWN in line]
    return line


@ADDS
def test_an_adds_reply_leaves_out_what_a_read_would(db, operation):  # noqa: F811
    _reader, own = _held(db, "project")

    line = _placed(db, own, operation)
    assert TITLE not in line
    assert WITHHELD_LOCAL_ONLY[:20] in line


@ADDS
def test_an_adds_reply_keeps_the_words_for_a_reader_who_may_have_them(db, operation):  # noqa: F811
    _reader, own = _held(db, "project")
    _reads_the_project(db)

    assert TITLE in _placed(db, own, operation)


def _named(db, monkeypatch, own) -> dict:
    """What closing another task says about ``own``, named to start next."""
    done = _task(db, str(WORKSPACE_CONDUCTOR.thread_id), "Sweep the floor")
    result = _tool_env(db, monkeypatch)._mutation_operation(
        WORKSPACE_CONDUCTOR.thread_id, {"user_id": "user", "project_id": None}, None, own.plan_id, "close_node",
        {"node_id": done.id, "reason": "Not needed", "expected_revision": done.revision, "next_node_id": own.id},
        "named-start", {},
    ).result
    assert (result["next"]["named"]["started"], result["next"]["named"]["refusal"]) == (False, "not_ready")
    return result


@pytest.mark.parametrize("failed", [False, True], ids=["waiting", "failed"])
def test_why_a_named_task_did_not_start_leaves_out_what_a_read_would(db, monkeypatch, failed):  # noqa: F811
    _reader, own = _held(db, "project", failed=failed)

    result = _named(db, monkeypatch, own)
    assert TITLE not in json.dumps(result)
    assert result["next"]["named"]["reason"] == WITHHELD_LOCAL_ONLY


def test_why_a_named_task_did_not_start_keeps_the_words_for_a_reader_who_may_have_them(db, monkeypatch):  # noqa: F811
    _reader, own = _held(db, "project")
    _reads_the_project(db)

    assert TITLE in _named(db, monkeypatch, own)["next"]["named"]["reason"]


def test_a_named_tasks_own_reason_is_untouched(db, monkeypatch):  # noqa: F811
    """A pause the reader set itself is its own words, whatever the project's rule."""
    _held(db, "project")
    own = _task(db, str(WORKSPACE_CONDUCTOR.thread_id), "Order flour")
    plan_update(db, own.plan_id, "block_node", {
        "node_id": own.id, "expected_revision": own.revision, "owner_kind": "external",
        "reason": "Mill is shut", "reason_key": "mill",
    }, actor=WORKSPACE_CONDUCTOR)

    assert "Mill is shut" in _named(db, monkeypatch, service.get_node(own.id, db=db))["next"]["named"]["reason"]
