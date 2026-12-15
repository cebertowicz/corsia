"""Who owns an instruction file the registry has never seen when the first comment lands on it.

Every test posts through the real comment create (``create_in_db``, the function every comment
producer calls) against a real registry in a fresh workspace: nothing in ``registry`` is stubbed.
"""
from __future__ import annotations

from doceditor import feedback_comments
from doceditor.comment_create_db import CommentInput, create_in_db
from doceditor.comment_creation import CreateReceipt
from infra.database import get_db
from registry.instruction_owners import recorded_owner
from tests.event_routing_helpers import mk_session
from tests.test_instruction_owners import _project, workspace  # noqa: F401 - setup helper and fixture


def _post(path, *, thread_id, user_id="user-1", author_kind="agent", artifact_id=None, client_id=None):
    """One comment through the real create, registering ``path`` when the caller names it by path."""
    row, _registered, _feedback, _created = create_in_db(CommentInput(
        artifact_id=artifact_id, path=str(path), body="Who decides this?",
        author=thread_id or "Person", author_kind=author_kind, user_id=user_id,
        author_thread_id=thread_id, registration=None if artifact_id is not None else {"path": str(path)},
    ), None, client_id or f"first-comment-{path.stem}", CreateReceipt())
    return row


def _read(fn):
    db = get_db()
    try:
        return fn(db)
    finally:
        db.close()


def _owner_and_recipients(path, row):
    def read(db):
        return recorded_owner(path, db=db), set(feedback_comments.recipients(db, row))
    return _read(read)


# --- the first comment on a file no one owns yet ----------------------------------------------------------------


def test_the_first_comment_on_an_unregistered_project_file_leaves_its_lead_the_owner(workspace):
    _project(workspace, "led", conductor="led-conductor")
    mk_session("commenter", project_id="led")
    path = workspace / "projects" / "led" / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")

    row = _post(path, thread_id="commenter")
    owner, recipients = _owner_and_recipients(path, row)

    assert owner == "led-conductor"
    assert "led-conductor" in recipients


def test_the_first_comment_on_an_ordinary_project_document_still_registers_the_commenter(workspace):
    _project(workspace, "led", conductor="led-conductor")
    mk_session("commenter", project_id="led")
    path = workspace / "projects" / "led" / "shared" / "NOTES.md"
    path.parent.mkdir(parents=True)
    path.write_text("# notes\n")

    row = _post(path, thread_id="commenter")
    owner, recipients = _owner_and_recipients(path, row)

    assert owner == "commenter"
    assert "led-conductor" not in recipients


def test_a_first_comment_on_a_workspace_file_with_no_lead_leaves_the_commenter_the_owner(workspace):
    mk_session("commenter")
    path = workspace / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")

    row = _post(path, thread_id="commenter")
    owner, _recipients = _owner_and_recipients(path, row)

    assert owner == "commenter"


def test_a_first_comment_on_a_file_in_a_missing_agents_folder_leaves_the_commenter_the_owner(workspace):
    # The folder's agent has no thread row, so no default may be given: the file loads for nobody.
    mk_session("commenter")
    path = workspace / ".threads" / "gone-thread" / "context" / "NOTE.md"
    path.parent.mkdir(parents=True)
    path.write_text("# note\n")

    row = _post(path, thread_id="commenter")
    owner, _recipients = _owner_and_recipients(path, row)

    assert owner == "commenter"
    again = _post(path, thread_id="commenter", client_id="second-comment")

    assert again["id"] == "second-comment"


def test_a_persons_comment_on_the_file_leaves_its_default_owner(workspace):
    # A person's comment never registers a file: that route needs an artifact the person can access.
    # So the first comment here registers it, and the person's comment posts on that artifact.
    _project(workspace, "led", conductor="led-conductor")
    mk_session("commenter", project_id="led")
    path = workspace / "projects" / "led" / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")
    first = _post(path, thread_id="commenter")

    person = _post(path, thread_id=None, author_kind="user", artifact_id=first["artifact_id"],
                   client_id="person-comment")
    owner, _recipients = _owner_and_recipients(path, person)

    assert owner == "led-conductor"
