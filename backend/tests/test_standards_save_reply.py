"""The line a save of a standards file adds to the agent's reply, in each of its four forms.

Saves go through the real file tools with nothing mocked between the tool and the registry: the
workspace, the agent's workflows, the registry's owner and the locality read are all the product's.
Only the path gate is opened, as the composed standards probe does.
"""
import json
import subprocess
from pathlib import Path

import pytest

from infra.database import get_db
from registry import service as registry_service
from tests.event_routing_helpers import mk_thread
from tests.project_ref_helpers import select_workspace
from tests.skill_sidecar_helpers import POINTER
from tests.test_alignment_backdoor_routes import world  # noqa: F401  (fixture)
from tests.test_shared_document_ownership import ownership_scope  # noqa: F401  (fixture)
from tools.filesystem_edit import EditFileTool, MultiEditTool
from tools.filesystem_rw import WriteFileTool

pytestmark = pytest.mark.asyncio

REASON = "A correction about care"


@pytest.fixture(autouse=True)
def _open_paths(monkeypatch):
    from tools import filesystem_edit, filesystem_rw, host_access_gate
    from tools.filesystem_gate import AuthorizedPath

    async def allow_file_action(**_kwargs):
        return host_access_gate.HostActionAuthorization()

    async def allow_file_path(*, params, **_kwargs):
        return AuthorizedPath(Path(params["path"]), reviewed=False)

    monkeypatch.setattr(host_access_gate, "authorize_host_action", allow_file_action)
    monkeypatch.setattr(filesystem_rw, "_resolve_path_for_action", allow_file_path)
    monkeypatch.setattr(filesystem_edit, "_resolve_path_for_action", allow_file_path)


def _workspace(tmp_path, monkeypatch, *workflows) -> Path:
    """A fresh workspace holding these workflow skills, as an install's own workspace would."""
    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir(parents=True)
    for name in workflows:
        _skill(workspace, name)
    _commit(workspace)
    select_workspace(monkeypatch, workspace)
    monkeypatch.setattr(registry_service, "get_allowed_dirs_rw", lambda **_kwargs: [workspace])
    return workspace


def _skill(workspace: Path, name: str) -> None:
    """One workflow skill in a workspace, valid enough to be among its agents' workflows."""
    folder = workspace / "skills" / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Workflow {name}\n{POINTER}---\n# {name}\n\n## Only\nDo it.\n",
        encoding="utf-8")
    (folder / "corsia.yaml").write_text(
        "handler: {kind: instruction}\nworkflow:\n  steps:\n"
        "    - {id: only, title: Only it, required: true, check: It is done, instruction: '## Only',"
        " difficulty: {default: standard}}\n", encoding="utf-8")


def _register(owner: str, path: Path) -> None:
    """Record ``path`` to ``owner``, the way the registry does when a thread creates a file."""
    db = get_db()
    try:
        registry_service.register_write_strict(owner, str(path), db=db)
        db.commit()
    finally:
        db.close()


def _standards_folder(root: Path) -> Path:
    """A scope root's shared standards folder, indexed, so the registry takes the category."""
    folder = root / "shared" / "standards"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "INDEX.md").write_text("# Standards\n", encoding="utf-8")
    return folder


def _commit(workspace: Path) -> None:
    """Put the workspace under Git, the way an install's workspace is: skills are read from it."""
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    subprocess.run(["git", "add", "."], cwd=workspace, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "skills"],
        cwd=workspace, check=True,
    )


def _own_standards(workspace, agent, name):
    """The standards folder of ``agent``'s own scope, with ``name.md`` in it."""
    folder = workspace / ".threads" / agent / "shared" / "standards"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{name}.md"


def _line(result: str) -> str | None:
    """The standards line a reply carries: the key of a receipt, the last block of a plain reply."""
    if result.startswith("{"):
        return json.loads(result).get("standards_check")
    return result.split("\n\n")[-1] if "\n\n" in result else None


def _workflows(lead: str) -> str:
    """Every workflow ``lead`` can run, as the line lists them: CORSIA's own with the workspace's.

    Read from the product so that a workflow CORSIA ships later does not fail these tests; the
    sentences around the list stay written out.
    """
    from tools.workflow_owners import thread_workflow_owners

    db = get_db()
    try:
        names = sorted(thread_workflow_owners(lead, db))
    finally:
        db.close()
    assert "ship" in names and "general-work" in names, names
    return ", ".join(names)


async def _save(workspace, path, text, agent, **extra):
    return await WriteFileTool(workspace=workspace).execute(
        str(path), text, _thread_id=agent, reason=REASON, **extra)


@pytest.fixture
def own(isolated_db, tmp_path, monkeypatch):
    """``(workspace, agent)``: a workspace holding ``ship`` and ``tidy``, and one agent in it."""
    workspace = _workspace(tmp_path, monkeypatch, "ship", "tidy")
    return workspace, mk_thread("own-agent")


async def test_a_file_named_for_a_workflow_it_can_run_says_so(own):
    workspace, agent = own
    path = _own_standards(workspace, agent, "ship")

    first = await _save(workspace, path, "Be careful.\n", agent)

    assert _line(first) == 'This file is a standard of your workflow "ship".'
    again = await _save(workspace, path, "Be even more careful.\n", agent)
    assert _line(again) == 'This file is a standard of your workflow "ship".'


async def test_a_name_no_workflow_uses_lists_every_one(own):
    workspace, agent = own
    path = _own_standards(workspace, agent, "shipp")

    saved = await _save(workspace, path, "Be careful.\n", agent)

    assert _line(saved) == (
        'Nothing uses this name yet: none of your workflows is named "shipp", so no agent is handed '
        f"this file. Your workflows: {_workflows(agent)}. "
        "If you meant one of those, that workflow's standard may already hold lines: "
        "read it before you write to it."
    )
    assert "ship, tidy." in _line(saved)


async def test_a_local_only_chat_is_told_the_names_without_the_offer(own):
    workspace, agent = own
    db = get_db()
    try:
        db.execute("UPDATE threads SET local_only=1 WHERE id=?", (agent,))
        db.commit()
    finally:
        db.close()
    path = _own_standards(workspace, agent, "shipp")

    saved = await _save(workspace, path, "Be careful.\n", agent)

    assert _line(saved) == (
        'Nothing uses this name yet: none of your workflows is named "shipp", so no agent is handed '
        f"this file. Your workflows: {_workflows(agent)}."
    )


async def test_a_workflow_list_that_cannot_be_read_says_so(own, monkeypatch):
    workspace, agent = own
    path = _own_standards(workspace, agent, "ship")

    def refuse(*_args, **_kwargs):
        raise RuntimeError("the workflows cannot be read")

    monkeypatch.setattr("tools.workflow_owners.thread_workflow_owners", refuse)
    saved = await _save(workspace, path, "Be careful.\n", agent)

    assert _line(saved) == (
        'CORSIA could not check whether a workflow uses the name "ship", '
        "so it can't tell whether agents are handed this file. "
        "A standard under another name may already hold lines: read it before you write to it."
    )
    assert path.read_text() == "Be careful.\n"


async def test_an_owner_that_cannot_be_recorded_says_so(own, monkeypatch):
    """The save stands, and the line does not name a standard whose owner was never recorded."""
    workspace, agent = own
    path = _own_standards(workspace, agent, "ship")

    def refuse(*_args, **_kwargs):
        raise RuntimeError("the registry is unreachable")

    monkeypatch.setattr("registry.instruction_owners.ensure_owner", refuse)
    saved = await _save(workspace, path, "Be careful.\n", agent)

    assert saved.startswith("Successfully wrote "), saved
    assert _line(saved) == (
        'CORSIA could not check whether a workflow uses the name "ship", '
        "so it can't tell whether agents are handed this file. "
        "A standard under another name may already hold lines: read it before you write to it."
    )
    assert path.read_text() == "Be careful.\n"


async def test_a_refused_save_of_a_standards_file_carries_no_line(own):
    workspace, agent = own
    path = _own_standards(workspace, agent, "ship")
    await _save(workspace, path, "Be careful.\n", agent)

    refused = await _save(workspace, path, "Mine now.\n", mk_thread("other-agent"))

    assert refused.startswith("Error"), refused
    assert "workflow" not in refused
    assert path.read_text() == "Be careful.\n"


async def test_an_edit_and_several_edits_each_carry_it(own):
    workspace, agent = own
    edited = _own_standards(workspace, agent, "ship")
    edited.write_text("Be careful.\n")
    several = _own_standards(workspace, agent, "tidy")
    several.write_text("Read it twice.\n")

    first = await EditFileTool(workspace=workspace).execute(
        str(edited), "careful.", "careful indeed.", _thread_id=agent, reason=REASON)
    second = await MultiEditTool(workspace=workspace).execute(
        str(several),
        edits=[{"old_string": "Read it", "new_string": "Read it well"},
               {"old_string": "twice.", "new_string": "twice over."}],
        _thread_id=agent, reason=REASON)

    assert _line(first) == 'This file is a standard of your workflow "ship".'
    assert _line(second) == 'This file is a standard of your workflow "tidy".'


SHARED_ARGS = dict(description="Standards for shipping", update_trigger="When a correction lands")
COULD_NOT_CHECK = (
    'CORSIA could not check whether a workflow uses the name "{name}", '
    "so it can't tell whether agents are handed this file. "
    "A standard under another name may already hold lines: read it before you write to it."
)


async def test_nothing_else_is_told(own):
    """A file that is not a standards file, and a save that was refused, carry no line."""
    workspace, agent = own
    plain = workspace / ".threads" / agent / "notes" / "draft.md"

    saved = await WriteFileTool(workspace=workspace).execute(
        str(plain), "Nothing yet.\n", _thread_id=agent)
    refused = await WriteFileTool(workspace=workspace).execute(
        str(workspace / "notes" / "draft.md"), "Nothing yet.\n", _thread_id=agent)

    assert saved.startswith("Successfully wrote ") and _line(saved) is None
    assert refused.startswith("Error") and _line(refused) is None


async def test_a_save_through_the_open_document_carries_no_line(
    ownership_scope, tmp_path, monkeypatch):
    """A limit of this change: a standards file the person has open is saved by the open document's
    own route, which adds no line. The same save with the document closed carries one."""
    from doceditor.live_runtime import LiveDocuments
    from tools.filesystem_rw import ReadFileTool, WriteFileTool

    workspace = ownership_scope["workspace"].resolve()
    path = _standards_folder(ownership_scope["root"]) / "ship.md"
    path.write_text("Be careful.\n", encoding="utf-8")
    _register(ownership_scope["owner"], path)
    db = get_db()
    try:
        artifact = db.execute("SELECT id FROM artifact_identities WHERE path=?", (str(path),)).fetchone()[0]
        state = Path(db.execute("PRAGMA database_list").fetchone()[2])
    finally:
        db.close()

    manager = LiveDocuments(tmp_path / "live", workspace=workspace, db_path=state)
    monkeypatch.setattr("doceditor.live_runtime._manager", manager)
    entry = await manager.open(artifact, path)
    context = {"_thread_id": ownership_scope["owner"], "_thread_project_id": "project-alpha"}
    try:
        await ReadFileTool(workspace=workspace).execute(str(path), **context)
        result = await WriteFileTool(workspace=workspace).execute(
            str(path), "Be careful indeed.\n", **context)

        assert not result.startswith("Error"), result
        assert json.loads(result)["live_document"] is True, result
        assert "standards_check" not in result
    finally:
        await manager.close()
    closed = await WriteFileTool(workspace=workspace).execute(str(path), "Be careful again.\n", **context)
    assert json.loads(closed)["standards_check"] == COULD_NOT_CHECK.format(name="ship"), closed


async def test_a_file_owned_by_another_thread_is_not_a_standard(world):
    """Form B, where the conductor may still edit: the file's owner is not one the workflow takes."""
    _skill(world, "ship")
    path = _standards_folder(world) / "ship.md"
    path.write_text("Be careful.\n")
    _register("agent-a", path)

    saved = await _save(world, path, "Be even more careful.\n", "lead", **SHARED_ARGS)

    assert json.loads(saved)["standards_check"] == (
        "This workspace's workflow \"ship\" exists, but this file is not one of its standards as it "
        "stands: its registered owner is not that workflow's owner. No agent is handed it."
    )


async def test_the_workspaces_own_file_uses_the_workspaces_words(world):
    _skill(world, "ship")
    path = _standards_folder(world) / "ship.md"

    saved = await _save(world, path, "Be careful.\n", "lead", **SHARED_ARGS)

    assert json.loads(saved)["standards_check"] == (
        "This file is a standard of this workspace's workflow \"ship\"."
    )


async def test_a_projects_file_uses_the_projects_words(world):
    _skill(world, "ship")
    folder = _standards_folder(world / "projects" / "alpha")
    matching = await _save(
        world, folder / "ship.md", "Be careful.\n", "cond", _thread_project_id="alpha", **SHARED_ARGS)
    unmatched = await _save(
        world, folder / "client-letters.md", "Write it twice.\n", "cond",
        _thread_project_id="alpha", **SHARED_ARGS)

    assert json.loads(matching)["standards_check"] == (
        "This file is a standard of this project's workflow \"ship\"."
    )
    assert json.loads(unmatched)["standards_check"] == COULD_NOT_CHECK.format(name="client-letters")


async def test_a_project_with_no_lead_cannot_be_checked(world):
    """With nobody leading the file's place there is no list of workflows to check the name against."""
    from infra.conductor import set_scope_coordinator
    from registry.instruction_owners import classify
    from tools.file_write_completion import _standards_line

    _skill(world, "ship")
    path = _standards_folder(world / "projects" / "alpha") / "ship.md"
    await _save(world, path, "Be careful.\n", "cond", _thread_project_id="alpha", **SHARED_ARGS)
    db = get_db()
    try:
        assert set_scope_coordinator("alpha", None, db=db)
        db.commit()
        form, line = _standards_line(
            classify(path, workspace=world, db=db), thread_id="cond", db=db, repaired=True)
    finally:
        db.close()

    assert form == "not_checked"
    assert line == (
        'CORSIA could not check whether a workflow uses the name "ship", '
        "so it can't tell whether agents are handed this file. "
        "A standard under another name may already hold lines: read it before you write to it."
    )


async def test_a_shared_name_the_lead_cannot_run_is_not_called_unused(world):
    """Only the lead's workflows are compared with a shared file's name, and that is not every
    workflow that can use it: a step is handed a shared file under its own workflow's name
    whichever agent there owns the step. So the save says it could not check, never that nobody
    is handed the file."""
    from registry.instruction_owners import InstructionFile, is_allowed_owner, recorded_owner

    _skill(world, "ship")
    in_project = _standards_folder(world / "projects" / "alpha") / "client-letters.md"
    in_workspace = _standards_folder(world) / "client-letters.md"

    project = await _save(
        world, in_project, "Write it twice.\n", "cond", _thread_project_id="alpha", **SHARED_ARGS)
    workspace = await _save(world, in_workspace, "Write it twice.\n", "lead", **SHARED_ARGS)

    for saved in (project, workspace):
        assert json.loads(saved)["standards_check"] == COULD_NOT_CHECK.format(name="client-letters")
    # The owner check a step start makes for a step of any workflow named "client-letters" there
    # (core.step_standards.resolve_files): it passes, so such a step would be handed the file.
    db = get_db()
    try:
        file = InstructionFile(in_project, "project", "alpha", "alpha", "client-letters")
        assert is_allowed_owner(recorded_owner(in_project, db=db), file, db=db)
    finally:
        db.close()


async def test_a_save_into_another_agents_folder_carries_no_line(world):
    """The line speaks of "your workflow". Saved by someone else, it would name workflows that are
    not the reader's, so the reply is the write's own."""
    _skill(world, "ship")
    path = _own_standards(world, "agent-a", "ship")

    saved = await _save(world, path, "Be careful.\n", "lead")

    assert not saved.startswith("Error"), saved
    assert path.read_text() == "Be careful.\n"
    assert "workflow" not in saved, saved


@pytest.fixture
def events(monkeypatch):
    """Every product event a save emits, as ``(category, action, thread_id, properties)``."""
    from infra import product_events

    seen: list[tuple] = []

    def emit(category, action, *, thread_id=None, user_id=None, properties=None):
        seen.append((category, action, thread_id, dict(properties or {})))

    monkeypatch.setattr(product_events, "emit_product_event", emit)
    return seen


def _line_events(events) -> list[tuple]:
    return [event for event in events if event[0] == "standards_save"]


async def test_each_form_of_the_line_is_counted_once_with_no_name_or_path(own, events):
    workspace, agent = own

    await _save(workspace, _own_standards(workspace, agent, "ship"), "Be careful.\n", agent)
    await _save(workspace, _own_standards(workspace, agent, "shipp"), "Be careful.\n", agent)

    assert _line_events(events) == [
        ("standards_save", "line", agent, {"outcome": "standard", "scope": "agent"}),
        ("standards_save", "line", agent, {"outcome": "unused_name", "scope": "agent"}),
    ]


async def test_a_shared_files_forms_are_counted_with_their_place(world, events):
    _skill(world, "ship")
    mismatched = _standards_folder(world) / "ship.md"
    mismatched.write_text("Be careful.\n")
    _register("agent-a", mismatched)
    unknown = _standards_folder(world / "projects" / "alpha") / "client-letters.md"

    await _save(world, mismatched, "Be even more careful.\n", "lead", **SHARED_ARGS)
    await _save(world, unknown, "Write it twice.\n", "cond", _thread_project_id="alpha", **SHARED_ARGS)

    assert _line_events(events) == [
        ("standards_save", "line", "lead", {"outcome": "owner_mismatch", "scope": "workspace"}),
        ("standards_save", "line", "cond", {"outcome": "not_checked", "scope": "project"}),
    ]


async def test_a_save_with_no_line_is_not_counted(own, events):
    workspace, agent = own

    await WriteFileTool(workspace=workspace).execute(
        str(workspace / ".threads" / agent / "notes" / "draft.md"), "Nothing yet.\n", _thread_id=agent)

    assert _line_events(events) == []


async def test_a_count_that_fails_leaves_the_save_and_its_line(own, monkeypatch):
    from infra import product_events

    def refuse(*_args, **_kwargs):
        raise RuntimeError("the event store is closed")

    monkeypatch.setattr(product_events, "emit_product_event", refuse)
    workspace, agent = own
    path = _own_standards(workspace, agent, "ship")

    saved = await _save(workspace, path, "Be careful.\n", agent)

    assert _line(saved) == 'This file is a standard of your workflow "ship".'
    assert path.read_text() == "Be careful.\n"


@pytest.fixture
def probe(monkeypatch):
    """What a save's reads see: whether the guidance lock is held when each one runs.

    Each read asks for the lock itself without waiting, on its own open file, as another process's
    save would. ``held`` lists the reads made while the saved-file line is built, each with whether
    the lock was held; ``line_reads`` counts the workflow reads among them. ``reads`` lists whether
    the lock was held at every workflow read of the save, the check of who may create it included.
    """
    import fcntl
    import os

    from infra import guidance_git
    from registry import instruction_owners
    from tools import file_write_completion, workflow_owners

    seen = {"locks": 0, "held": [], "reads": [], "line_reads": 0, "in_line": False}
    lock_files: list[Path] = []
    real = {
        "acquire": guidance_git._acquire,
        "workflows": workflow_owners.thread_workflow_owners,
        "owner": instruction_owners.ensure_owner,
        "line": file_write_completion.saved_file_line,
    }

    def acquire(repo, directory=None):
        lock_files.append((directory or guidance_git.git_dir(repo)) / guidance_git._LOCK_NAME)
        seen["locks"] += 1
        return real["acquire"](repo, directory)

    def held() -> bool:
        for lock in lock_files:
            handle = os.open(lock, os.O_RDWR)
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(handle, fcntl.LOCK_UN)
            except BlockingIOError:
                return True
            finally:
                os.close(handle)
        return False

    def workflows(*args, **kwargs):
        seen["reads"].append(held())
        if seen["in_line"]:
            seen["held"].append(("workflows", held()))
            seen["line_reads"] += 1
        return real["workflows"](*args, **kwargs)

    def owner(*args, **kwargs):
        if seen["in_line"]:
            seen["held"].append(("owner", held()))
        return real["owner"](*args, **kwargs)

    def line(*args, **kwargs):
        seen["in_line"] = True
        try:
            return real["line"](*args, **kwargs)
        finally:
            seen["in_line"] = False

    monkeypatch.setattr(guidance_git, "_acquire", acquire)
    monkeypatch.setattr(workflow_owners, "thread_workflow_owners", workflows)
    monkeypatch.setattr(instruction_owners, "ensure_owner", owner)
    monkeypatch.setattr(file_write_completion, "saved_file_line", line)
    return seen


async def test_a_shared_files_workflows_are_read_after_the_guidance_lock(world, probe):
    """The save takes the lock every process's history waits on; the line's reads run once it is free."""
    _skill(world, "ship")
    path = _standards_folder(world / "projects" / "alpha") / "ship.md"

    saved = await _save(world, path, "Be careful.\n", "cond", _thread_project_id="alpha", **SHARED_ARGS)

    assert json.loads(saved)["standards_check"] == "This file is a standard of this project's workflow \"ship\"."
    assert probe["locks"] >= 1, probe
    assert probe["held"] == [("workflows", False)], probe


@pytest.mark.parametrize("project", ["alpha", None])
async def test_who_may_create_a_shared_file_is_decided_before_the_guidance_lock(world, probe, project):
    """The first save reads the lead's workflows twice, to choose who may create the file and for the
    line, and neither read holds up another save. A later save has no creator to choose."""
    _skill(world, "ship")
    root, lead = (world / "projects" / project, "cond") if project else (world, "lead")
    path = _standards_folder(root) / "ship.md"
    scope = {"_thread_project_id": project} if project else {}

    saved = await _save(world, path, "Be careful.\n", lead, **scope, **SHARED_ARGS)

    assert "is a standard of" in json.loads(saved)["standards_check"]
    assert probe["locks"] >= 1, probe
    assert probe["reads"] == [False, False], probe
    probe["reads"].clear()

    await _save(world, path, "Be more careful.\n", lead, **scope, **SHARED_ARGS)

    assert probe["reads"] == [False], probe


async def test_a_file_its_creator_may_not_own_is_still_refused(world, probe):
    """The check answers from the workflows read before the lock: a workflow with an owner keeps its
    standards file from being created by anyone else."""
    _skill(world, "ship")
    sidecar = world / "skills" / "ship" / "corsia.yaml"
    sidecar.write_text(sidecar.read_text().replace("workflow:\n", "workflow:\n  owner: agent-a\n"))
    path = _standards_folder(world) / "ship.md"

    saved = await _save(world, path, "Be careful.\n", "lead", **SHARED_ARGS)

    assert saved.startswith("Error: `shared/standards/ship.md` is an instruction file"), saved
    assert "Ask Agent A to take it on" in saved
    assert not path.exists()
    assert probe["reads"] == [False], probe


def _after_first_read(monkeypatch, change) -> list[str]:
    """Run ``change`` once a save has read a lead's workflows, before it uses them; the leads it read."""
    from tools import workflow_owners

    real, leads = workflow_owners.thread_workflow_owners, []

    def read(lead, db):
        found = real(lead, db)
        leads.append(lead)
        if len(leads) == 1:
            change()
        return found

    monkeypatch.setattr(workflow_owners, "thread_workflow_owners", read)
    return leads


async def test_an_owner_named_after_the_read_decides_who_may_create_the_file(world, probe, monkeypatch):
    """Another save can give the workflow an owner while this one waits for the lock. The check goes by
    the new owner, and reads the workflows again with the lock free."""
    _skill(world, "ship")
    sidecar = world / "skills" / "ship" / "corsia.yaml"
    owned = sidecar.read_text().replace("workflow:\n", "workflow:\n  owner: agent-a\n")
    leads = _after_first_read(monkeypatch, lambda: sidecar.write_text(owned))
    path = _standards_folder(world) / "ship.md"

    saved = await _save(world, path, "Be careful.\n", "lead", **SHARED_ARGS)

    assert saved.startswith("Error: `shared/standards/ship.md` is an instruction file"), saved
    assert "Ask Agent A to take it on" in saved
    assert not path.exists()
    assert leads == ["lead", "lead"]
    assert probe["reads"] == [False, False], probe


async def test_a_lead_replaced_after_the_read_is_judged_by_its_own_workflows(world, probe, monkeypatch):
    """The workflows read for the old lead are never used for the new one."""
    from infra.conductor import WORKSPACE_SCOPE, set_scope_coordinator

    def replace_lead():
        db = get_db()
        try:
            assert set_scope_coordinator(WORKSPACE_SCOPE, "agent-a", db=db)
            db.commit()
        finally:
            db.close()

    _skill(world, "ship")
    leads = _after_first_read(monkeypatch, replace_lead)
    path = _standards_folder(world) / "ship.md"

    saved = await _save(world, path, "Be careful.\n", "lead", **SHARED_ARGS)

    assert saved.startswith("Error: `shared/standards/ship.md` is an instruction file"), saved
    assert "Ask Agent A to take it on" in saved
    assert not path.exists()
    assert leads == ["lead", "agent-a"]
    assert probe["reads"] == [False, False], probe


async def test_a_workflow_whose_skill_file_is_a_link_is_read_once_to_choose_the_creator(world, monkeypatch):
    """A SKILL.md can be a link into another folder, with its corsia.yaml beside the link. The check
    under the lock finds it as the read did, so with nothing edited the save doesn't start again."""
    from tools import workflow_owners

    _skill(world, "ship")
    found, target = world / "skills" / "ship" / "SKILL.md", world / "elsewhere" / "SKILL.md"
    target.parent.mkdir()
    found.rename(target)
    found.symlink_to(target)
    real, leads = workflow_owners.thread_workflow_owners, []

    def read(lead, db):
        leads.append(lead)
        assert len(leads) < 4, "the save keeps starting again"
        return real(lead, db)

    monkeypatch.setattr(workflow_owners, "thread_workflow_owners", read)
    path = _standards_folder(world) / "ship.md"

    saved = await _save(world, path, "Be careful.\n", "lead", **SHARED_ARGS)

    assert not saved.startswith("Error"), saved
    assert "is a standard of" in json.loads(saved)["standards_check"]
    assert path.read_text() == "Be careful.\n"
    assert leads == ["lead", "lead"]  # to choose the creator, then for the line


async def test_a_save_whose_creator_is_not_checked_reads_no_workflows_to_land(world, monkeypatch):
    """The workspace's lead may write in a project's folder unchecked, so skills that can't be read
    cost it only the line, never the save."""
    from tools import workflow_owners

    leads = []

    def unreadable(lead, _db):
        leads.append(lead)
        raise RuntimeError("skills could not be read")

    monkeypatch.setattr(workflow_owners, "thread_workflow_owners", unreadable)
    path = _standards_folder(world / "projects" / "alpha") / "ship.md"

    saved = await _save(world, path, "Be careful.\n", "lead", **SHARED_ARGS)

    assert not saved.startswith("Error"), saved
    assert path.read_text() == "Be careful.\n"
    assert 'CORSIA could not check whether a workflow uses the name "ship"' in saved
    assert leads == ["cond"]  # the line's read, after the save landed


async def test_an_own_files_reads_never_hold_the_guidance_lock(own, probe):
    """An agent's own file: the owner is recorded and the workflows read with no lock held.

    The first save reads the workflows twice, once to choose the file's owner and once for the
    line; every later save reads them once.
    """
    workspace, agent = own
    path = _own_standards(workspace, agent, "ship")

    saved = await _save(workspace, path, "Be careful.\n", agent)

    assert _line(saved) == 'This file is a standard of your workflow "ship".'
    assert ("owner", False) in probe["held"] and ("workflows", False) in probe["held"], probe
    assert not [read for read in probe["held"] if read[1]], probe
    probe["line_reads"] = 0

    again = await _save(workspace, path, "Be more careful.\n", agent)

    assert _line(again) == 'This file is a standard of your workflow "ship".'
    assert probe["line_reads"] == 1, probe
    assert not [read for read in probe["held"] if read[1]], probe


async def test_the_line_reads_the_leads_workflows_once(world, probe):
    """One read answers both what the name means and whether the file's owner fits."""
    _skill(world, "ship")
    path = _standards_folder(world / "projects" / "alpha") / "ship.md"
    await _save(world, path, "Be careful.\n", "cond", _thread_project_id="alpha", **SHARED_ARGS)
    probe["line_reads"] = 0

    again = await _save(world, path, "Be more careful.\n", "cond", _thread_project_id="alpha", **SHARED_ARGS)

    assert json.loads(again)["standards_check"] == "This file is a standard of this project's workflow \"ship\"."
    assert probe["line_reads"] == 1, probe
