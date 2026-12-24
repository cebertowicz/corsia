"""What a reader gets of Local-only comments while its own model switch is running or has failed."""

import pytest

from doc_feedback_helpers import add_comment, seed_document, seed_thread
from doceditor import comment_recipients
from infra import local_only, model_switches
from infra.database import get_db
from tools.documents import DocCommentsListTool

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
