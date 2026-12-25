"""What a reader gets of Local-only comments while its own model switch is running or has failed, and what
its side run gets once the agent has moved to another model."""

import asyncio
from types import SimpleNamespace

import pytest

from doc_feedback_helpers import add_comment, seed_document, seed_thread
from doceditor import comment_recipients
from infra import local_only, model_switches
from infra.database import get_db
from page_claim_helpers import side_run_page
from tools.documents import DocCommentsListTool
from tools.registry import ToolRegistry

LOCAL, CLOUD, OTHER_CLOUD = "omlx@local/reader", "cloud/reader", "cloud/other"


@pytest.fixture
def page(isolated_db, monkeypatch):
    """A page with one comment by a Local only agent, and the agent about to read it."""
    monkeypatch.setattr(local_only, "_is_cloud", lambda selector, **_kw: selector != LOCAL)
    monkeypatch.setattr(model_switches, "bind_model_account", lambda *_args, **_kw: None)
    db = get_db()
    for thread_id in ("owner", "private", "reader"):
        seed_thread(db, thread_id)
    db.execute("UPDATE threads SET local_only=1 WHERE id='private'")
    artifact_id = seed_document(db, "owner")
    root, _ = add_comment(db, artifact_id, author_id="private", body="Private words")
    db.commit()
    yield db, artifact_id, root
    db.close()


def _switch(db, current: str, target: str | None, *, failed: bool) -> None:
    db.execute("UPDATE threads SET model=? WHERE id='reader'", (current,))
    db.commit()
    if target is None:
        return
    model_switches.request_switch("reader", target, operation_id="switch", requested_at="2026-12-24T00:00:00+00:00")
    if failed:
        model_switches.fail_switch("switch", error="the model would not load")


# A read's answer goes into the turn already running, on the current model, and then moves with the
# chat, so either model being a cloud one withholds.
SWITCHES = [
    (CLOUD, None, False, False),
    (LOCAL, None, False, True),
    (CLOUD, LOCAL, False, False),
    (CLOUD, LOCAL, True, False),
    (LOCAL, CLOUD, False, False),
    (CLOUD, OTHER_CLOUD, False, False),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("current", "target", "failed", "shown"), SWITCHES)
async def test_comment_list_during_a_switch(page, current, target, failed, shown):
    db, artifact_id, _root = page
    _switch(db, current, target, failed=failed)
    result = await DocCommentsListTool().execute(artifact_id=artifact_id, _thread_id="reader")
    assert ("Private words" in result) is shown


@pytest.mark.parametrize(("current", "target", "failed", "shown"), SWITCHES)
def test_tagged_reply_context_during_a_switch(page, current, target, failed, shown):
    db, artifact_id, root = page
    _switch(db, current, target, failed=failed)
    reply, _ = add_comment(db, artifact_id, author_kind="user", author_id=None, parent_id=root["id"])
    assert ("Private words" in comment_recipients.thread_context(db, reply, "reader")) is shown


@pytest.mark.parametrize(("launched_on", "agent_now_on", "shown"), [
    (CLOUD, LOCAL, False),
    (LOCAL, CLOUD, True),
    (LOCAL, LOCAL, True),
    (None, LOCAL, False),
])
def test_a_side_run_lists_comments_for_the_model_it_was_launched_on(
        isolated_db, monkeypatch, launched_on, agent_now_on, shown):
    """A side run keeps its launch model, so once the agent has switched, its row describes another reader."""
    from core.comment_side_run_kind import execute_side_run_tool
    from doceditor import page_claims
    from infra import state

    monkeypatch.setattr(local_only, "_is_cloud", lambda selector, **_kw: selector != LOCAL)
    monkeypatch.setattr(page_claims, "start_side_run", lambda _fork_id: None)
    db = get_db()
    try:
        artifact_id, _root, _page, fork_id = side_run_page(db)
        seed_thread(db, "private")
        db.execute("UPDATE threads SET local_only=1 WHERE id='private'")
        db.execute("UPDATE threads SET model=?,pending_model=NULL WHERE id='owner'", (agent_now_on,))
        db.commit()
        add_comment(db, artifact_id, author_id="private", body="Private words")
        db.commit()
    finally:
        db.close()
    registry = ToolRegistry()
    registry.register(DocCommentsListTool())
    request = SimpleNamespace(fork_id=fork_id, thread_id="owner", working_dir="/workspace",
                              target=SimpleNamespace(catalog_id=launched_on))

    marker = state._current_thread_id.set("owner")
    try:
        result = asyncio.run(execute_side_run_tool(
            SimpleNamespace(tools=registry), "doc_comments_list", {"artifact_id": artifact_id},
            asyncio.Event(), request))
    finally:
        state._current_thread_id.reset(marker)

    assert artifact_id in result
    assert ("Private words" in result) is shown
