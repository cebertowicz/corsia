"""Nothing an agent wrote about a Local only correction leaves the server (``core.correction_points_private``)."""
from __future__ import annotations

import json

import pytest

from infra.database import get_db
from plans import service
from tests import correction_points_fixtures as seed
from tests.correction_points_fixtures import listed

SECRETS = {
    "sentence": "It used the private figure.", "title": "Private letter title", "path": "private-letter.md",
    "reason": "The private reason.", "task": "Private task title", "file": "private-instruction.md",
}
PRIVATE_KEYS = {"subject_key", "point", "points", "made_at", "agent_id", "agent_name", "private", "source"}


@pytest.fixture
def db(isolated_db, tmp_path, monkeypatch):
    seed.use_workspace(monkeypatch, tmp_path)
    connection = get_db()
    seed.add_project(connection, "home")
    seed.add_project(connection, "sealed", local_only=True)
    seed.add_thread(connection, "agent", project="home")
    seed.add_thread(connection, "switched", project="home", local_only=True)
    seed.add_thread(connection, "inside", project="sealed")
    seed.add_thread(connection, "moved-out", project="home", cut=0)
    try:
        yield connection
    finally:
        connection.close()


def _task(db, owner: str) -> str:
    plan = service.ensure_plan("thread", owner, db=db)
    return service.add_node(plan.id, kind="task", title=SECRETS["task"], acceptance_criteria="Done", db=db).id


def _seq(db, message: str) -> int:
    return db.execute("SELECT seq FROM messages WHERE id=?", (message,)).fetchone()["seq"]


def _sorted_twice(db, subject: str, task: str) -> None:
    seed.sort(db, subject, 1, went_wrong=SECRETS["sentence"], about=[{"task_id": task}])
    seed.sort(db, subject, 2, tier="not_correction")
    seed.close(db, subject, 1, outcome="dropped", reason=SECRETS["reason"],
               instruction_file=f"projects/sealed/{SECRETS['file']}")


def _assert_sealed(reply: dict, subject: str, thread: str, **source) -> None:
    text = json.dumps(reply)
    assert [name for name, secret in SECRETS.items() if secret in text] == []
    (item,) = reply["items"]
    assert item.keys() == PRIVATE_KEYS
    assert item["private"] is True and item["source"] == {"thread_id": thread, **source}
    assert (item["subject_key"], item["agent_id"]) == (subject, thread)


@pytest.mark.parametrize("thread", ["switched", "inside", "moved-out"])
def test_a_local_only_chat_shows_that_and_where_but_nothing_said(db, thread):
    subject = seed.message(db, "m1", thread)
    place = {"kind": "message", "message_id": "m1", "seq": _seq(db, "m1")}
    _assert_sealed(listed(db, "waiting"), subject, thread, **place)
    _sorted_twice(db, subject, _task(db, thread))

    for name in ("sorted", "set_aside"):
        reply = listed(db, name)
        _assert_sealed(reply, subject, thread, **place)
        assert reply["items"][0]["points"] == 2


def test_a_document_in_a_local_only_project_is_sealed_under_an_ordinary_agent(db, tmp_path):
    letter = seed.document(db, "agent", tmp_path / "projects" / "sealed" / SECRETS["path"], title=SECRETS["title"])
    subject = seed.doc_comment(db, "d1", "agent", letter)
    # Its external id is its path, so only the artifact's id and the comment's are given.
    place = {"kind": "doc_comment", "artifact_id": letter, "comment_id": "d1"}
    _assert_sealed(listed(db, "waiting"), subject, "agent", **place)
    _sorted_twice(db, subject, _task(db, "agent"))

    _assert_sealed(listed(db, "sorted"), subject, "agent", **place)


def test_a_comment_and_a_decision_answer_in_a_local_only_chat_give_ids_and_no_title(db):
    subject = seed.chat_comment(db, "c1", "switched")
    _assert_sealed(listed(db, "waiting"), subject, "switched", kind="chat_comment", message_id="sent-c1",
                   seq=_seq(db, "sent-c1"), comment_id="c1")
    seed.sort(db, subject)

    subject = seed.decision_answer(db, "choice", "switched")
    db.execute("UPDATE artifact_identities SET title=? WHERE id='identity-choice'", (SECRETS["title"],))
    _assert_sealed(listed(db, "waiting"), subject, "switched", kind="decision_answer",
                   artifact_id="identity-choice", external_id="choice")


def test_a_local_only_task_and_file_lose_their_names_in_an_ordinary_row(db):
    hidden, shown = _task(db, "inside"), "ordinary"
    subject = seed.message(db, "m1", "agent")
    seed.sort(db, subject, went_wrong="It took the older price.", about=[{"task_id": hidden, "step_id": hidden}, {"task_id": shown}])
    seed.close(db, subject, outcome="instruction", instruction_file=f"projects/sealed/{SECRETS['file']}")

    reply = listed(db, "sorted")
    assert [name for name, secret in SECRETS.items() if secret in json.dumps(reply)] == []
    (item,) = reply["items"]
    assert item["private"] is False and item["went_wrong"] == "It took the older price."
    assert item["about"] == [
        {"task_id": hidden, "title": None, "step_id": hidden, "step_title": None, "private": True},
        {"task_id": shown, "title": None, "step_id": None, "step_title": None, "private": False},
    ]
    assert item["instruction_file"] == {"path": None, "name": None, "private": True}


@pytest.mark.parametrize("folder,private", [("home", False), ("sealed", True)])
def test_a_file_that_became_a_looping_link_is_judged_by_the_folder_the_loop_is_in(db, tmp_path, folder, private):
    for name in ("home", "sealed"):
        (tmp_path / "projects" / name).mkdir(parents=True, exist_ok=True)
    loop = tmp_path / "projects" / folder / "loop.md"
    loop.symlink_to(loop)
    (tmp_path / "projects" / "home" / "notes.md").symlink_to(loop)
    subject = seed.message(db, "m1", "agent")
    seed.sort(db, subject)
    seed.close(db, subject, outcome="instruction", instruction_file="projects/home/notes.md")

    (item,) = listed(db, "sorted")["items"]
    assert item["instruction_file"]["private"] is private


@pytest.mark.parametrize("stored", ["reference", "older path"])
def test_a_local_only_projects_files_and_repository_are_private_with_its_folder_whole_or_a_link(db, tmp_path, stored):
    sealed, moved, repo = tmp_path / "projects" / "sealed", tmp_path / "moved", tmp_path / "outside" / "app"
    if stored == "older path":
        db.execute("UPDATE projects SET path=? WHERE id='sealed'", (str(sealed),))
    (repo / "docs").mkdir(parents=True)
    (sealed / "source").mkdir(parents=True)
    (sealed / "source" / "app").symlink_to(repo, target_is_directory=True)
    db.execute("INSERT INTO project_repo_policies (project_id,repo_name,repo_path) VALUES ('sealed','app',?)", (str(repo),))
    for name, path in {
        "document": sealed / SECRETS["path"], "repository": repo / "docs" / "plan.md",
        "repository by its link": sealed / "source" / "app" / "docs" / "notes.md",
        "other project": tmp_path / "projects" / "home" / "letter.md", "workspace": tmp_path / "shared" / "notes.md",
    }.items():
        seed.doc_comment(db, name, "agent", seed.document(db, "agent", path))
    subject = seed.message(db, "m1", "agent")
    seed.sort(db, subject)
    seed.close(db, subject, outcome="instruction", instruction_file=f"projects/sealed/{SECRETS['file']}")
    expected = {"document": True, "repository": True, "repository by its link": True,
                "other project": False, "workspace": False, "instruction file": True}

    def private() -> dict[str, bool]:
        (item,) = listed(db, "sorted")["items"]
        return {row["source"]["comment_id"]: row["private"] for row in listed(db, "waiting")["items"]} | {
            "instruction file": item["instruction_file"]["private"]}

    assert private() == expected
    sealed.rename(moved)
    sealed.symlink_to(moved, target_is_directory=True)
    assert private() == expected


def test_a_link_from_another_project_into_a_local_only_projects_repository_is_followed(db, tmp_path):
    """Only the project fence knows an attached repository, and it is asked about the path as it resolves."""
    from core.correction_points_private import LocalOnly

    home, repo = tmp_path / "projects" / "home", tmp_path / "outside" / "app"
    for folder in (home, tmp_path / "projects" / "sealed", repo / "docs"):
        folder.mkdir(parents=True)
    db.execute("INSERT INTO project_repo_policies (project_id,repo_name,repo_path) VALUES ('sealed','app',?)", (str(repo),))
    (home / "shelf").symlink_to(repo, target_is_directory=True)
    (home / "plan.md").symlink_to(repo / "docs" / "plan.md")

    private = LocalOnly(db)
    assert {path: private.file(f"projects/home/{path}") for path in (
        "shelf/docs/plan.md", "shelf/docs/other.md", "plan.md", "letter.md", "shelf/..")} == {
        "shelf/docs/plan.md": True, "shelf/docs/other.md": True, "plan.md": True, "letter.md": False, "shelf/..": False}


def test_a_path_is_tidied_before_it_is_resolved(db, tmp_path):
    from core.correction_points_private import LocalOnly

    for name in ("home", "sealed"):
        (tmp_path / "projects" / name).mkdir(parents=True)
    loop = tmp_path / "projects" / "sealed" / "loop.md"
    loop.symlink_to(loop)
    (tmp_path / "projects" / "home" / "notes.md").symlink_to(loop)
    assert LocalOnly(db).file("projects/home/notes.md//x.md")


def test_a_path_that_goes_up_from_a_looping_link_is_still_followed_through_the_next_link(db, tmp_path):
    from core.correction_points_private import LocalOnly

    home, sealed = tmp_path / "projects" / "home", tmp_path / "projects" / "sealed"
    home.mkdir(parents=True)
    sealed.mkdir()
    (home / "loop").symlink_to(home / "loop")
    (home / "shelf").symlink_to(sealed, target_is_directory=True)
    assert LocalOnly(db).file("projects/home/loop/../shelf/letter.md")
    assert not LocalOnly(db).file("projects/home/loop/../letter.md")


def test_a_plain_path_is_followed_through_a_link_whose_own_target_goes_up(db, tmp_path):
    from core.correction_points_private import LocalOnly

    home, sealed = tmp_path / "projects" / "home", tmp_path / "projects" / "sealed"
    home.mkdir(parents=True)
    sealed.mkdir()
    (home / "loop").symlink_to(home / "loop")
    (home / "shelf").symlink_to(sealed, target_is_directory=True)
    (home / "letter.md").symlink_to("loop/../shelf/letter.md")
    assert LocalOnly(db).file("projects/home/letter.md")


def test_a_folder_that_moves_into_a_local_only_project_during_a_reply_is_followed_for_the_next_file(db, tmp_path):
    from core.correction_points_private import LocalOnly

    shelf, sealed = tmp_path / "projects" / "home" / "shelf", tmp_path / "projects" / "sealed"
    shelf.mkdir(parents=True)
    sealed.mkdir()
    private = LocalOnly(db)
    assert not private.file("projects/home/shelf/first.md")
    shelf.rename(sealed / "shelf")
    shelf.symlink_to(sealed / "shelf", target_is_directory=True)
    assert private.file("projects/home/shelf/second.md")


def test_the_same_document_is_shown_once_its_project_allows_cloud_models(db, tmp_path):
    letter = seed.document(db, "agent", tmp_path / "projects" / "sealed" / SECRETS["path"], title=SECRETS["title"])
    seed.doc_comment(db, "d1", "agent", letter)
    db.execute("UPDATE project_inference_policies SET cloud_models_off=0")

    (item,) = listed(db, "waiting")["items"]
    assert item["private"] is False and item["source"]["title"] == SECRETS["title"]


@pytest.mark.parametrize("thread", ["switched", "inside", "moved-out"])
def test_a_local_only_chat_keeps_its_own_name_out_and_a_standing_agent_keeps_its_role_name(db, thread):
    seed.message(db, "m1", thread)
    (item,) = listed(db, "waiting")["items"]
    assert (item["private"], item["agent_name"]) == (True, f"{thread} title")

    # An ordinary chat is named by its own model from what was said in it.
    db.execute("UPDATE threads SET agent_enabled=0 WHERE id=?", (thread,))
    reply = listed(db, "waiting")
    assert reply["items"][0]["agent_name"] is None and f"{thread} title" not in json.dumps(reply)


def test_an_ordinary_chat_outside_local_only_work_is_named(db):
    db.execute("UPDATE threads SET agent_enabled=0 WHERE id='agent'")
    seed.message(db, "m1", "agent")
    (item,) = listed(db, "waiting")["items"]
    assert (item["private"], item["agent_name"]) == (False, "agent title")


def test_the_projects_are_read_and_resolved_once_however_many_files_a_page_names(db, tmp_path, monkeypatch):
    from tools import project_fence

    resolved: list = []
    real = project_fence.canonical
    monkeypatch.setattr(project_fence, "canonical", lambda path: resolved.append(path) or real(path))
    (tmp_path / "projects" / "sealed").mkdir(parents=True)

    def project_reads(names: range) -> tuple[int, int]:
        resolved.clear()
        for number in names:
            letter = seed.document(db, "agent", tmp_path / "projects" / "home" / f"letter-{number}.md")
            seed.doc_comment(db, f"d{number}", "agent", letter)
        statements: list[str] = []
        db.set_trace_callback(statements.append)
        try:
            assert len(listed(db, "waiting")["items"]) == names.stop
        finally:
            db.set_trace_callback(None)
        return sum("FROM projects" in statement and "WHERE" not in statement for statement in statements), len(resolved)

    one_file, more_files = project_reads(range(1)), project_reads(range(1, 6))
    assert one_file == more_files
    # The projects once for the project fence and once for the stored folders; the sealed folder was resolved.
    assert one_file[0] == 2 and one_file[1] > 0
