"""A Local only chat's own words stay out of the plan lines an agent is given without asking.

Two lines name what the reader's own task waits on: the plan reminder beside a Turn's first tool
result, and the thin plan status in its digest and checkpoint. Each follows the notices' rule.
"""

from __future__ import annotations

import json

import pytest

from core.thread_family import delete_thread_family
from infra import local_only
from infra.database import write_transaction
from plans import service, status_context
from plans.current import read_checkpoint_status, read_current_status
from plans.upkeep_notice import notice_for
from tests.test_plan_conductor_task_adds import PLAIN_AGENT, WORKSPACE_CONDUCTOR, _mutate, db  # noqa: F401
from tests.test_plan_local_only_chat_notices import LOCAL, TITLE, _end, _mark, _model, _task, _wait_on

OWN = "Pay the baker"
#: The reader and whose rule applies: a chat's own mark, or its project's setting.
RULES = pytest.mark.parametrize("rule", ["chat", "project"])
ENDS = pytest.mark.parametrize("failed", [False, True], ids=["waiting", "failed"])


@pytest.fixture(autouse=True)
def _models(monkeypatch):
    """Every model but ``LOCAL`` runs in the cloud."""
    monkeypatch.setattr(local_only, "_is_cloud", lambda selector, *, db: selector != LOCAL)


def _held(db, rule: str | None, *, failed: bool = False, model: str | None = None):
    """The reader, whose started task waits on one in the lane's plan, under this rule."""
    reader = WORKSPACE_CONDUCTOR if rule == "project" else PLAIN_AGENT
    foreign = _task(db, "lane", TITLE)
    own = _task(db, str(reader.thread_id), OWN)
    _mutate(db, own.plan_id, "start", {"node_id": own.id, "expected_revision": own.revision}, reader)
    _wait_on(db, reader, service.get_node(own.id, db=db), foreign)
    if model:
        _model(db, str(reader.thread_id), model)
    if failed:
        _end(db, foreign.plan_id, foreign.id, "failed")
    if rule == "chat":
        _mark(db)
    elif rule == "project":
        db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('project-a',1)")
        db.commit()
    return reader, own


def _status(db, own) -> str:
    computed = status_context.compute_status(db, service._plan_row(db, own.plan_id))
    assert computed is not None
    return computed[0]


@RULES
@ENDS
def test_the_reminder_leaves_out_the_words(db, rule, failed):
    reader, _own = _held(db, rule, failed=failed)

    line = notice_for(db, reader.thread_id, "bash")
    assert OWN in line
    assert TITLE not in line and "lane" not in line


@RULES
@ENDS
def test_the_status_line_leaves_out_the_words(db, rule, failed):
    _reader, own = _held(db, rule, failed=failed)

    line = _status(db, own)
    assert OWN in line
    assert TITLE not in line and "lane" not in line


@RULES
def test_a_checkpoints_plan_status_leaves_out_the_words(db, rule):
    reader, _own = _held(db, rule)

    line = json.dumps(read_checkpoint_status(actor=reader, db=db))
    assert OWN in line
    assert TITLE not in line and "lane" not in line


@pytest.mark.parametrize("model", ["cloud/model", LOCAL], ids=["cloud reader", "local reader"])
def test_a_wait_on_a_deleted_chats_task_says_so_without_its_title(db, model):
    reader, own = _held(db, None, failed=True, model=model)
    db.execute("PRAGMA foreign_keys=OFF")  # as on the app's own connections
    with write_transaction(db, scope="test_delete_chat") as connection:
        delete_thread_family(connection, ["lane"])

    for line in (notice_for(db, reader.thread_id, "bash"), _status(db, own)):
        assert OWN in line and "deleted chat" in line
        assert TITLE not in line


# --- as before ---


@pytest.mark.parametrize("rule,model", [(None, None), ("chat", LOCAL), ("project", LOCAL)],
                         ids=["nothing marked", "chat, local reader", "project, Local only reader"])
def test_a_reader_who_may_have_the_words_still_gets_them(db, rule, model):
    reader, own = _held(db, rule, model=model)
    if rule == "project":  # The project's rule asks whether the reader's own chat is Local only.
        db.execute("UPDATE threads SET local_only=1 WHERE id=?", (reader.thread_id,))
        db.commit()

    assert TITLE in notice_for(db, reader.thread_id, "bash")
    assert TITLE in _status(db, own)


def test_a_projects_words_stay_inside_it_whatever_model_the_reader_is_on(db):
    reader, own = _held(db, "project", model=LOCAL)

    assert TITLE not in notice_for(db, reader.thread_id, "bash")
    assert TITLE not in _status(db, own)


def test_a_plan_read_is_as_it_was(db):
    reader, own = _held(db, None)

    def read() -> str:
        node = read_current_status(actor=reader, node_id=own.id, db=db)
        assert node is not None
        return json.dumps(node["execution"], sort_keys=True)

    before = read()
    assert TITLE in before
    _mark(db)
    assert read() == before
