"""The one file a workflow or lesson ending opens, or none (``core.correction_ending_files``)."""
from __future__ import annotations

from pathlib import Path

import pytest

from api.measurement_corrected_mistakes import list_with_openings
from core.correction_points import correction_list
from core.lesson_files import render_capture, render_trial, superseded_capture
from core.lesson_trials import Trial, capture_hash
from core.measurement_scope import validate_scope
from infra.database import get_db
from tests import correction_points_fixtures as seed
from tests.correction_points_fixtures import PERSON
from tests.plan_writer_authorizer import raw_plan_seed
from tests.skill_sidecar_helpers import POINTER

LESSON = "5b1c1f0e-7c55-4b0e-9a53-0f4c2a6d9e11"
VERSION = "0a1b2c3d4e5f60718293a4b5c6d7e8f901234567"
TRIAL = Trial(kind="hypothesis", review_after="2099-01-01")
SAID = [{"kind": "message", "reference": "m1"}]
CAPTURE = render_capture(
    capture_id=LESSON, capture_hash=capture_hash("Read the newest list.", TRIAL), owner="agent", reason="no-selective-trigger",
    name=None, description=None, text="Read the newest list.", trial=TRIAL, source_refs=SAID)


@pytest.fixture
def db(isolated_db, tmp_path, monkeypatch):
    seed.use_workspace(monkeypatch, tmp_path)
    connection = get_db()
    for project in ("home", "away", "sealed"):
        (tmp_path / "projects" / project).mkdir(parents=True)
        seed.add_project(connection, project, local_only=project == "sealed")
    seed.add_thread(connection, "agent", project="home")
    seed.add_thread(connection, "other", project="home")
    seed.add_thread(connection, "inside", project="sealed")
    try:
        yield connection
    finally:
        connection.close()


def _workflow(root: Path, name: str) -> Path:
    folder = root / "skills" / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Use when sending a letter.\n{POINTER}---\n# Letters\n")
    (folder / "corsia.yaml").write_text("workflow:\n  steps:\n    - {id: write, title: Write it, check: It is written}\n")
    return folder / "SKILL.md"


def _lesson(root: Path, name: str = "check-the-price", *, lesson: str = LESSON) -> Path:
    path = root / "skills" / name / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(render_trial(
        lesson_id=lesson, owner="agent", name=name, description="Use when quoting a price.", text="Read the newest list.",
        trial=TRIAL, source_refs=SAID))
    return path


def _ran(db, workflow: str, version: str = VERSION, *, owner: str = "agent") -> None:
    name = f"run-{workflow}-{owner}"
    with raw_plan_seed(db):
        db.execute("INSERT OR IGNORE INTO plans (id,owner_kind,owner_id,created_at,updated_at) VALUES (?,'thread',?,?,?)",
                   (f"plan-{owner}", owner, seed.AT, seed.AT))
        db.execute("INSERT INTO plan_nodes (id,commitment_id,plan_id,order_key,kind,title,acceptance_criteria,state,created_at,updated_at,"
                   "workflow_ref,workflow_version) VALUES (?,?,?,1,'phase','Send it','Sent','pending',?,?,?,?)",
                   (name, name, f"plan-{owner}", seed.AT, seed.AT, workflow, version))


def _ending(db, *, thread: str = "agent", **ending) -> dict:
    subject = seed.message(db, f"m-{thread}", thread)
    seed.sort(db, subject)
    seed.close(db, subject, **ending)
    (item,) = list_with_openings(db, PERSON, validate_scope(db, PERSON, "all", None), correction_list, "sorted", limit=200, offset=0)["items"]
    return item


def _opens(path: str, *, outside: bool = False) -> dict:
    return {"path": path, "name": "SKILL.md", "private": False, "outside_project": outside}


# A workspace workflow is one every project may open.
@pytest.mark.parametrize("root", ["projects/home", "projects/home/.threads/agent", "."])
def test_a_workflow_version_opens_the_workflow_its_agent_uses(db, tmp_path, root):
    path = _workflow(tmp_path / root, "send-letters")
    _ran(db, "send-letters")
    assert _ending(db, outcome="workflow", workflow_version=VERSION)["ending_file"] == _opens(path.relative_to(tmp_path).as_posix())


def test_a_file_kept_in_another_project_says_it_is_outside(db, tmp_path):
    kept = _lesson(tmp_path / "projects" / "away")
    link = tmp_path / "projects" / "home" / "skills" / "check-the-price"
    link.parent.mkdir(parents=True)
    link.symlink_to(kept.parent, target_is_directory=True)
    found = _ending(db, outcome="lesson", lesson_id=LESSON)["ending_file"]
    assert (found["private"], found["outside_project"]) == (False, True)


def test_a_workflow_version_that_names_no_one_workflow_opens_nothing(db, tmp_path):
    for name in ("send-letters", "send-invoices"):
        _workflow(tmp_path / "projects" / "home", name)
        _ran(db, name)
    assert _ending(db, outcome="workflow", workflow_version=VERSION)["ending_file"] is None
    db.execute("UPDATE outcome_events SET attributes=json_set(attributes,'$.workflow_version','never-run') WHERE event_name=?", (seed.OUTCOME_EVENT,))
    (item,) = seed.listed(db, "sorted")["items"]
    assert item["ending_file"] is None


def test_a_workflow_its_agent_does_not_have_opens_nothing(db, tmp_path):
    _workflow(tmp_path / "projects" / "home" / ".threads" / "other", "send-letters")
    _ran(db, "send-letters", owner="other")
    assert _ending(db, outcome="workflow", workflow_version=VERSION)["ending_file"] is None


@pytest.mark.parametrize("root", ["projects/home/.threads/agent", "projects/home"])
def test_a_lesson_opens_the_file_that_holds_it(db, tmp_path, root):
    path = _lesson(tmp_path / root)
    _lesson(tmp_path / root, "another", lesson="7f000000-0000-4000-8000-000000000000")
    assert _ending(db, outcome="lesson", lesson_id=LESSON)["ending_file"] == _opens(path.relative_to(tmp_path).as_posix())


def test_a_lesson_in_two_files_or_none_opens_nothing(db, tmp_path):
    assert _ending(db, outcome="lesson", lesson_id=LESSON)["ending_file"] is None
    _lesson(tmp_path / "projects" / "home" / ".threads" / "agent")
    _lesson(tmp_path / "projects" / "home", "check-the-price-again")
    (item,) = seed.listed(db, "sorted")["items"]
    assert item["ending_file"] is None


def test_a_capture_opens_until_it_becomes_a_trial(db, tmp_path):
    tray = tmp_path / "projects" / "home" / ".threads" / "agent"
    capture = tray / "context" / "captures" / "price.md"
    capture.parent.mkdir(parents=True)
    capture.write_text(CAPTURE)
    assert _ending(db, outcome="lesson", lesson_id=LESSON)["ending_file"]["path"].endswith("captures/price.md")

    capture.write_text(superseded_capture(CAPTURE, LESSON))
    trial = _lesson(tray)
    (item,) = seed.listed(db, "sorted")["items"]
    assert item["ending_file"]["path"] == trial.relative_to(tmp_path).as_posix()


def test_an_ending_that_names_no_file_has_none(db, tmp_path):
    _lesson(tmp_path / "projects" / "home")
    assert _ending(db, outcome="fixed", lesson_id=LESSON)["ending_file"] is None


def test_a_file_in_local_only_work_is_withheld(db, tmp_path):
    kept = _lesson(tmp_path / "projects" / "sealed")
    link = tmp_path / "projects" / "home" / "skills" / "check-the-price"
    link.parent.mkdir(parents=True)
    link.symlink_to(kept.parent, target_is_directory=True)
    assert _ending(db, outcome="lesson", lesson_id=LESSON)["ending_file"] == {"path": None, "name": None, "private": True}


def test_a_row_in_local_only_work_does_not_say_it_has_one(db, tmp_path):
    _lesson(tmp_path / "projects" / "sealed")
    item = _ending(db, thread="inside", outcome="lesson", lesson_id=LESSON)
    assert item["private"] is True and "ending_file" not in item


def test_each_folder_is_read_once_for_a_page(db, tmp_path, monkeypatch):
    from core import correction_ending_files

    _lesson(tmp_path / "projects" / "home")
    for number in range(6):
        subject = seed.message(db, f"n{number}", "agent" if number % 2 else "other")
        seed.sort(db, subject)
        seed.close(db, subject, outcome="lesson", lesson_id=LESSON)
    read: list[Path] = []
    find = correction_ending_files.skill_files
    monkeypatch.setattr(correction_ending_files, "skill_files", lambda root: read.append(root) or find(root))
    assert all(item["ending_file"]["path"] for item in seed.listed(db, "sorted")["items"])
    assert len(read) == len(set(read))
