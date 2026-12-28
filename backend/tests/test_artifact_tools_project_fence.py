"""The artifact and document tools name files under the same project check as the file tools.

Real tools, a real registry and the real check in a fresh workspace with two projects: nothing in
``registry``, ``tools`` or the check is stubbed.
"""
from __future__ import annotations

import json

import pytest

from doceditor import live_runtime, review_requests as reviews
from infra.database import get_db
from registry.file_identity import external_identity_for_path
from registry.shared_principals import is_shared_document_path, shared_roots
from tests.event_routing_helpers import mk_thread
from tests.test_instruction_owners import _project, workspace  # noqa: F401 - setup helper and fixture
from tools.artifacts import ArtifactRegisterTool, ArtifactRelocateTool
from tools.document_feedback import DocFeedbackSendTool
from tools.document_open import DocumentOpenTool
from tools.document_reviews import DocReviewRequestTool, create_request
from tools.documents import DocCommentCreateTool, DocCommentsListTool

TEXT = "# Notes\n\nThe first line. The second line.\n"
REFUSED = "is in project `beta`, outside your scope. Host access doesn't open it. Ask the CORSIA agent."


@pytest.fixture
def two_projects(workspace, monkeypatch):  # noqa: F811 - the imported fixture
    """``alpha-agent`` and ``beta-agent``, each in its own project, and files of three kinds in each."""
    # An earlier test's app leaves its live documents behind, on a loop these tests don't run.
    monkeypatch.setattr(live_runtime, "_manager", None)
    for slug in ("alpha", "beta"):
        _project(workspace, slug, conductor=f"{slug}-lead")
        mk_thread(f"{slug}-agent", project_id=slug)
        for name in ("shared/doc.md", "working/notes.md"):
            path = workspace / "projects" / slug / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(TEXT)
    (workspace / "shared").mkdir(exist_ok=True)
    (workspace / "shared" / "team.md").write_text(TEXT)
    return workspace


def _file(root, slug, name):
    return root / "projects" / slug / name


def _registered(path):
    db = get_db()
    try:
        return [dict(row) for row in db.execute(
            "SELECT id, path FROM artifact_identities WHERE path = ?", (str(path),))]
    finally:
        db.close()


async def _register(root, thread_id, **kwargs):
    return await ArtifactRegisterTool(root).execute(description="Notes", _thread_id=thread_id, **kwargs)


async def _comment(root, thread_id, **kwargs):
    return await DocCommentCreateTool(root).execute(
        quote="The first line.", body="Looks right.", _thread_id=thread_id, **kwargs)


async def _reply(root, thread_id, parent_id):
    """Reply in a thread, tagging nobody, and return the reply's id."""
    return json.loads(await DocCommentCreateTool(root).execute(
        parent_id=parent_id, body="Noted.", _thread_id=thread_id))["comment"]["id"]


async def _list(root, thread_id, **kwargs):
    return await DocCommentsListTool(root).execute(_thread_id=thread_id, **kwargs)


async def _send(root, thread_id, **kwargs):
    return await DocFeedbackSendTool(root).execute(_thread_id=thread_id, **kwargs)


def _refused(target):
    """The refusal names what the caller gave, an id or a path, and nothing else about the file."""
    (named,) = target.values()
    return f"Error: `{named}` {REFUSED}"


def _write(sql, *params):
    db = get_db()
    try:
        db.execute(sql, params)
        db.commit()
    finally:
        db.close()


def _reviewers(*thread_ids):
    """Make these threads agents that can be asked for a review."""
    db = get_db()
    try:
        for thread_id in thread_ids:
            db.execute("UPDATE threads SET agent_enabled=1, agent_responsibility='Reviews' WHERE id=?", (thread_id,))
        db.commit()
    finally:
        db.close()


def _review_requests():
    db = get_db()
    try:
        return db.execute("SELECT COUNT(*) FROM doc_review_requests").fetchone()[0]
    finally:
        db.close()


@pytest.fixture
def no_review_run(monkeypatch):
    """Store the request without starting the reviewer's model run."""
    from tools import document_reviews

    monkeypatch.setattr(document_reviews, "_start_after_commit", lambda request_id: None)


async def _owned(root, thread_id, path):
    return json.loads(await _register(root, thread_id, path=str(path)))["artifact"]["id"]


# --- a file in another project -------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["working/notes.md", "shared/doc.md"])
async def test_registering_a_file_by_path_is_refused_and_leaves_no_record(two_projects, name):
    path = _file(two_projects, "beta", name)

    result = await _register(two_projects, "alpha-agent", path=str(path))

    assert result == f"Error: `{path}` {REFUSED}"
    assert _registered(path) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", [
    lambda path: external_identity_for_path(str(path), "workspace"),
    str,
], ids=["workspace-reference", "absolute-path"])
async def test_registering_a_file_by_its_identity_instead_of_its_path_is_refused(two_projects, identity):
    path = _file(two_projects, "beta", "working/notes.md")

    result = await _register(
        two_projects, "alpha-agent", integration="workspace", type="document", external_id=identity(path))

    assert result == f"Error: `{path}` {REFUSED}"


@pytest.mark.asyncio
async def test_an_identity_that_names_no_file_here_is_not_a_project_refusal(two_projects):
    result = json.loads(await _register(
        two_projects, "alpha-agent", integration="workspace", type="document", external_id="workspace:///x"))

    assert result["ok"] is True


@pytest.mark.asyncio
async def test_registering_for_a_thread_inside_the_other_project_is_refused(two_projects):
    path = _file(two_projects, "beta", "working/notes.md")

    result = await _register(two_projects, "alpha-agent", path=str(path), parent_thread_id="beta-agent")

    assert result == f"Error: `{path}` {REFUSED}"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["working/notes.md", "shared/doc.md"])
async def test_commenting_by_path_on_an_unregistered_file_is_refused_without_its_text(two_projects, name):
    path = _file(two_projects, "beta", name)

    result = await _comment(two_projects, "alpha-agent", doc_path=str(path))

    assert result == f"Error: `{path}` {REFUSED}"
    assert _registered(path) == []


@pytest.mark.asyncio
async def test_a_registered_file_that_is_not_a_shared_document_is_refused_by_path_and_by_id(two_projects):
    path = _file(two_projects, "beta", "working/notes.md")
    artifact_id = await _owned(two_projects, "beta-agent", path)

    for target in ({"doc_path": str(path)}, {"artifact_id": artifact_id}):
        assert await _comment(two_projects, "alpha-agent", **target) == _refused(target)
        assert await _list(two_projects, "alpha-agent", **target) == _refused(target)
        assert await _send(two_projects, "alpha-agent", **target) == _refused(target)
    for target in ({"path": str(path)}, {"artifact_id": artifact_id}):
        opened = json.loads(await DocumentOpenTool(two_projects).execute(_thread_id="alpha-agent", **target))
        assert opened == {
            "outcome": "refused", "reason": "no_access", "message": _refused(target).removeprefix("Error: ")}


@pytest.mark.asyncio
async def test_an_agent_cannot_ask_for_a_review_of_the_other_projects_file(two_projects, no_review_run):
    path = _file(two_projects, "beta", "working/notes.md")
    artifact_id = await _owned(two_projects, "beta-agent", path)
    mk_thread("alpha-reviewer", project_id="alpha")
    _reviewers("alpha-agent", "alpha-reviewer")

    for target in ({"doc_path": str(path)}, {"artifact_id": artifact_id}):
        result = await DocReviewRequestTool(two_projects).execute(
            reviewer="alpha-reviewer", client_id="key", _thread_id="alpha-agent", **target)
        assert result == _refused(target)
    assert _review_requests() == 0


@pytest.mark.asyncio
async def test_a_file_cannot_be_moved_into_or_out_of_the_other_project(two_projects):
    mine = _file(two_projects, "alpha", "working/notes.md")
    theirs = _file(two_projects, "beta", "working/notes.md")
    artifact_id = await _owned(two_projects, "alpha-agent", mine)
    into = theirs.with_name("moved.md")

    result = await ArtifactRelocateTool(two_projects).execute(
        artifact_id=artifact_id, target_path=str(into), _thread_id="alpha-agent")

    assert result == f"Error: `{into}` {REFUSED}"
    assert mine.exists() and not into.exists()

    # The agent registered this one while it was in that project, and has since moved to another.
    theirs_id = await _owned(two_projects, "beta-agent", theirs)
    db = get_db()
    try:
        db.execute("UPDATE threads SET project_id = 'alpha' WHERE id = 'beta-agent'")
        db.commit()
    finally:
        db.close()

    result = await ArtifactRelocateTool(two_projects).execute(
        artifact_id=theirs_id, target_path=str(mine.with_name("taken.md")), _thread_id="beta-agent")

    assert result == f"Error: `{theirs_id}` {REFUSED}"
    assert theirs.exists()


# --- what stays allowed --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_agent_registers_comments_on_and_moves_files_in_its_own_project(two_projects):
    path = _file(two_projects, "alpha", "working/notes.md")

    commented = json.loads(await _comment(two_projects, "alpha-agent", doc_path=str(path)))
    artifact_id = await _owned(two_projects, "alpha-agent", path)
    target = path.with_name("moved.md")
    moved = json.loads(await ArtifactRelocateTool(two_projects).execute(
        artifact_id=artifact_id, target_path=str(target), _thread_id="alpha-agent"))

    assert commented["comment"]["anchor_text"] == "The first line."
    assert moved["artifact"]["id"] == artifact_id
    assert target.exists() and not path.exists()


@pytest.mark.asyncio
async def test_a_project_agent_still_comments_on_a_workspace_shared_document(two_projects):
    path = two_projects / "shared" / "team.md"

    commented = json.loads(await _comment(two_projects, "alpha-agent", doc_path=str(path)))

    assert commented["comment"]["anchor_text"] == "The first line."


@pytest.mark.asyncio
async def test_a_registered_shared_document_is_closed_to_another_projects_agent(two_projects):
    path = _file(two_projects, "beta", "shared/doc.md")
    artifact_id = await _owned(two_projects, "beta-agent", path)
    before = _comments_and_tags()

    for target in ({"doc_path": str(path)}, {"artifact_id": artifact_id}):
        assert await _comment(two_projects, "alpha-agent", **target) == _refused(target)
        assert await _list(two_projects, "alpha-agent", **target) == _refused(target)
    assert _comments_and_tags() == before
    mk_thread("beta-peer", project_id="beta")
    assert json.loads(await _comment(two_projects, "beta-peer", artifact_id=artifact_id))


@pytest.mark.asyncio
async def test_the_person_asks_from_any_project_and_the_reviewer_can_comment_until_it_ends(two_projects, no_review_run):
    path = _file(two_projects, "beta", "working/notes.md")
    artifact_id = await _owned(two_projects, "beta-agent", path)
    _reviewers("alpha-agent")
    mk_thread("alpha-chat", project_id="alpha")
    person = reviews.ReviewActor("user", "user-1", "alpha-chat", "user-1", "The person")

    request, _woken = create_request(
        person, reviewer="alpha-agent", note=None, client_id="key", artifact_id=artifact_id)
    commented = json.loads(await _comment(two_projects, "alpha-agent", artifact_id=artifact_id))
    another_agent = await _comment(two_projects, "alpha-chat", artifact_id=artifact_id)
    db = get_db()
    try:
        db.execute("UPDATE doc_review_requests SET state='submitted' WHERE id=?", (request["id"],))
        db.commit()
    finally:
        db.close()
    afterwards = await _comment(two_projects, "alpha-agent", artifact_id=artifact_id)

    assert commented["comment"]["artifact_id"] == artifact_id
    assert another_agent == afterwards == f"Error: `{artifact_id}` {REFUSED}"


@pytest.mark.asyncio
async def test_a_reviewer_can_retry_undelivered_feedback_after_its_review_ended(two_projects, no_review_run):
    path = _file(two_projects, "beta", "working/notes.md")
    artifact_id = await _owned(two_projects, "beta-agent", path)
    _reviewers("alpha-agent")
    mk_thread("alpha-chat", project_id="alpha")
    person = reviews.ReviewActor("user", "user-1", "alpha-chat", "user-1", "The person")
    request, _woken = create_request(
        person, reviewer="alpha-agent", note=None, client_id="key", artifact_id=artifact_id)
    json.loads(await _comment(two_projects, "alpha-agent", artifact_id=artifact_id))
    _write("UPDATE doc_feedback_batches SET state='undelivered', undelivered_reason='no_owner' WHERE author_id=?",
           "alpha-agent")
    _write("UPDATE doc_review_requests SET state='submitted' WHERE id=?", request["id"])

    for target in ({"doc_path": str(path)}, {"artifact_id": artifact_id}):
        assert await _comment(two_projects, "alpha-agent", **target) == _refused(target)
        assert await _list(two_projects, "alpha-agent", **target) == _refused(target)
        assert await _send(two_projects, "alpha-chat", **target) == _refused(target)
    sent = json.loads(await _send(two_projects, "alpha-agent", artifact_id=artifact_id))
    assert sent["artifact_id"] == artifact_id

    _write("UPDATE doc_feedback_batches SET state='delivered' WHERE author_id=?", "alpha-agent")
    assert await _send(two_projects, "alpha-agent", artifact_id=artifact_id) == _refused({"id": artifact_id})


@pytest.mark.asyncio
async def test_a_tagged_agent_reads_the_one_thread_it_was_tagged_on(two_projects):
    path = _file(two_projects, "beta", "working/notes.md")
    artifact_id = await _owned(two_projects, "beta-agent", path)
    tagged, other = [
        json.loads(await _comment(two_projects, "beta-agent", artifact_id=artifact_id))["comment"]["id"]
        for _ in range(2)
    ]
    _write("INSERT INTO doc_comment_tags(comment_id,agent_id,agent_name) VALUES (?,'alpha-agent','Alpha')", tagged)
    mk_thread("alpha-chat", project_id="alpha")
    refused = f"Error: `{artifact_id}` {REFUSED}"

    read = json.loads(await _list(two_projects, "alpha-agent", artifact_id=artifact_id, comment_id=tagged))

    assert [comment["id"] for comment in read["comments"]] == [tagged]
    assert await _list(two_projects, "alpha-agent", artifact_id=artifact_id) == refused
    assert await _list(two_projects, "alpha-agent", artifact_id=artifact_id, comment_id=other) == refused
    assert await _list(two_projects, "alpha-chat", artifact_id=artifact_id, comment_id=tagged) == refused
    assert await _comment(two_projects, "alpha-agent", artifact_id=artifact_id) == refused


@pytest.mark.asyncio
async def test_a_tagged_agent_reads_the_thread_by_the_id_of_a_later_reply(two_projects):
    path = _file(two_projects, "beta", "working/notes.md")
    artifact_id = await _owned(two_projects, "beta-agent", path)
    other_id = await _owned(two_projects, "beta-agent", _file(two_projects, "beta", "shared/doc.md"))
    first = json.loads(await _comment(two_projects, "beta-agent", artifact_id=artifact_id))["comment"]["id"]
    reply = await _reply(two_projects, "beta-agent", first)
    _write("INSERT INTO doc_comment_tags(comment_id,agent_id,agent_name) VALUES (?,'alpha-agent','Alpha')", first)
    elsewhere = json.loads(await _comment(two_projects, "beta-agent", artifact_id=other_id))["comment"]["id"]
    refused = f"Error: `{artifact_id}` {REFUSED}"

    read = json.loads(await _list(two_projects, "alpha-agent", artifact_id=artifact_id, comment_id=reply))

    assert [comment["id"] for comment in read["comments"]] == [first]
    for unknown in (elsewhere, "no-such-comment"):
        assert await _list(two_projects, "alpha-agent", artifact_id=artifact_id, comment_id=unknown) == refused


@pytest.mark.asyncio
async def test_a_reviewer_still_reads_a_thread_it_started_after_its_review_ended(two_projects, no_review_run):
    path = _file(two_projects, "beta", "working/notes.md")
    artifact_id = await _owned(two_projects, "beta-agent", path)
    _reviewers("alpha-agent")
    mk_thread("alpha-chat", project_id="alpha")
    person = reviews.ReviewActor("user", "user-1", "alpha-chat", "user-1", "The person")
    request, _woken = create_request(
        person, reviewer="alpha-agent", note=None, client_id="key", artifact_id=artifact_id)
    own = json.loads(await _comment(two_projects, "alpha-agent", artifact_id=artifact_id))["comment"]["id"]
    owners = json.loads(await _comment(two_projects, "beta-agent", artifact_id=artifact_id))["comment"]["id"]
    answer = await _reply(two_projects, "beta-agent", own)
    await _reply(two_projects, "alpha-agent", owners)
    _write("UPDATE doc_review_requests SET state='submitted' WHERE id=?", request["id"])
    refused = f"Error: `{artifact_id}` {REFUSED}"

    for comment_id in (own, answer):
        read = json.loads(await _list(two_projects, "alpha-agent", artifact_id=artifact_id, comment_id=comment_id))
        assert [comment["id"] for comment in read["comments"]] == [own]
    # A reply in someone else's thread doesn't open that thread, and nothing opens the whole document.
    assert await _list(two_projects, "alpha-agent", artifact_id=artifact_id, comment_id=owners) == refused
    assert await _list(two_projects, "alpha-agent", artifact_id=artifact_id) == refused
    assert await _list(two_projects, "alpha-chat", artifact_id=artifact_id, comment_id=own) == refused


def _comments_and_tags():
    db = get_db()
    try:
        return [db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("doc_comments", "doc_comment_tags")]
    finally:
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("local_only", [False, True])
async def test_a_reply_from_another_project_is_refused_and_tags_nobody(two_projects, local_only):
    path = _file(two_projects, "beta", "working/notes.md")
    artifact_id = await _owned(two_projects, "beta-agent", path)
    first = json.loads(await _comment(two_projects, "beta-agent", artifact_id=artifact_id))["comment"]["id"]
    later = await _reply(two_projects, "beta-agent", first)
    mk_thread("alpha-peer", project_id="alpha")
    _reviewers("alpha-agent", "alpha-peer")
    if local_only:
        _write("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES (?,1)", "beta")
    before = _comments_and_tags()

    for parent_id in (first, later):
        for tags in ([], ["alpha-peer"]):
            result = await DocCommentCreateTool(two_projects).execute(
                parent_id=parent_id, body="Noted.", tagged_agent_ids=tags, _thread_id="alpha-agent")
            assert result.startswith(f"Error: `{parent_id}` is in")

    assert _comments_and_tags() == before


@pytest.mark.asyncio
async def test_an_agent_answers_the_thread_it_was_tagged_in_and_no_other(two_projects):
    path = _file(two_projects, "beta", "working/notes.md")
    artifact_id = await _owned(two_projects, "beta-agent", path)
    tagged, other = [
        json.loads(await _comment(two_projects, "beta-agent", artifact_id=artifact_id))["comment"]["id"]
        for _ in range(2)
    ]
    _write("INSERT INTO doc_comment_tags(comment_id,agent_id,agent_name) VALUES (?,'alpha-agent','Alpha')", tagged)

    assert await _reply(two_projects, "alpha-agent", tagged)
    refused = await DocCommentCreateTool(two_projects).execute(
        parent_id=other, body="Noted.", _thread_id="alpha-agent")
    assert refused == f"Error: `{other}` {REFUSED}"


@pytest.mark.asyncio
async def test_an_owner_that_changed_project_still_answers_a_comment_it_was_sent(two_projects):
    path = _file(two_projects, "beta", "working/notes.md")
    artifact_id = await _owned(two_projects, "beta-agent", path)
    mk_thread("beta-peer", project_id="beta")
    sent, unsent = [
        json.loads(await _comment(two_projects, "beta-peer", artifact_id=artifact_id))["comment"]["id"]
        for _ in range(2)
    ]
    _write("DELETE FROM doc_feedback_batch_items WHERE comment_id=?", unsent)
    _write("UPDATE threads SET project_id='alpha' WHERE id='beta-agent'")

    async def answer(parent_id):
        return await DocCommentCreateTool(two_projects).execute(
            parent_id=parent_id, body="Noted.", _thread_id="beta-agent")

    # Written but not yet delivered: the agent hasn't been sent it.
    assert await answer(sent) == f"Error: `{sent}` {REFUSED}"
    _write("UPDATE doc_feedback_batches SET state='delivered' WHERE recipient_id='beta-agent'")

    assert json.loads(await answer(sent))["comment"]["parent_id"] == sent
    assert await answer(unsent) == f"Error: `{unsent}` {REFUSED}"


@pytest.mark.asyncio
async def test_a_local_only_projects_shared_document_is_closed_to_other_projects(two_projects):
    path = _file(two_projects, "beta", "shared/doc.md")
    artifact_id = await _owned(two_projects, "beta-agent", path)
    comment_id = json.loads(await _comment(two_projects, "beta-agent", artifact_id=artifact_id))["comment"]["id"]
    _write("INSERT INTO doc_comment_tags(comment_id,agent_id,agent_name) VALUES (?,'alpha-agent','Alpha')", comment_id)
    _write("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES (?,1)", "beta")

    for target in ({"doc_path": str(path)}, {"artifact_id": artifact_id}):
        for result in (
            await _comment(two_projects, "alpha-agent", **target),
            await _list(two_projects, "alpha-agent", **target),
            await _list(two_projects, "alpha-agent", comment_id=comment_id, **target),
        ):
            assert result.startswith(_refused(target).split(" is in")[0] + " is in")
            assert "Local" in result and "The first line." not in result


def test_the_shared_roots_take_one_read_however_many_projects_there_are(two_projects):
    db = get_db()
    statements = []
    try:
        db.set_trace_callback(statements.append)
        roots = shared_roots(workspace=two_projects, db=db)
    finally:
        db.set_trace_callback(None)
        db.close()

    assert {two_projects.resolve() / "projects" / slug / "shared" for slug in ("alpha", "beta")} <= set(roots)
    assert len(statements) == 1


@pytest.mark.parametrize("fault", ["folder is a link", "reference leaves projects/"])
def test_a_project_whose_folder_does_not_resolve_leaves_the_other_shared_roots(two_projects, fault):
    """Its own shared folder is left out; the workspace's and the other project's are still there."""
    alpha = two_projects / "projects" / "alpha"
    if fault == "folder is a link":
        alpha.rename(two_projects / "moved")
        alpha.symlink_to(two_projects / "moved", target_is_directory=True)
    else:
        _write("UPDATE projects SET path = replace(path, 'projects/', 'elsewhere/') WHERE id = 'alpha'")

    db = get_db()
    try:
        roots = shared_roots(workspace=two_projects, db=db)
        placed = [
            is_shared_document_path(_file(two_projects, slug, "shared/doc.md"), workspace=two_projects, db=db)
            for slug in ("alpha", "beta")
        ]
    finally:
        db.close()

    assert roots == [two_projects / "shared", two_projects / "projects" / "beta" / "shared"]
    assert placed == [False, True]


@pytest.mark.asyncio
async def test_an_external_link_is_registered_without_a_file_check(two_projects):
    result = json.loads(await _register(
        two_projects, "alpha-agent", integration="web", type="link", external_id="https://example.com/a"))

    assert result["ok"] is True
