"""A link in a context or skills folder loads only a file the agent's file tools would open."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.test_project_fence import (  # noqa: F401
    ALPHA_AGENT,
    CORSIA_AGENT,
    WORKSPACE_AGENT,
    world,
)

MARK = "linked-file-text"
SKILL = f"---\nname: linked\ndescription: Use when {MARK}.\n---\n\n{MARK}\n"


@pytest.fixture
def folders(world):  # noqa: F811
    """Alpha's required context files, plus one file per place a link may point at."""
    alpha = world.workspace / "projects" / "alpha"
    (alpha / "context").mkdir()
    for name in ("PROJECT.md", "COORDINATION-MODEL.md"):
        (alpha / "context" / name).write_text(f"own {name}", encoding="utf-8")
    world.targets = {
        "other_project": world.workspace / "projects" / "beta" / "shared" / "doc.md",
        "local_only": world.workspace / "projects" / "secret" / "shared" / "doc.md",
        "state": world.workspace / "state" / "doc.md",
        "own_project": alpha / "shared" / "doc.md",
    }
    for target in world.targets.values():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(MARK, encoding="utf-8")
    world.scopes = {
        "thread": alpha / ".threads" / ALPHA_AGENT,
        "project": alpha,
        "workspace": world.workspace,
    }
    return world


def _collect(world, thread_id: str = ALPHA_AGENT, project_id: str | None = "id-alpha"):  # noqa: F811
    from core.dynamic_context_registry import collect_context_sources

    return collect_context_sources(
        thread_id=thread_id, project_id=project_id, workspace=world.workspace, db=world.db,
    ).sources


def _link(folder: Path, name: str, target: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).unlink(missing_ok=True)
    (folder / name).symlink_to(target)
    return folder / name


def _loaded(sources) -> bool:
    return any(MARK in (source.prompt_content or "") for source in sources)


@pytest.mark.parametrize("target", ["other_project", "local_only", "state"])
@pytest.mark.parametrize("scope", ["thread", "project", "workspace"])
def test_a_link_to_a_file_the_agent_cannot_open_is_left_out(folders, scope, target):
    link = _link(folders.scopes[scope] / "context", "note.md", folders.targets[target])

    sources = _collect(folders)

    assert not _loaded(sources)
    (row,) = [source for source in sources if "note.md" in source.label]
    assert row.inclusion == "omitted" and row.prompt_content is None
    assert row.reason == "links to a file this agent can't open"
    assert row.metadata["path"] == str(link.parent.resolve() / link.name)
    assert str(folders.targets[target]) not in json.dumps([row.stable_reference, row.metadata], default=str)


@pytest.mark.parametrize("scope", ["thread", "project", "workspace"])
def test_a_link_to_a_file_the_agent_can_open_still_loads(folders, scope):
    _link(folders.scopes[scope] / "context", "note.md", folders.targets["own_project"])

    assert _loaded(_collect(folders))


@pytest.mark.parametrize("scope", ["thread", "project", "workspace"])
def test_a_context_folder_that_is_itself_a_link_is_judged_by_its_files(folders, scope):
    away = folders.workspace / "projects" / "beta" / "context"
    away.mkdir()
    for name in ("PROJECT.md", "COORDINATION-MODEL.md", "note.md"):
        (away / name).write_text(MARK, encoding="utf-8")
    context = folders.scopes[scope] / "context"
    if context.is_dir():
        for path in context.iterdir():
            path.unlink()
        context.rmdir()
    context.parent.mkdir(parents=True, exist_ok=True)
    context.symlink_to(away)

    assert not _loaded(_collect(folders))


def test_a_required_project_file_that_is_left_out_does_not_stop_the_chat(folders):
    _link(folders.scopes["project"] / "context", "PROJECT.md", folders.targets["other_project"])

    sources = _collect(folders)

    assert not _loaded(sources)
    assert any("own COORDINATION-MODEL.md" in (source.prompt_content or "") for source in sources)


def test_a_file_on_the_saved_list_still_loads(folders):
    _save_list(folders, folders.targets["other_project"].resolve())

    assert _loaded(_collect(folders))


def _save_list(world, *entries: Path) -> None:  # noqa: F811
    world.db.execute(
        "UPDATE threads SET bootloader_files = ? WHERE id = ?",
        (json.dumps([str(entry) for entry in entries]), ALPHA_AGENT),
    )
    world.db.commit()


def test_a_saved_file_replaced_by_a_link_is_left_out(folders):
    context = folders.scopes["thread"].resolve() / "context"
    saved = _link(context, "RESPONSIBILITY.md", folders.targets["other_project"])
    _save_list(folders, saved)

    sources = _collect(folders)

    assert not _loaded(sources)
    (row,) = [source for source in sources if "RESPONSIBILITY.md" in source.label]
    assert row.inclusion == "omitted"


@pytest.mark.parametrize("saved", [False, True], ids=["scanned", "saved"])
def test_a_left_out_link_does_not_hide_the_agents_own_file_of_that_name(folders, saved):
    context = folders.scopes["thread"].resolve() / "context"
    link = _link(context, "a.md", folders.targets["other_project"])
    (context / "doc.md").write_text("my own rules", encoding="utf-8")
    if saved:
        _save_list(folders, link)

    rows = [source for source in _collect(folders) if source.origin_section == "thread"]

    assert not _loaded(rows)
    assert [(row.label.rsplit(" ", 1)[-1], row.inclusion) for row in rows if "bootloader" in row.label] == [
        ("a.md", "omitted"), ("doc.md", "included")]
    assert any("my own rules" in (row.prompt_content or "") for row in rows)


def _review_texts(world, monkeypatch) -> dict:  # noqa: F811
    from core.placement_answer import thread_place
    from core.placement_decide import destination_texts
    from infra import config

    monkeypatch.setattr(config, "WORKSPACE", world.workspace)
    return destination_texts(thread_place(world.db, ALPHA_AGENT), db=world.db)


@pytest.mark.parametrize("name", ["RESPONSIBILITY.md", "LESSONS.md"])
@pytest.mark.parametrize("target", ["other_project", "local_only", "state", "own_project"])
def test_the_checkpoint_lesson_review_reads_only_a_context_file_the_agent_can_open(
    folders, monkeypatch, target, name,
):
    folders.db.execute("UPDATE threads SET agent_enabled = ? WHERE id = ?", (name != "LESSONS.md", ALPHA_AGENT))
    folders.db.commit()
    _link(folders.scopes["thread"] / "context", name, folders.targets[target])

    texts = _review_texts(folders, monkeypatch)

    assert texts.get("bootloader") == (MARK if target == "own_project" else None)


@pytest.mark.parametrize("target", ["other_project", "local_only", "own_project"])
def test_the_checkpoint_lesson_review_lists_only_skills_the_agent_can_open(folders, monkeypatch, target):
    away = folders.targets[target].parent / "linked"
    away.mkdir()
    (away / "SKILL.md").write_text(SKILL, encoding="utf-8")
    skills = folders.scopes["thread"] / "skills"
    (skills / "own").mkdir(parents=True)
    (skills / "own" / "SKILL.md").write_text(
        "---\nname: own\ndescription: Use when own.\n---\n\nown\n", encoding="utf-8")
    (skills / "mine").symlink_to(away)

    texts = _review_texts(folders, monkeypatch)

    assert [row["name"] for row in texts["skills"]] == (["mine", "own"] if target == "own_project" else ["own"])
    assert (MARK in json.dumps(texts)) == (target == "own_project")


def test_saving_the_list_again_keeps_the_path_that_was_chosen(folders):
    from core.bootloader_management import BootloaderTarget, normalize_bootloader_entries

    root = folders.workspace.resolve()
    context = folders.scopes["thread"].resolve() / "context"
    saved = _link(context, "RESPONSIBILITY.md", folders.targets["other_project"])
    new = _link(context, "new.md", folders.targets["own_project"])

    files = normalize_bootloader_entries(
        [str(saved), str(new)], BootloaderTarget("thread", ALPHA_AGENT, context, (root,), True),
        existing_entries={str(saved)},
    )

    assert files == [str(saved), str(folders.targets["own_project"].resolve())]


def test_the_corsia_agent_keeps_a_link_it_may_open_and_loses_a_local_only_one(folders):
    context = folders.workspace / ".threads" / CORSIA_AGENT / "context"
    _link(context, "note.md", folders.targets["other_project"])
    assert _loaded(_collect(folders, CORSIA_AGENT, None))

    _link(context, "note.md", folders.targets["local_only"])
    assert not _loaded(_collect(folders, CORSIA_AGENT, None))


@pytest.mark.parametrize("target", ["other_project", "local_only", "state"])
@pytest.mark.parametrize("scope", ["thread", "project", "workspace"])
@pytest.mark.parametrize("body", [SKILL, f"---\nname: {MARK}\n---\n"], ids=["valid", "invalid"])
def test_a_linked_skill_the_agent_cannot_open_is_left_out(folders, scope, target, body):
    from core.skill_resolution import resolve_effective_skills

    away = folders.targets[target].parent / "linked"
    away.mkdir()
    (away / "SKILL.md").write_text(body, encoding="utf-8")
    skills = folders.scopes[scope] / "skills"
    skills.mkdir(parents=True)
    (skills / "mine").symlink_to(away)

    resolved = resolve_effective_skills(
        thread_id=ALPHA_AGENT, project_id="id-alpha", workspace=folders.workspace, db=folders.db,
    )
    assert MARK not in repr((resolved.included, resolved.errors, resolved.omitted))
    assert [(row.name, row.errors) for row in resolved.omitted if row.name == "mine"] == [
        ("mine", ["links to a file this agent can't open"]),
    ]
    assert MARK not in repr([(s.label, s.prompt_content, s.metadata) for s in _collect(folders)])


def test_a_linked_skill_the_agent_can_open_still_resolves(folders):
    from core.skill_resolution import resolve_effective_skills

    own = folders.targets["own_project"].parent / "linked"
    own.mkdir()
    (own / "SKILL.md").write_text(SKILL, encoding="utf-8")
    skills = folders.scopes["thread"] / "skills"
    skills.mkdir(parents=True)
    (skills / "mine").symlink_to(own)

    resolved = resolve_effective_skills(
        thread_id=ALPHA_AGENT, project_id="id-alpha", workspace=folders.workspace, db=folders.db,
    )
    assert "linked" in {row.name for row in resolved.included}


@pytest.mark.parametrize("scope", ["thread", "project"])
@pytest.mark.parametrize("target", ["other_project", "own_project"])
def test_the_library_tool_changes_a_linked_skill_only_where_the_agent_can_open_it(folders, scope, target):
    from tools.skill_library_common import effective

    away = folders.targets[target].parent / "linked"
    away.mkdir()
    (away / "SKILL.md").write_text(SKILL, encoding="utf-8")
    skills = folders.scopes[scope] / "skills"
    skills.mkdir(parents=True)
    (skills / "linked").symlink_to(away)

    _included, local = effective(ALPHA_AGENT, "id-alpha", folders.workspace, folders.db, scope)

    assert [row.name for row in local] == (["linked"] if target == "own_project" else [])


def test_folders_without_links_never_compute_the_fence(folders, monkeypatch):
    from tools import project_fence

    for root in folders.scopes.values():
        (root / "context").mkdir(parents=True, exist_ok=True)
        (root / "context" / "plain.md").write_text("plain", encoding="utf-8")
        (root / "skills" / "plain").mkdir(parents=True)
        (root / "skills" / "plain" / "SKILL.md").write_text(
            "---\nname: plain\ndescription: Use when plain.\n---\n\nplain\n", encoding="utf-8")

    def unexpected(*_args, **_kwargs):
        raise AssertionError("the fence was computed for a folder with no links")

    monkeypatch.setattr(project_fence, "fence_for_thread", unexpected)
    assert sum("plain" == (s.prompt_content or "").rsplit("\n", 1)[-1] for s in _collect(folders)) == 3


def test_a_workspace_agent_follows_the_same_rule(folders):
    context = folders.workspace / ".threads" / WORKSPACE_AGENT / "context"
    _link(context, "note.md", folders.targets["other_project"])

    assert not _loaded(_collect(folders, WORKSPACE_AGENT, None))
    assert os.path.islink(context / "note.md")


LONG = "# Notes\n\n## Lessons\n" + "".join(f"- 2026-01-0{n}: {MARK} {'word ' * 200}\n" for n in range(1, 6))
SHAPES = ["context_file", "context_folder", "skill_file", "skill_folder"]


def _answer(shape: str, **changes) -> dict:
    skill = shape.startswith("skill")
    return {
        "q1": "agent", "q2": "task_start" if skill else "every_turn", "duplicate_of": None,
        "text": "Read the source before stating a fact.", "skill_name": "mine" if skill else None,
        "skill_description": "Use when stating facts." if skill else None, "reference_file": None,
        "rationale": "r", **changes,
    }


def _linked_destination(world, shape: str, target: str, text: str) -> Path:  # noqa: F811
    """Put a link where ``shape``'s answer goes and return the file it leads to."""
    skill, name = shape.startswith("skill"), "SKILL.md" if shape.startswith("skill") else "RESPONSIBILITY.md"
    away = world.targets[target].parent / "away"
    away.mkdir()
    body = f"---\nname: mine\ndescription: Use when stating facts.\n---\n\n{text}" if skill else text
    (away / name).write_text(body, encoding="utf-8")
    thread = world.scopes["thread"].resolve()
    home = thread / "skills" / "mine" if skill else thread / "context"
    home.parent.mkdir(parents=True, exist_ok=True)
    if shape.endswith("folder"):
        home.symlink_to(away)
    else:
        _link(home, name, away / name)
    return away / name


def _stage(world, placement: dict, room=None) -> dict:  # noqa: F811
    from core.placement_answer import stage

    entry = {"entry_id": 1, "revision": 1, "history_epoch": 0, "field": "decisions",
             "body": {"statement": "x", "rationale": "y",
                      "source_refs": [{"kind": "file", "reference": "x"}]}}
    return stage(world.db, ALPHA_AGENT, entry, placement, room)


@pytest.mark.parametrize("text", [LONG, "short\n"], ids=["over_cap", "fits"])
@pytest.mark.parametrize("target", ["other_project", "local_only", "state"])
@pytest.mark.parametrize("shape", SHAPES)
def test_a_lesson_is_not_placed_behind_a_link_the_agent_cannot_open(folders, shape, target, text):
    from infra.continuity_store import ContinuityError

    _linked_destination(folders, shape, target, text)

    with pytest.raises(ContinuityError) as refused:
        _stage(folders, _answer(shape))

    assert MARK not in str(refused.value) and str(folders.targets[target].parent) not in str(refused.value)
    assert "choose another" in str(refused.value)


@pytest.mark.parametrize("shape", ["context_folder", "skill_folder"])
def test_a_lesson_behind_a_link_the_agent_can_open_is_still_placed(folders, shape):
    from infra.continuity_store import ContinuityError

    file = _linked_destination(folders, shape, "own_project", "short\n")
    assert _stage(folders, _answer(shape))["room"] is None

    file.write_text(file.read_text(encoding="utf-8") + LONG, encoding="utf-8")
    with pytest.raises(ContinuityError, match=MARK):
        _stage(folders, _answer(shape))


def test_a_trial_is_not_placed_behind_a_link_the_agent_cannot_open(folders):
    from infra.continuity_store import ContinuityError

    _linked_destination(folders, "skill_folder", "other_project", "short\n")
    trial = {"kind": "hypothesis", "review_after": "2099-01-01", "boundary": "Not for opinions."}

    with pytest.raises(ContinuityError, match="choose another"):
        _stage(folders, _answer("skill_folder", trial=trial))


@pytest.mark.parametrize("target", ["other_project", "local_only", "state", "own_project"])
@pytest.mark.parametrize("shape", ["skill_file", "skill_folder"])
@pytest.mark.parametrize("state", ["trial", "retired"])
def test_a_lesson_joins_an_earlier_trial_only_where_the_agent_can_open_its_file(
    folders, monkeypatch, state, shape, target,
):
    found = _matching_trials(folders, monkeypatch, state, shape, target)

    listed = folders.scopes["thread"] / "skills" / "mine" / "SKILL.md"
    assert found == ([listed] if target == "own_project" else [])


def _matching_trials(folders, monkeypatch, state: str, shape: str, target: str) -> list[Path]:
    """The agent's own earlier trials offered as a match, with one linked to ``target``."""
    from types import SimpleNamespace

    from core import lesson_files
    from core.lesson_trial_targeting import target_trials
    from core.lesson_trials import Trial

    file = _linked_destination(folders, shape, target, "short\n")
    file.write_text(lesson_files.render_trial(
        lesson_id="9ece0e89-3e4d-5e77-b235-d678598db53b", owner=ALPHA_AGENT, name="mine",
        description="Use when stating facts.", text="Read the source.",
        trial=Trial(kind="hypothesis", review_after="2099-01-01", boundary="Not for opinions."),
        source_refs=[{"kind": "turn", "reference": "turn-1"}],
        case_metadata={"new_target_path": "context/facts.md"},
    ).replace("state: trial", f"state: {state}"), encoding="utf-8")
    monkeypatch.setattr("infra.config.WORKSPACE", folders.workspace)
    place = SimpleNamespace(tray=folders.scopes["thread"], thread_id=ALPHA_AGENT)
    decision = SimpleNamespace(case_metadata={"new_target_path": "context/facts.md"})

    return [path for group in target_trials(folders.db, place, decision) for path, _ in group]


def test_room_is_not_made_in_an_overflow_file_the_agent_cannot_open(folders):
    from infra.continuity_store import ContinuityError

    skill = folders.scopes["thread"] / "skills" / "mine"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: mine\ndescription: Use when stating facts.\n---\n\n{LONG}", encoding="utf-8")
    _link(skill, "reference.md", folders.targets["other_project"])

    with pytest.raises(ContinuityError, match="choose another"):
        _stage(folders, _answer("skill_file"))


def _work(monkeypatch, placement: dict, write=None) -> list[tuple]:
    """Run the worker on a stored answer; return how it settled the entry. ``write`` is the real one, if wanted."""
    import asyncio

    from core import placement_worker
    from infra import placement_marks

    entry = {
        "thread_id": ALPHA_AGENT, "entry_id": 1, "revision": 1, "history_epoch": 0,
        "body": {"source_refs": [{"kind": "file", "reference": "x"}]},
        "answer": {"placement": placement, "room": None},
    }
    live = {"state": "active", "revision": 1, "placement_state": "selected"}
    settled = []
    monkeypatch.setattr(placement_marks, "current_entry", lambda *_a: live)
    monkeypatch.setattr(placement_worker.outcomes, "settle", lambda _entry, *how, **_k: settled.append(how))
    monkeypatch.setattr(placement_worker.outcomes, "write", write or (lambda *_a: settled.append(("write",))))
    asyncio.run(placement_worker._place(entry))
    return settled


@pytest.mark.parametrize("shape", SHAPES)
def test_the_worker_does_not_save_a_lesson_behind_a_link_made_after_the_answer(folders, monkeypatch, shape):
    file = _linked_destination(folders, shape, "other_project", "short\n")
    before = file.read_bytes()

    settled = _work(monkeypatch, _answer(shape))

    assert settled == [("unplaced", "closed-link")]
    assert file.read_bytes() == before


@pytest.mark.parametrize("name", ["RESPONSIBILITY.md", "note.md"])
def test_a_link_loop_does_not_stop_the_lesson_review_or_the_chat(folders, monkeypatch, name):
    context = folders.scopes["thread"].resolve() / "context"
    _link(context, name, context / name)
    skills = folders.scopes["thread"].resolve() / "skills"
    _link(skills, "loop", skills / "loop")

    assert "bootloader" not in _review_texts(folders, monkeypatch)
    _collect(folders)


# Paths a lesson answer names, and files CORSIA derives for it, follow the same rule.

CLOSED = ["other_project", "local_only", "state"]
TRIAL = {"kind": "hypothesis", "review_after": "2099-01-01", "boundary": "Not for opinions."}


@pytest.fixture
def named(folders, monkeypatch):
    """The folders, with the file tools' own workspace set to this test's."""
    monkeypatch.setattr("tools.sandbox_config._STATIC_ALLOWED_RW", [folders.workspace])
    return folders


def _relative(world, target: str) -> str:  # noqa: F811
    return str(world.targets[target].relative_to(world.workspace))


def _make_room(world, target: str, quote: str) -> dict:  # noqa: F811
    context = world.scopes["thread"] / "context"
    context.mkdir(parents=True, exist_ok=True)
    (context / "RESPONSIBILITY.md").write_text(LONG, encoding="utf-8")
    remove = {"op": "remove", "start": 4, "end": None, "text": None, "basis": "handled-by",
              "path": _relative(world, target), "quote": quote}
    return _stage(world, _answer("context_file"), [remove, {**remove, "start": 5}])


@pytest.mark.parametrize("target", CLOSED)
def test_making_room_says_nothing_about_a_named_file_the_agent_cannot_open(named, target):
    from infra.continuity_store import ContinuityError

    replies = []
    for quote in (MARK, "words that file does not hold"):
        with pytest.raises(ContinuityError, match="cannot apply") as refused:
            _make_room(named, target, quote)
        replies.append(str(refused.value))

    assert replies[0] == replies[1]


def test_making_room_still_counts_a_named_file_the_agent_can_open(named):
    assert _make_room(named, "own_project", MARK)["room"]["operations"]


def test_making_room_reads_the_same_file_it_checked(named, monkeypatch):
    from infra.continuity_store import ContinuityError

    checked = named.targets["own_project"]
    monkeypatch.setenv("HOME", str(checked.parent))
    other = named.workspace / "~" / checked.name
    other.parent.mkdir()
    other.write_text("Only the other file says these words.\n", encoding="utf-8")
    named.targets["home"] = other  # named in the answer as ~/<file>

    assert _make_room(named, "home", MARK)["room"]["operations"]
    with pytest.raises(ContinuityError, match="cannot apply"):
        _make_room(named, "home", "Only the other file says these words.")


def _aimed(world, target: str, section: str) -> dict:  # noqa: F811
    return _stage(world, _answer(
        "skill_file", trial=TRIAL, target_file=_relative(world, target), target_section=section,
    ))


@pytest.mark.parametrize("target", CLOSED)
def test_a_trial_says_nothing_about_a_target_the_agent_cannot_open(named, target):
    from infra.continuity_store import ContinuityError

    named.targets[target].write_text("# Doc\n\n## Here\n- a\n", encoding="utf-8")
    replies = []
    for section in ("Here", "Not there"):
        with pytest.raises(ContinuityError, match="could not be read") as refused:
            _aimed(named, target, section)
        replies.append(str(refused.value))

    assert replies[0] == replies[1]


def test_a_trial_may_still_add_a_section_to_a_target_the_agent_can_open(named):
    from infra.continuity_store import ContinuityError

    named.targets["own_project"].write_text("# Doc\n\n## Here\n- a\n", encoding="utf-8")

    assert _aimed(named, "own_project", "Not there")["hold"] is None
    with pytest.raises(ContinuityError, match="may only add a new section"):
        _aimed(named, "own_project", "Here")


def _aimed_at_a_skill(world, monkeypatch, target: str, section: str) -> dict:  # noqa: F811
    """Aim a trial that fits as an index line, but not as a step's instruction, at a workflow skill."""
    skill = world.targets[target].parent / "skills" / "ship"
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text(
        "---\nname: ship\ndescription: Use when shipping.\nmetadata:\n  corsia-data: corsia.yaml\n"
        "  corsia-format: \"1\"\n---\n\n## Draft\nWrite it.\n\n## Notes\nNone.\n", encoding="utf-8")
    (skill / "corsia.yaml").write_text(
        "handler: {kind: instruction}\nworkflow:\n  steps:\n"
        "    - {id: draft, title: Draft, required: true, check: Written, instruction: '## Draft'}\n",
        encoding="utf-8")
    monkeypatch.setattr("core.lesson_delivery.START_TOKEN_CAP", 225)
    return _stage(world, _answer(
        "skill_file", trial=TRIAL, text="Read the source before stating a fact. " * 14,
        target_file=str((skill / "SKILL.md").relative_to(world.workspace)), target_section=section,
    ))


@pytest.mark.parametrize("target", CLOSED)
def test_a_trial_says_nothing_about_a_skill_the_agent_cannot_open(named, monkeypatch, target):
    from infra.continuity_store import ContinuityError

    replies = []
    for section in ("Draft", "Notes"):
        with pytest.raises(ContinuityError, match="could not be read") as refused:
            _aimed_at_a_skill(named, monkeypatch, target, section)
        replies.append(str(refused.value))

    assert replies[0] == replies[1]


def test_a_trial_aimed_at_a_skill_the_agent_can_open_is_still_budgeted_by_its_steps(named, monkeypatch):
    assert _aimed_at_a_skill(named, monkeypatch, "own_project", "Draft")["hold"] == "over-budget"
    assert _aimed_at_a_skill(named, monkeypatch, "own_project", "Notes")["hold"] is None


HELD = {"trial": {**TRIAL, "boundary": None}}


def _linked_capture(world, shape: str, target: str) -> Path:  # noqa: F811
    """Put a link where entry 1's held lesson is kept; return the folder it leads to."""
    from core.lesson_files import capture_path
    from core.lesson_trials import lesson_id

    away = world.targets[target].parent / "away"
    away.mkdir()
    path = capture_path(world.scopes["thread"].resolve(), lesson_id(ALPHA_AGENT, 0, 1))
    if shape == "folder":
        path.parent.parent.mkdir(parents=True, exist_ok=True)
        path.parent.symlink_to(away)
    else:
        (away / "kept.md").write_text(MARK, encoding="utf-8")
        _link(path.parent, path.name, away / "kept.md")
    return away


@pytest.mark.parametrize("target", CLOSED)
@pytest.mark.parametrize("shape", ["folder", "file"])
def test_a_held_lesson_is_not_kept_behind_a_link_the_agent_cannot_open(folders, shape, target):
    from infra.continuity_store import ContinuityError

    away = _linked_capture(folders, shape, target)

    with pytest.raises(ContinuityError, match="can't change") as refused:
        _stage(folders, _answer("skill_file", **HELD))

    assert str(away) not in str(refused.value)


def test_a_held_lesson_behind_a_link_the_agent_can_open_is_still_kept(folders):
    _linked_capture(folders, "folder", "own_project")

    assert _stage(folders, _answer("skill_file", **HELD))["hold"] == "no-selective-trigger"


@pytest.mark.parametrize("shape", ["folder", "file"])
def test_the_worker_does_not_keep_a_held_lesson_behind_a_link_made_after_the_answer(
    folders, monkeypatch, shape,
):
    away = _linked_capture(folders, shape, "other_project")
    before = {path: path.read_bytes() for path in away.iterdir()}

    settled = _work(monkeypatch, _answer("skill_file", **HELD))

    assert settled == [("unplaced", "closed-link")]
    assert {path: path.read_bytes() for path in away.iterdir()} == before


def _linked_reference(world, shape: str, target: str) -> Path:  # noqa: F811
    """Make the agent's reference folder a link, or put one in it; return its listed file."""
    away = world.targets[target].parent / "away"
    away.mkdir()
    (away / "private-title.md").write_text(MARK, encoding="utf-8")
    reference = world.scopes["project"] / "shared" / "ref"
    reference.parent.mkdir(parents=True, exist_ok=True)
    if shape == "folder":
        reference.symlink_to(away)
    else:
        _link(reference, "private-title.md", away / "private-title.md")
        (reference / "own.md").write_text("own", encoding="utf-8")
    world.db.execute(
        "UPDATE threads SET agent_paths=? WHERE id=?", (json.dumps(["shared/ref"]), ALPHA_AGENT))
    world.db.commit()
    return reference / "private-title.md"


@pytest.mark.parametrize("target", [*CLOSED, "own_project"])
@pytest.mark.parametrize("shape", ["folder", "file"])
def test_the_lesson_review_lists_only_reference_files_the_agent_can_open(folders, shape, target):
    from core.placement_answer import thread_place
    from core.placement_decide import destination_texts

    _linked_reference(folders, shape, target)

    listed = destination_texts(thread_place(folders.db, ALPHA_AGENT), db=folders.db).get("reference_files", [])

    assert ("private-title.md" in str(listed)) == (target == "own_project")
    assert ("own.md" in str(listed)) == (shape == "file")


@pytest.mark.parametrize("target", [*CLOSED, "own_project"])
def test_a_quote_counts_only_from_a_reference_file_the_agent_can_open(folders, target):
    from core.placement_receipt import NotThere, verify

    file = _linked_reference(folders, "folder", target)

    if target == "own_project":
        assert verify(folders.db, ALPHA_AGENT, str(file), MARK)
        return
    with pytest.raises(NotThere) as refused:
        verify(folders.db, ALPHA_AGENT, str(file), MARK)
    assert "away" not in str(refused.value)


# A lesson is saved, not only read: a place the agent may read but not change is closed to it.

READ_ONLY = ["managed", "checkout"]


@pytest.fixture
def read_only(folders, monkeypatch):
    """The folders, plus one CORSIA manages and one inside a protected repository checkout."""
    import subprocess

    monkeypatch.setattr("tools.sandbox_config.WORKSPACE", folders.workspace)
    checkout = folders.workspace / "projects" / "alpha" / "source" / "repo"
    folders.targets = {
        "managed": folders.workspace / ".corsia" / "context" / "doc.md",
        "checkout": checkout / "notes" / "doc.md",
    }
    for target in folders.targets.values():
        target.parent.mkdir(parents=True)
        target.write_text(MARK, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    folders.db.execute(
        "INSERT INTO project_repo_policies(project_id,repo_name,repo_path,protect_base_checkout) "
        "VALUES ('id-alpha','repo',?,1)", (str(checkout.resolve()),))
    folders.db.commit()
    return folders


@pytest.mark.parametrize("target", READ_ONLY)
def test_a_linked_context_file_the_agent_may_only_read_still_loads(read_only, target):
    _link(read_only.scopes["thread"] / "context", "note.md", read_only.targets[target])

    assert _loaded(_collect(read_only))


@pytest.mark.parametrize("target", READ_ONLY)
@pytest.mark.parametrize("shape", SHAPES)
def test_a_lesson_is_not_placed_where_the_agent_may_only_read(read_only, monkeypatch, shape, target):
    from infra.continuity_store import ContinuityError

    file = _linked_destination(read_only, shape, target, "short\n")
    before = file.read_bytes()

    with pytest.raises(ContinuityError, match="can't change; choose another"):
        _stage(read_only, _answer(shape))
    assert _work(monkeypatch, _answer(shape)) == [("unplaced", "closed-link")]
    assert file.read_bytes() == before


def test_a_lesson_is_placed_in_a_checkout_that_is_not_protected(read_only):
    read_only.db.execute("UPDATE project_repo_policies SET protect_base_checkout=0")
    read_only.db.commit()
    _linked_destination(read_only, "context_folder", "checkout", "short\n")

    assert _stage(read_only, _answer("context_folder"))


@pytest.mark.parametrize("shape", ["context_folder", "skill_folder"])
def test_the_worker_saves_no_lesson_in_a_folder_linked_outside_the_workspace(
    folders, monkeypatch, tmp_path_factory, shape,
):
    from core import placement_worker

    write = placement_worker.outcomes.write
    folders.targets["outside"] = tmp_path_factory.mktemp("elsewhere") / "doc.md"
    file = _linked_destination(folders, shape, "outside", "short\n")
    before = file.read_bytes()

    settled = _work(monkeypatch, _answer(shape), write=write)

    assert [how[0] for how in settled] == ["unplaced"]
    assert file.read_bytes() == before


@pytest.mark.parametrize("target", READ_ONLY)
@pytest.mark.parametrize("shape", ["folder", "file"])
def test_a_held_lesson_is_not_kept_where_the_agent_may_only_read(read_only, monkeypatch, shape, target):
    from infra.continuity_store import ContinuityError

    away = _linked_capture(read_only, shape, target)
    before = {path: path.read_bytes() for path in away.iterdir()}

    with pytest.raises(ContinuityError, match="can't change"):
        _stage(read_only, _answer("skill_file", **HELD))
    assert _work(monkeypatch, _answer("skill_file", **HELD)) == [("unplaced", "closed-link")]
    assert {path: path.read_bytes() for path in away.iterdir()} == before


@pytest.mark.parametrize("target", READ_ONLY)
def test_a_lesson_does_not_join_an_earlier_trial_the_agent_may_only_read(read_only, monkeypatch, target):
    assert _matching_trials(read_only, monkeypatch, "trial", "skill_folder", target) == []
