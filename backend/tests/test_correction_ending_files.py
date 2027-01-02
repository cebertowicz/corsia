"""The one file a workflow or lesson ending opens, or none (``core.correction_ending_files``)."""
from __future__ import annotations

import subprocess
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
from tests.skill_sidecar_helpers import POINTER
from tools.workflow_task_fields import _editable_workflow_version

LESSON = "5b1c1f0e-7c55-4b0e-9a53-0f4c2a6d9e11"
UNKNOWN = "0a1b2c3d4e5f60718293a4b5c6d7e8f901234567"
TRIAL = Trial(kind="hypothesis", review_after="2099-01-01")
SAID = [{"kind": "message", "reference": "m1"}]
CAPTURE = render_capture(
    capture_id=LESSON, capture_hash=capture_hash("Read the newest list.", TRIAL), owner="agent", reason="no-selective-trigger",
    name=None, description=None, text="Read the newest list.", trial=TRIAL, source_refs=SAID)


@pytest.fixture
def db(isolated_db, tmp_path, monkeypatch):
    seed.use_workspace(monkeypatch, tmp_path)
    _git(tmp_path, "init", "--quiet")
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


def _git(workspace: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(workspace), "-c", "user.name=T", "-c", "user.email=t@t", *args], check=True, timeout=30)


def _saved(workspace: Path, *paths: Path) -> None:
    """Commit the files, or the whole folder of each ``SKILL.md``, together."""
    _git(workspace, "add", "--", *(str(path.parent if path.name == "SKILL.md" else path) for path in paths))
    _git(workspace, "commit", "--quiet", "-m", "Save")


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
def test_a_workflow_version_opens_the_file_its_commit_changed(db, tmp_path, root):
    path = _workflow(tmp_path / root, "send-letters")
    _saved(tmp_path, path)
    version = _editable_workflow_version(path)
    assert _ending(db, outcome="workflow", workflow_version=version)["ending_file"] == _opens(path.relative_to(tmp_path).as_posix())


def test_a_file_kept_in_another_project_says_it_is_outside(db, tmp_path):
    kept = _lesson(tmp_path / "projects" / "away")
    link = tmp_path / "projects" / "home" / "skills" / "check-the-price"
    link.parent.mkdir(parents=True)
    link.symlink_to(kept.parent, target_is_directory=True)
    found = _ending(db, outcome="lesson", lesson_id=LESSON)["ending_file"]
    assert (found["private"], found["outside_project"]) == (False, True)


@pytest.mark.parametrize("version", [UNKNOWN, f"{UNKNOWN}+{UNKNOWN}", "never-saved", "HEAD", "--all", "system:skills/../SKILL.md:1:abc"])
def test_a_version_the_history_does_not_hold_opens_nothing(db, tmp_path, version):
    _saved(tmp_path, _workflow(tmp_path / "projects" / "home", "send-letters"))
    assert _ending(db, outcome="workflow", workflow_version=version)["ending_file"] is None


def test_a_workspace_with_no_history_opens_no_workflow_and_still_lists(db, tmp_path):
    path = _workflow(tmp_path / "projects" / "home", "send-letters")
    _saved(tmp_path, path)
    version = _editable_workflow_version(path)
    (tmp_path / ".git").rename(tmp_path / "moved")
    assert _ending(db, outcome="workflow", workflow_version=version)["ending_file"] is None


def test_two_workflows_saved_together_leave_no_link(db, tmp_path):
    letters, invoices = (_workflow(tmp_path / "projects" / "home", name) for name in ("send-letters", "send-invoices"))
    _saved(tmp_path, letters, invoices)
    version = _editable_workflow_version(letters)
    assert version == _editable_workflow_version(invoices)
    assert _ending(db, outcome="workflow", workflow_version=version)["ending_file"] is None


def _moved_in_the_same_save(tmp_path, home):
    old, invoices = _workflow(home, "old-letters"), _workflow(home, "send-invoices")
    _saved(tmp_path, old, invoices)
    letters = home / "skills" / "send-letters" / "SKILL.md"
    _git(tmp_path, "mv", str(old.parent), str(letters.parent))
    for file in (invoices, invoices.with_name("corsia.yaml")):
        file.write_text(file.read_text() + "# Later\n")
    _saved(tmp_path, letters, invoices)
    return letters


def _saved_with_another(tmp_path, home):
    letters, invoices = _workflow(home, "send-letters"), _workflow(home, "send-invoices")
    _saved(tmp_path, letters, invoices)
    return letters


def _saved_with_another_agents(tmp_path, home):
    letters, invoices = _workflow(home / ".threads" / "other", "send-letters"), _workflow(home, "send-invoices")
    _saved(tmp_path, letters, invoices)
    return letters


@pytest.mark.parametrize("saved", [_saved_with_another, _moved_in_the_same_save, _saved_with_another_agents])
@pytest.mark.parametrize("gone", [True, False])
def test_the_other_workflow_of_one_save_is_never_opened_for_it(db, tmp_path, saved, gone):
    """What the save changed decides, not what is left on disk or what this agent has."""
    letters = saved(tmp_path, tmp_path / "projects" / "home")
    version = _editable_workflow_version(letters)
    assert version == _editable_workflow_version(tmp_path / "projects" / "home" / "skills" / "send-invoices" / "SKILL.md")
    if gone:
        letters.unlink()
    assert _ending(db, outcome="workflow", workflow_version=version)["ending_file"] is None


def test_the_other_lesson_of_one_save_is_never_opened_for_it(db, tmp_path):
    home = tmp_path / "projects" / "home"
    price, other = _lesson(home), _lesson(home, "check-the-date", lesson="7f000000-0000-4000-8000-000000000000")
    _saved(tmp_path, price, other)
    price.unlink()
    assert _ending(db, outcome="lesson", lesson_id=LESSON)["ending_file"] is None


def test_the_steps_file_tells_apart_two_workflows_saved_together(db, tmp_path):
    letters, invoices = (_workflow(tmp_path / "projects" / "home", name) for name in ("send-letters", "send-invoices"))
    _saved(tmp_path, letters, invoices)
    steps = letters.with_name("corsia.yaml")
    steps.write_text(steps.read_text() + "    - {id: post, title: Post it, check: It is posted}\n")
    _saved(tmp_path, steps)
    version = _editable_workflow_version(letters)
    assert _ending(db, outcome="workflow", workflow_version=version)["ending_file"]["path"] == letters.relative_to(tmp_path).as_posix()


@pytest.mark.parametrize("other", ["projects/home/.threads/agent", "."])
def test_a_second_workflow_with_the_same_name_is_not_mistaken_for_it(db, tmp_path, other):
    """Whichever of the two the agent uses today, the version is one file's."""
    first, second = _workflow(tmp_path / "projects" / "home", "send-letters"), _workflow(tmp_path / other, "send-letters")
    _saved(tmp_path, first)
    _saved(tmp_path, second)
    version = _editable_workflow_version(first)
    assert _ending(db, outcome="workflow", workflow_version=version)["ending_file"]["path"] == first.relative_to(tmp_path).as_posix()
    # With the first gone, the one left still isn't the one the version names.
    first.unlink()
    (item,) = seed.listed(db, "sorted")["items"]
    assert item["ending_file"] is None


def test_a_new_workflow_where_a_moved_one_was_is_not_mistaken_for_it(db, tmp_path):
    """The commit that moved it touched both places, and only the new one is where it went."""
    home = tmp_path / "projects" / "home"
    before = _workflow(home, "send-letters")
    _saved(tmp_path, before)
    after = home / "skills" / "post-letters" / "SKILL.md"
    _git(tmp_path, "mv", str(before.parent), str(after.parent))
    _git(tmp_path, "commit", "--quiet", "-m", "Move")
    version = _editable_workflow_version(after)
    after.unlink()
    _workflow(home, "send-letters")
    assert _ending(db, outcome="workflow", workflow_version=version)["ending_file"] is None


def test_a_system_workflow_opens_the_file_on_disk_beside_one_of_that_name(db, tmp_path):
    version = "system:skills/send-letters/SKILL.md:1:abc"
    _workflow(tmp_path / "projects" / "home", "send-letters")
    assert _ending(db, outcome="workflow", workflow_version=version)["ending_file"] is None
    path = _workflow(tmp_path / ".corsia", "send-letters")
    (item,) = seed.listed(db, "sorted")["items"]
    assert item["ending_file"]["path"] == path.relative_to(tmp_path).as_posix()


def test_a_system_workflow_that_leads_outside_the_workspace_opens_nothing(db, tmp_path, tmp_path_factory):
    outside = _workflow(tmp_path_factory.mktemp("elsewhere"), "send-letters")
    link = tmp_path / ".corsia" / "skills" / "send-letters"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside.parent, target_is_directory=True)
    assert _ending(db, outcome="workflow", workflow_version="system:skills/send-letters/SKILL.md:1:abc")["ending_file"] is None


def test_a_workflow_renamed_in_its_own_save_opens_where_it_is_now(db, tmp_path):
    home = tmp_path / "projects" / "home"
    old = _workflow(home, "old-letters")
    _saved(tmp_path, old)
    letters = home / "skills" / "send-letters" / "SKILL.md"
    _git(tmp_path, "mv", str(old.parent), str(letters.parent))
    _saved(tmp_path, letters)
    version = _editable_workflow_version(letters)
    assert _ending(db, outcome="workflow", workflow_version=version)["ending_file"] == _opens(letters.relative_to(tmp_path).as_posix())


@pytest.mark.parametrize("outcome", ["lesson", "workflow"])
def test_finding_a_file_never_brings_the_system_files_up_to_date(db, tmp_path, monkeypatch, outcome):
    from core import system_projection

    asked = []
    monkeypatch.setattr(system_projection, "ensure_system_projection", asked.append)
    _lesson(tmp_path / "projects" / "home")
    path = _workflow(tmp_path / "projects" / "home", "send-letters")
    _saved(tmp_path, path)
    named = {"lesson_id": LESSON} if outcome == "lesson" else {"workflow_version": _editable_workflow_version(path)}
    assert _ending(db, outcome=outcome, **named)["ending_file"]["path"]
    assert asked == []


def test_a_lesson_linked_from_outside_the_workspace_opens_nothing(db, tmp_path, tmp_path_factory):
    kept = _lesson(tmp_path_factory.mktemp("elsewhere"))
    link = tmp_path / "projects" / "home" / "skills" / kept.parent.name
    link.parent.mkdir(parents=True)
    link.symlink_to(kept.parent, target_is_directory=True)
    assert _ending(db, outcome="lesson", lesson_id=LESSON)["ending_file"] is None


def test_a_workflow_moved_out_of_the_workspace_opens_nothing(db, tmp_path, tmp_path_factory):
    path = _workflow(tmp_path / "projects" / "home", "send-letters")
    _saved(tmp_path, path)
    version = _editable_workflow_version(path)
    moved = path.parent.rename(tmp_path_factory.mktemp("elsewhere") / "send-letters")
    path.parent.symlink_to(moved, target_is_directory=True)
    assert _ending(db, outcome="workflow", workflow_version=version)["ending_file"] is None


def test_a_link_changed_after_it_was_looked_up_is_not_followed(db, tmp_path, tmp_path_factory, monkeypatch):
    from core import correction_ending_files

    kept, outside = _lesson(tmp_path / "projects" / "away"), _lesson(tmp_path_factory.mktemp("elsewhere"))
    link = tmp_path / "projects" / "home" / "skills" / "check-the-price"
    link.parent.mkdir(parents=True)
    link.symlink_to(kept.parent, target_is_directory=True)
    read, read_file = [], correction_ending_files.read_inside

    def changed_first(root, path):
        link.unlink(missing_ok=True)
        link.symlink_to(outside.parent, target_is_directory=True)
        read.append((root / path).resolve())
        return read_file(root, path)

    monkeypatch.setattr(correction_ending_files, "read_inside", changed_first)
    assert _ending(db, outcome="lesson", lesson_id=LESSON)["ending_file"]["path"] == kept.relative_to(tmp_path).as_posix()
    assert read == [kept.resolve()]


@pytest.mark.parametrize("swapped", ["check-the-price", "skills"])
def test_a_folder_swapped_for_a_link_after_it_was_looked_up_is_not_read(db, tmp_path, tmp_path_factory, monkeypatch, swapped):
    from core import correction_ending_files

    lesson = _lesson(tmp_path / "projects" / "home")
    outside = _lesson(tmp_path_factory.mktemp("elsewhere"))
    folder = next(parent for parent in lesson.parents if parent.name == swapped)
    look_up = correction_ending_files._real

    def swapped_after(path, workspace):
        file = look_up(path, workspace)
        if path == lesson:
            folder.rename(tmp_path / "moved")
            folder.symlink_to(next(parent for parent in outside.parents if parent.name == swapped), target_is_directory=True)
        return file

    monkeypatch.setattr(correction_ending_files, "_real", swapped_after)
    assert _ending(db, outcome="lesson", lesson_id=LESSON)["ending_file"] is None
    assert folder.is_symlink()


def test_a_lesson_outside_the_workspace_is_not_read(db, tmp_path, tmp_path_factory, monkeypatch):
    from core import correction_ending_files

    kept = _lesson(tmp_path_factory.mktemp("elsewhere"))
    link = tmp_path / "projects" / "home" / "skills" / "check-the-price"
    link.parent.mkdir(parents=True)
    link.symlink_to(kept.parent, target_is_directory=True)
    inside = _lesson(tmp_path / "projects" / "home", "another", lesson="7f000000-0000-4000-8000-000000000000")
    read, read_file = [], correction_ending_files.read_inside
    monkeypatch.setattr(
        correction_ending_files, "read_inside", lambda root, path: read.append((root / path).resolve()) or read_file(root, path))
    _ending(db, outcome="lesson", lesson_id=LESSON)
    assert kept.resolve() not in read and read == [inside.resolve()]


def test_a_workflow_its_agent_does_not_have_opens_nothing(db, tmp_path):
    path = _workflow(tmp_path / "projects" / "home" / ".threads" / "other", "send-letters")
    _saved(tmp_path, path)
    assert _ending(db, outcome="workflow", workflow_version=_editable_workflow_version(path))["ending_file"] is None


@pytest.mark.parametrize("root", ["projects/home/.threads/agent", "projects/home"])
def test_a_lesson_opens_the_file_that_holds_it(db, tmp_path, root):
    path = _lesson(tmp_path / root)
    _lesson(tmp_path / root, "another", lesson="7f000000-0000-4000-8000-000000000000")
    assert _ending(db, outcome="lesson", lesson_id=LESSON)["ending_file"] == _opens(path.relative_to(tmp_path).as_posix())


def test_a_file_that_is_not_text_does_not_hide_the_lesson_beside_it(db, tmp_path):
    from core.lesson_files import CAPTURE_DIR

    home = tmp_path / "projects" / "home"
    path = _lesson(home)
    broken = home.joinpath(*CAPTURE_DIR, "broken.md")
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b"\xff\xfe")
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


def test_the_history_is_asked_once_for_a_page(db, tmp_path, monkeypatch):
    from infra import guidance_history_paths

    paths = [_workflow(tmp_path / "projects" / "home", f"send-{number}") for number in range(4)]
    for number, path in enumerate(paths):
        _saved(tmp_path, path)
        subject = seed.message(db, f"n{number}", "agent" if number % 2 else "other")
        seed.sort(db, subject)
        seed.close(db, subject, outcome="workflow", workflow_version=_editable_workflow_version(path))
    for number, version in enumerate((UNKNOWN, "--all")):  # neither stops the others from opening
        subject = seed.message(db, f"unknown{number}", "agent")
        seed.sort(db, subject)
        seed.close(db, subject, outcome="workflow", workflow_version=version)
    asked, ask = [], guidance_history_paths.history_git
    monkeypatch.setattr(guidance_history_paths, "history_git", lambda *args, data, **more: asked.append(data) or ask(*args, data=data, **more))
    files = [item["ending_file"] for item in seed.listed(db, "sorted")["items"]]
    assert {file["path"] for file in files if file} == {path.relative_to(tmp_path).as_posix() for path in paths}
    (sent,) = asked
    assert UNKNOWN.encode() in sent and b"--all" not in sent
