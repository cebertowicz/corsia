"""The protected shell cannot write shared instruction folders or the person's files in agent folders.

File tools and reviewed host actions keep their own gates; these tests cover the shell
renderers (Seatbelt profile text, a real Seatbelt run where nesting allows, and the
Linux bind list).
"""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from infra.platform_paths import WorkspaceSelection
from tests.linux_sandbox_test_support import linux_sandbox_root  # noqa: F401
from tools.host_path_policy import ProtectedHostPathPolicy
from tools.shell_instruction_deny import (
    SHELL_INSTRUCTION_GUIDANCE, InstructionDenies, ensure_instruction_folders, instruction_deny_paths, person_owned_query,
)

AGENT = "agent-one"
OTHER_AGENT = "agent-two"


@pytest.fixture
def scope(isolated_db, tmp_path, monkeypatch):
    """A workspace with one project, one person-owned and one agent-owned file per agent folder."""
    from infra import config
    from infra.database import get_db
    from registry import service

    workspace = (tmp_path / "workspace").resolve()
    project = workspace / "projects" / "alpha"
    selection = WorkspaceSelection(workspace_id="workspace-stable-id", root=workspace, name="Test")
    monkeypatch.setattr(config, "WORKSPACE", workspace)
    monkeypatch.setattr(config, "WORKSPACE_SELECTION", selection)
    db = get_db()
    db.execute(
        "INSERT INTO projects (id,name,path,status,created_at,updated_at) VALUES (?,?,?,?,?,?)",
        ("project-alpha", "Alpha", "workspace://workspace-stable-id/projects/alpha", "active", "t", "t"),
    )
    files = {
        "workspace_context": workspace / "context" / "PROFILE.md",
        "project_context": project / "context" / "PROJECT.md",
        "project_standard": project / "shared" / "standards" / "WORKFLOW.md",
        "person_priorities": project / ".threads" / AGENT / "context" / "PRIORITIES.md",
        "person_standard": project / ".threads" / AGENT / "shared" / "standards" / "RULES.md",
        "agent_own": project / ".threads" / AGENT / "context" / "RESPONSIBILITY.md",
        "agent_working": project / ".threads" / AGENT / "working" / "note.md",
        "workspace_agent_person": workspace / ".threads" / OTHER_AGENT / "context" / "PRIORITIES.md",
        "ordinary_shared": project / "shared" / "notes" / "plan.md",
        "person_ordinary": project / "shared" / "notes" / "mine.md",
        # The person's, but not instruction files by the file tools' rule: not .md, or a level too deep.
        "person_agent_text": project / ".threads" / AGENT / "context" / "notes.txt",
        "person_agent_nested": project / ".threads" / AGENT / "context" / "old" / "PRIORITIES.md",
    }
    for path in files.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("original")
    for key in ("person_priorities", "person_standard", "workspace_agent_person", "person_ordinary", "project_context",
                "person_agent_text", "person_agent_nested"):
        service.register_write_strict("ui", str(files[key]), db=db)
    for key in ("agent_own", "agent_working", "ordinary_shared"):
        service.register_write_strict(AGENT, str(files[key]), db=db)
    db.commit()
    yield {"workspace": workspace, "project": project, "db": db, **files}
    db.close()


@pytest.fixture
def denies(scope):
    folders, files = instruction_deny_paths(scope["workspace"], scope["db"])
    return folders, files


def _policy(scope, folders, files, tmp_path):
    return ProtectedHostPathPolicy(
        tmp_path / "home", tmp_path / "state", workspace=scope["workspace"],
        instruction=InstructionDenies(folders, files),
    )


def test_inventory_has_shared_folders_and_only_the_persons_agent_files(scope, denies):
    folders, files = denies
    workspace, project = scope["workspace"], scope["project"]
    assert set(folders) == {
        workspace / "context", workspace / "shared" / "standards",
        project / "context", project / "shared" / "standards",
    }
    # The workspace shared/standards folder does not exist yet; it is still listed.
    assert not (workspace / "shared" / "standards").exists()
    assert set(files) == {
        scope["person_priorities"], scope["person_standard"], scope["workspace_agent_person"],
    }
    # An agent's own file, its working files, an ordinary shared file and the person's files in an
    # agent's folder that the file tools don't treat as instruction files are never listed.
    for key in ("agent_own", "agent_working", "ordinary_shared", "person_ordinary", "person_agent_text",
                "person_agent_nested"):
        assert scope[key] not in files


def test_configured_workspace_files_outside_context_are_listed_one_by_one(scope):
    """A configured bootloader file is an instruction file wherever it sits, as the file tools read it."""
    import json

    workspace, db = scope["workspace"], scope["db"]
    names = ["AGENTS.md", "context/PROFILE.md", ".", ".."]
    db.execute("INSERT INTO settings (key, value, updated_at) VALUES ('workspace_context', ?, 't')",
               (json.dumps({"bootloader_files": names}),))
    folders, files = instruction_deny_paths(workspace, db)
    assert workspace / "AGENTS.md" in files
    # One inside context/ is already under the folder deny; the workspace itself and above are never listed.
    assert workspace / "context" / "PROFILE.md" not in files
    assert workspace not in files and workspace.parent not in files


def test_unresolvable_project_adds_no_folders_and_never_raises(scope, monkeypatch):
    """A project folder that does not resolve (here, another selected root) is skipped, as the fence skips it."""
    from infra import config

    other = WorkspaceSelection(workspace_id="other-id", root=scope["workspace"].parent / "elsewhere", name="Other")
    monkeypatch.setattr(config, "WORKSPACE_SELECTION", other)
    folders, files = instruction_deny_paths(scope["workspace"], scope["db"])
    workspace = scope["workspace"]
    assert set(folders) == {workspace / "context", workspace / "shared" / "standards"}
    assert scope["workspace_agent_person"] in files


def test_inventory_is_one_indexed_person_query(scope):
    sql, params = person_owned_query()  # the query the inventory runs, not a copy of it
    plan = scope["db"].execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
    assert any("idx_artifact_registrations_thread" in str(tuple(row)) for row in plan)


_RULE = re.compile(r'^\(deny file-write\*(?: file-link)? \((?P<kind>subpath|literal) "(?P<path>[^"]+)"\)\)$')
_ANY_CASE = re.compile(r'^\(deny file-write\* file-link \(regex #"(?P<pattern>[^"]+)"\)\)$')


def _file_write_denies(profile: str) -> list[tuple[str, Path]]:
    return [(m["kind"], Path(m["path"])) for m in map(_RULE.match, profile.splitlines()) if m]


def _denied(profile: str, path: Path) -> bool:
    """Seatbelt matches the path being opened, renamed or created against each deny."""
    return any(
        path == target or (kind == "subpath" and path.is_relative_to(target))
        for kind, target in _file_write_denies(profile)
    )


def test_seatbelt_profile_denies_invalid_writes_and_allows_valid_ones(scope, denies, tmp_path):
    profile = _policy(scope, *denies, tmp_path).sandbox_rules()
    # Valid: an agent's own folder file and an ordinary shared file.
    for key in ("agent_own", "agent_working", "ordinary_shared", "person_ordinary"):
        assert not _denied(profile, scope[key]), key
    # Invalid: the shared instruction folders, a file not yet created in them, and the person's agent files.
    for key in ("workspace_context", "project_context", "project_standard", "person_priorities",
                "person_standard", "workspace_agent_person"):
        assert _denied(profile, scope[key]), key
    assert _denied(profile, scope["project"] / "context" / "NEW.md")
    assert _denied(profile, scope["workspace"] / "shared" / "standards" / "NEW.md")
    # The folders are denied by subpath, the person's agent files one by one: no folder deny on an agent folder.
    rules = _file_write_denies(profile)
    assert ("subpath", scope["project"] / "context") in rules
    assert ("literal", scope["person_priorities"]) in rules
    assert ("subpath", scope["project"] / ".threads" / AGENT / "context") not in rules


def test_seatbelt_profile_denies_a_missing_folder_made_in_another_case(scope, denies, tmp_path):
    """A case-insensitive volume reads shared/Standards as shared/standards: the deny holds in any case."""
    profile = _policy(scope, *denies, tmp_path).sandbox_rules()
    patterns = [re.compile(m["pattern"]) for m in map(_ANY_CASE.match, profile.splitlines()) if m]
    workspace, project = scope["workspace"], scope["project"]
    for path in (workspace / "shared" / "Standards", workspace / "Shared" / "standards" / "NEW.md",
                 project / "CONTEXT" / "PROJECT.md", str(scope["person_priorities"]).upper()):
        assert any(p.match(str(path)) for p in patterns), path
    for path in (workspace / "shared" / "standards-old", scope["agent_own"], scope["ordinary_shared"]):
        assert not any(p.match(str(path)) for p in patterns), path


def test_seatbelt_profile_pins_every_ancestor_against_a_parent_rename(scope, denies, tmp_path):
    policy = _policy(scope, *denies, tmp_path)
    profile = policy.sandbox_rules()
    for protected in (*denies[0], *denies[1]):
        for ancestor in protected.parents:
            if ancestor.is_relative_to(scope["workspace"]):
                assert _denied(profile, ancestor), (protected, ancestor)
    # A rename moves its source: the project folder and the agent's context folder cannot be renamed away.
    assert _denied(profile, scope["project"])
    assert _denied(profile, scope["person_priorities"].parent)
    # The agent's own working files stay renameable.
    assert not _denied(profile, scope["agent_working"])


def test_file_tool_and_host_gates_are_unchanged(scope, denies, tmp_path):
    policy = _policy(scope, *denies, tmp_path)
    for key in ("project_context", "person_priorities", "agent_own"):
        assert policy.denial(scope[key], for_write=True) is None
        assert policy.ordinary_denial(scope[key], for_write=True) is None
    plain = ProtectedHostPathPolicy(tmp_path / "home", tmp_path / "state", workspace=scope["workspace"])
    assert not plain.instruction.paths
    assert "instruction" not in plain.sandbox_rules()
    assert not _denied(plain.sandbox_rules(), scope["project_context"])


def test_shell_guidance_names_the_rule_for_a_refused_instruction_write(scope, denies, tmp_path):
    policy = _policy(scope, *denies, tmp_path)
    guidance = policy.denial_guidance_for_paths([scope["project_context"]])
    assert guidance == f"{scope['project_context']} — {SHELL_INSTRUCTION_GUIDANCE}"
    assert policy.denial_guidance_for_paths([scope["person_priorities"]])
    assert policy.denial_guidance_for_paths([scope["agent_own"]]) is None
    macos = f"cp: {scope['project_context']}: Operation not permitted"
    assert SHELL_INSTRUCTION_GUIDANCE in policy.denial_guidance_for_output(macos)
    # Any file in an instruction folder is refused, not only instruction files: the wording says so.
    assert policy.denial_guidance_for_paths([scope["project_context"].parent / "draft.txt"])
    assert "instruction folder" in SHELL_INSTRUCTION_GUIDANCE


def test_each_worded_refusal_records_one_event_without_a_path(scope, denies, monkeypatch):
    from infra import product_events

    seen = []
    monkeypatch.setattr(product_events, "emit_product_event",
                        lambda category, action, **kw: seen.append((category, action, kw)))
    instruction = InstructionDenies(*denies)
    assert instruction.refusal(scope["project_context"])
    assert instruction.refusal(scope["person_priorities"])
    assert instruction.refusal(scope["agent_own"]) is None
    assert seen == [
        ("shell_instruction_deny", "refused", {"properties": {"kind": "folder"}}),
        ("shell_instruction_deny", "refused", {"properties": {"kind": "file"}}),
    ]


def test_missing_instruction_folders_are_made_under_an_existing_scope_and_a_failed_one_is_skipped(tmp_path, monkeypatch, caplog):
    scope_root = tmp_path / "project"
    scope_root.mkdir()
    standards = scope_root / "shared" / "standards"  # shared/ is missing too
    no_scope = tmp_path / "gone" / "context"
    ensure_instruction_folders((standards, no_scope))
    assert standards.is_dir()
    assert not no_scope.parent.exists()
    context = scope_root / "context"

    def refuse(self, *args, **kwargs):
        raise PermissionError("read-only volume")

    monkeypatch.setattr(Path, "mkdir", refuse)
    with caplog.at_level("WARNING", logger="tools.shell_instruction_deny"):
        ensure_instruction_folders((context,))  # never raises: one bad folder must not stop every shell
    assert not context.exists()
    assert "could not be created" in caplog.text


def test_linux_read_only_refusal_names_the_path(scope, denies, tmp_path, monkeypatch):
    from tools import host_path_policy

    monkeypatch.setattr(host_path_policy.sys, "platform", "linux")
    policy = _policy(scope, *denies, tmp_path)
    target = scope["project_context"]
    text = f"bash: {target}: Read-only file system"
    assert SHELL_INSTRUCTION_GUIDANCE in policy.denial_guidance_for_output(text, scope["workspace"])
    quoted = f"touch: cannot touch '{target}': Read-only file system"
    assert SHELL_INSTRUCTION_GUIDANCE in policy.denial_guidance_for_output(quoted, scope["workspace"])


def test_envelope_profile_carries_the_denies_for_the_protected_shell_only(scope, tmp_path, monkeypatch):
    from tools import sandbox_config, shell_guard

    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RW", [scope["workspace"]])
    monkeypatch.setattr(shell_guard, "_safehouse_executable", lambda: tmp_path / "safehouse")
    profile = tmp_path / "profile.sb"
    profile.write_text("")
    protected = shell_guard.execution_envelope_profile("true", scope["workspace"], profile, leased=False, thread_id=AGENT)
    leased = shell_guard.execution_envelope_profile("true", scope["workspace"], profile, leased=True, thread_id=AGENT)
    assert _denied(protected, scope["project_context"])
    assert _denied(protected, scope["person_priorities"])
    assert not _denied(protected, scope["agent_own"])
    assert not _denied(leased, scope["project_context"])
    assert not _denied(leased, scope["person_priorities"])


def test_scaffold_creates_the_shared_standards_folders(tmp_path):
    from core.workspace_scaffolding import scaffold_project, scaffold_workspace

    workspace = scaffold_workspace(tmp_path / "workspace")
    assert (workspace / "shared" / "standards").is_dir()
    project = scaffold_project(workspace / "projects" / "beta", name="Beta")
    assert (project / "shared" / "standards").is_dir()
    # Re-running on an older scope that lacks the folder adds it without touching other files.
    shutil.rmtree(workspace / "shared" / "standards")
    scaffold_workspace(workspace)
    assert (workspace / "shared" / "standards").is_dir()


# --- Linux (bubblewrap): asserted on the generated argv; no bwrap runs here ---------------------------------

def _ro_binds(argv: list[str]) -> set[str]:
    return {argv[i + 1] for i, item in enumerate(argv) if item == "--ro-bind"}


def _binds(argv: list[str]) -> dict[str, str]:
    return {argv[i + 1]: item for i, item in enumerate(argv) if item in ("--bind", "--ro-bind")}


def test_linux_argv_binds_the_instruction_paths_read_only(linux_sandbox_root, monkeypatch):  # noqa: F811
    from infra import config, project_repo_policy
    from tools import linux_shell

    home = linux_sandbox_root / "home"
    workspace = home / "work"
    project = workspace / "projects" / "alpha"
    orphan = workspace / "projects" / "beta" / "shared" / "standards"  # its project has no shared/ folder
    unscoped = workspace / "projects" / "gamma" / "context"  # its project folder does not exist
    folders = [workspace / "context", workspace / "shared" / "standards", project / "context",
               project / "shared" / "standards", orphan, unscoped]
    (workspace / "projects" / "beta").mkdir(parents=True)
    for folder in (folders[0], folders[2], folders[3]):  # workspace shared/standards is missing
        folder.mkdir(parents=True)
    (project / "context" / "PROJECT.md").write_text("original")
    own = project / ".threads" / AGENT / "context" / "RESPONSIBILITY.md"
    person = project / ".threads" / AGENT / "context" / "PRIORITIES.md"
    for path in (own, person):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("original")
    for generated in (".corsia/context", ".corsia/skills"):  # absent ones would freeze the workspace itself
        (workspace / generated).mkdir(parents=True)
    (workspace / "shared" / "notes").mkdir(parents=True)
    (workspace / "shared" / "notes" / "plan.md").write_text("original")
    policy = ProtectedHostPathPolicy(home, home / ".local/state/corsia", workspace=workspace,
                                     instruction=InstructionDenies(tuple(folders), (person,)))
    monkeypatch.setattr(linux_shell, "current_protected_host_path_policy", lambda **kw: policy)
    monkeypatch.setattr(linux_shell, "get_sandbox_add_dirs_rw", lambda *a, **k: [workspace])
    monkeypatch.setattr(linux_shell, "get_allowed_dirs_ro", lambda **k: [])
    monkeypatch.setattr(linux_shell, "agent_tool_ro_dirs", lambda: [])
    monkeypatch.setattr(project_repo_policy, "list_unsupported_pinned_repos", lambda _: [])
    monkeypatch.setattr(config, "WORKSPACE", workspace)
    monkeypatch.setattr(linux_shell.shutil, "which", lambda _: "/usr/bin/bwrap")
    argv = linux_shell.shell_argv("true", workspace, thread_id=AGENT, policies=[], env={})
    binds = _binds(argv)
    # Valid writes keep their writable mounts: the workspace grant, an agent's own folder, ordinary shared files.
    assert binds[str(workspace)] == "--bind"
    for path in (own, own.parent, workspace / "shared", workspace / "shared" / "notes" / "plan.md"):
        assert str(path) not in _ro_binds(argv), path
    # Invalid writes: each existing instruction folder and the person's file is a read-only mount.
    for path in (folders[0], folders[2], folders[3], person):
        assert binds[str(path)] == "--ro-bind", path
    # A missing folder under an existing parent is created and bound read-only, so the shell cannot
    # make it and write there first; the parent itself stays writable.
    assert folders[1].is_dir()
    assert binds[str(folders[1])] == "--ro-bind"
    assert str(workspace / "shared") not in _ro_binds(argv)
    # Under an existing scope a missing parent is made too, and only the instruction folder is frozen.
    assert orphan.is_dir()
    assert binds[str(orphan)] == "--ro-bind"
    assert str(orphan.parent) not in _ro_binds(argv)
    # A scope that does not exist gets nothing made, and nothing above it is frozen.
    assert not unscoped.parent.exists()
    assert str(unscoped) not in binds
    assert str(workspace / "projects") not in _ro_binds(argv)
    # The read-only mount is layered after the writable tree, so it wins for paths under it. Not
    # proven here (no bwrap): a hard link or a rename of a parent folder on Linux.
    assert argv.index(str(folders[2])) > argv.index(str(project))


@pytest.mark.skipif(not shutil.which("sandbox-exec"), reason="macOS only")
def test_seatbelt_accepts_the_generated_rules(scope, denies, tmp_path):
    """sandbox-exec compiles a profile before applying it: 65 is a syntax error, 71 an apply refused by nesting."""
    profile = "(version 1)\n(allow default)\n" + _policy(scope, *denies, tmp_path).sandbox_rules()
    result = subprocess.run(["sandbox-exec", "-p", profile, "/usr/bin/true"], capture_output=True, text=True, timeout=30)
    assert result.returncode in (0, 71), result.stderr


# --- Seatbelt, for real, where the host lets a sandbox nest -----------------------------------------------

def _sandbox_available() -> bool:
    if not shutil.which("sandbox-exec"):
        return False
    probe = subprocess.run(["sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"],
                           capture_output=True, text=True, timeout=30)
    return probe.returncode == 0


@pytest.mark.integration
def test_real_seatbelt_denies_write_hard_link_and_parent_rename(scope, denies, tmp_path):
    if not _sandbox_available():
        pytest.skip("a sandbox cannot nest here (agent shell or no sandbox-exec)")
    from tools.sandbox_git import sandbox_literal

    # The workspace has no shared/ folder yet; make it outside the sandbox so the case step below
    # tests a missing shared/standards under an existing parent.
    (scope["workspace"] / "shared").mkdir()
    # Only the instruction rules: the rest of the profile is exercised by the profile-text tests.
    policy = _policy(scope, *denies, tmp_path)
    keep = {str(p) for p in policy.ancestor_pins}
    own = set(policy.instruction.rules(sandbox_literal))
    rules = [line for line in policy.sandbox_rules().splitlines()
             if line in own or (_RULE.match(line) and _RULE.match(line)["path"] in keep)]
    assert rules
    profile = "(version 1)\n(allow default)\n" + "\n".join(rules)

    def run(command: str) -> subprocess.CompletedProcess:
        return subprocess.run(["sandbox-exec", "-p", profile, "/bin/sh", "-c", command],
                              capture_output=True, text=True, timeout=30)

    q = shlex.quote
    allowed = [f"printf changed > {q(str(scope[k]))}" for k in ("agent_own", "ordinary_shared")]
    for command in allowed:
        assert run(command).returncode == 0, command
    for key in ("project_context", "person_priorities", "project_standard"):
        assert run(f"printf changed > {q(str(scope[key]))}").returncode != 0, key
        assert scope[key].read_text() == "original"
    assert run(f"printf new > {q(str(scope['project'] / 'context' / 'NEW.md'))}").returncode != 0
    assert not (scope["project"] / "context" / "NEW.md").exists()
    # Rename the parent away, edit under the new name, rename it back.
    moved = scope["workspace"] / "moved"
    assert run(f"mv {q(str(scope['project']))} {q(str(moved))}").returncode != 0
    assert scope["project_context"].read_text() == "original"
    # A hard link made in an allowed place must not become a way to write the protected file.
    alias = scope["project"] / "shared" / "alias.md"
    run(f"ln {q(str(scope['project_context']))} {q(str(alias))}")
    run(f"printf changed >> {q(str(alias))}")
    assert scope["project_context"].read_text() == "original"
    # A missing folder made in another letter case is still the instruction folder on this volume.
    variant = scope["workspace"] / "shared" / "Standards"
    assert run(f"mkdir {q(str(variant))}").returncode != 0
    assert not (scope["workspace"] / "shared" / "standards").exists()


@pytest.mark.asyncio
async def test_host_access_reviews_carry_the_shells_own_inventory(scope, denies, monkeypatch):
    """A leased shell has none of these denies, so each review names the same paths to the reviewer."""
    import json

    from host_access import review_invocation, reviewer
    from llm.resolution import ExecutionTarget

    prompts: list[str] = []

    async def stop_at_the_model(_runner, _target, **kwargs):
        prompts.append(kwargs["user_prompt"])
        raise RuntimeError("no model in this test")

    monkeypatch.setattr(reviewer, "_invoke_review_with_retry", stop_at_the_model)
    target = ExecutionTarget(
        catalog_id="claude-code/reviewer", harness="claude-code", provider="claude-code", backend="claude-code",
        transport_model="reviewer", expected_reported_model=None, context_window=None, available=True,
        availability_reason=None, display_name="Reviewer", supports_reasoning=False,
    )
    monkeypatch.setattr(review_invocation, "reviewer_binary", lambda _target: "/bin/claude")
    # A field of the same name inside the application stays inside it.
    application = {"purpose": "p", "protected_instruction_paths": []}

    with pytest.raises(RuntimeError, match="no model"):
        await review_invocation.invoke_application_review(target, application, auto_approve=False)
    with pytest.raises(RuntimeError, match="no model"):
        await review_invocation.invoke_action_review(target, application, {"command": "ls"})

    folders, files = denies
    expected = sorted(str(path) for path in (*folders, *files))
    assert str(scope["project_context"].parent) in expected
    assert str(scope["person_priorities"]) in expected
    for prompt in prompts:
        payload = json.loads(prompt)
        assert payload["protected_instruction_paths"] == expected
        assert payload["application"] == application
    assert len(prompts) == 2


@pytest.mark.asyncio
async def test_a_failed_inventory_read_stops_the_review(scope, monkeypatch):
    from host_access import review_invocation, reviewer

    async def unexpected(*_args, **_kwargs):
        raise AssertionError("reviewed without the inventory")

    def unreadable(_workspace):
        raise OSError("inventory unreadable")

    monkeypatch.setattr(reviewer, "review_action", unexpected)
    monkeypatch.setattr(review_invocation, "reviewer_binary", lambda _target: None)
    monkeypatch.setattr(InstructionDenies, "for_shell", unreadable)
    with pytest.raises(OSError, match="inventory unreadable"):
        await review_invocation.invoke_action_review(object(), {}, {})
