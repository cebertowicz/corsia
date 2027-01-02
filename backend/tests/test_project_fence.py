"""The caller's fenced project roots: the set, the four Safehouse renders and the refusal copy."""

from __future__ import annotations

import json
import shutil
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.project_fence import Fence, FencedRoot, _drop_nested
from tools.sandbox_git import sandbox_literal

CORSIA_AGENT = str(uuid.uuid4())
WORKSPACE_AGENT = str(uuid.uuid4())
OTHER_WORKSPACE_THREAD = str(uuid.uuid4())
ALPHA_AGENT = str(uuid.uuid4())
BETA_AGENT = str(uuid.uuid4())
SECRET_CONDUCTOR = str(uuid.uuid4())


def _rule(path: Path) -> str:
    return f'(deny file-read* file-write* (subpath "{sandbox_literal(path)}"))'


def _forms(path: Path) -> set[str]:
    return {_rule(path), _rule(path.resolve())}


@pytest.fixture
def world(isolated_db, monkeypatch):
    """A workspace under the real $TMPDIR (``/var`` is a link to ``/private/var`` on macOS), as production has it."""
    from infra import config
    from infra.database import get_db

    workspace = Path(tempfile.mkdtemp(prefix="fence-"))
    state = workspace / "state"
    state.mkdir()
    monkeypatch.setattr(config, "WORKSPACE", workspace)
    monkeypatch.setattr(config, "STATE_ROOT", state)
    db = get_db()
    for name, conductor in (("alpha", None), ("beta", None), ("secret", SECRET_CONDUCTOR)):
        (workspace / "projects" / name).mkdir(parents=True)
        db.execute(
            "INSERT INTO projects(id,name,conductor_thread_id,created_at,updated_at) VALUES (?,?,?,'t','t')",
            (f"id-{name}", name, conductor),
        )
    (workspace / "projects" / "legacy").mkdir()
    db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('id-secret',1)")
    for thread, project, agent in (
        (ALPHA_AGENT, "id-alpha", 1), (BETA_AGENT, "id-beta", 1),
        (WORKSPACE_AGENT, None, 1), (CORSIA_AGENT, None, 1), (OTHER_WORKSPACE_THREAD, None, 0),
    ):
        db.execute(
            "INSERT INTO threads(id,user_id,model,project_id,agent_enabled,created_at,updated_at) "
            "VALUES (?,'user','m',?,?,'t','t')", (thread, project, agent),
        )
    db.execute(
        "INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES ('corsia_agent_thread_id', ?, 't')",
        (json.dumps({"thread_id": CORSIA_AGENT}),),
    )
    db.commit()
    yield SimpleNamespace(workspace=workspace, db=db)
    shutil.rmtree(workspace, ignore_errors=True)


def _paths(fence: Fence) -> set[Path]:
    return {root.path for root in fence.roots}


def _policy(thread_id):
    from tools.host_path_policy import current_protected_host_path_policy

    return current_protected_host_path_policy(thread_id=thread_id)


def test_project_agent_is_fenced_from_every_other_folder_and_workspace_agents(world):
    from tools.project_fence import fence_for_thread

    projects = world.workspace / "projects"
    threads = world.workspace / ".threads"
    assert _paths(fence_for_thread(ALPHA_AGENT)) == {
        projects / "beta", projects / "secret", projects / "legacy",
        threads / WORKSPACE_AGENT, threads / CORSIA_AGENT,
    }


def test_workspace_agent_is_fenced_from_all_projects_only(world):
    from tools.project_fence import fence_for_thread

    projects = world.workspace / "projects"
    assert _paths(fence_for_thread(WORKSPACE_AGENT)) == {
        projects / "alpha", projects / "beta", projects / "secret", projects / "legacy",
    }


def test_cloud_corsia_agent_is_fenced_from_local_only_projects_and_local_one_from_nothing(world):
    from tools.project_fence import fence_for_thread

    assert _paths(fence_for_thread(CORSIA_AGENT)) == {world.workspace / "projects" / "secret"}
    world.db.execute("UPDATE threads SET local_only = 1 WHERE id = ?", (CORSIA_AGENT,))
    assert fence_for_thread(CORSIA_AGENT).roots == ()


def test_local_one_corsia_agent_fences_nothing_even_when_a_local_only_folder_is_lost(world):
    """The fail-closed folder rule must not fence a caller that is inside every project.

    While a Local only project's folder does not resolve, every folder no project
    claims is treated as that project, because any of them could be it. A cloud CORSIA
    agent is fenced from those folders; the same agent on its own Local only lock is
    inside every project, so it is fenced from none of them: the fail-closed guess
    protects a project the caller is already inside.
    """
    from tools.project_fence import fence_for_thread

    world.db.execute("UPDATE threads SET local_only = 1 WHERE id = ?", (CORSIA_AGENT,))
    (world.workspace / "projects" / "secret").rmdir()

    assert fence_for_thread(CORSIA_AGENT).roots == ()

    # The lost folder does fence the same caller once it is back on a cloud model, so
    # the assertion above is the caller's rule at work and not an empty workspace.
    world.db.execute("UPDATE threads SET local_only = 0 WHERE id = ?", (CORSIA_AGENT,))
    assert _paths(fence_for_thread(CORSIA_AGENT)) == {world.workspace / "projects" / "legacy"}


def test_one_fence_comes_from_one_read_of_the_caller(world):
    """Every decision in one fence derives from one read of the caller's facts.

    The split this pins: reading the caller's Local only lock in two statements lets a
    lock change between them, so the fenced project set could come from the locked
    answer while the inside-every-project rule came from the unlocked one, leaving a
    CORSIA agent that is on a cloud model with no Local only deny rules for that call.
    One read makes the two answers the same value, so the count is asserted and the
    cloud agent's Local only fence is asserted from the same call.
    """
    from tools.project_fence import fence_for_thread

    class CountingDb:
        """Delegates to the real connection, counting reads of the caller's own row."""

        def __init__(self) -> None:
            self.calls = 0

        def __getattr__(self, name):
            return getattr(world.db, name)

        def execute(self, statement, params=()):
            if "FROM threads WHERE id = ?" in statement:
                self.calls += 1
            return world.db.execute(statement, params)

    projects = world.workspace / "projects"
    threads = world.workspace / ".threads"
    for caller, expected in (
        # The cloud-model workspace agent: one read, and it still loses Local only.
        (CORSIA_AGENT, {projects / "secret"}),
        # A project agent: one read as well, and the fence still keeps every other
        # project and the workspace agents' folders out.
        (ALPHA_AGENT, {
            projects / "beta", projects / "secret", projects / "legacy",
            threads / WORKSPACE_AGENT, threads / CORSIA_AGENT,
        }),
    ):
        db = CountingDb()
        fence = fence_for_thread(caller, db=db)
        assert db.calls == 1, f"{caller}: caller row read {db.calls} times"
        assert _paths(fence) == expected


def test_no_caller_is_unfenced_and_an_unknown_thread_is_fenced_from_every_project(world, monkeypatch):
    from tools import project_fence

    events = []
    monkeypatch.setattr(project_fence, "_event", lambda action, *_a, **props: events.append((action, props)))
    assert project_fence.fence_for_thread(None).roots == ()
    projects = world.workspace / "projects"
    assert _paths(project_fence.fence_for_thread(str(uuid.uuid4()))) == {
        projects / "alpha", projects / "beta", projects / "secret", projects / "legacy",
    }
    assert events == [("failed_closed", {"reason": "caller_unknown"})]


def test_fence_follows_the_switch_on_the_next_call(world):
    from tools.project_fence import fence_for_thread

    assert world.workspace / "projects" / "beta" not in _paths(fence_for_thread(CORSIA_AGENT))
    world.db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('id-beta',1)")
    assert world.workspace / "projects" / "beta" in _paths(fence_for_thread(CORSIA_AGENT))
    world.db.execute("DELETE FROM project_inference_policies WHERE project_id = 'id-beta'")
    assert world.workspace / "projects" / "beta" not in _paths(fence_for_thread(CORSIA_AGENT))


def test_protected_shell_renders_every_fenced_root_and_not_the_callers_own(world):
    rules = _policy(ALPHA_AGENT).sandbox_rules()
    projects = world.workspace / "projects"
    for fenced in (projects / "beta", projects / "secret", projects / "legacy", world.workspace / ".threads" / WORKSPACE_AGENT):
        assert _forms(fenced) <= set(rules.splitlines())
    assert _rule(projects / "alpha") not in rules
    assert _rule(world.workspace / ".threads" / ALPHA_AGENT) not in rules


def test_a_fence_deny_comes_after_every_allow_in_the_protected_rules(world):
    lines = _policy(ALPHA_AGENT).sandbox_rules().splitlines()
    fence_at = lines.index(_rule(world.workspace / "projects" / "beta"))
    assert not [line for line in lines[fence_at:] if line.startswith("(allow ")]


def test_resolved_form_is_emitted_only_when_it_differs(world):
    rules = _policy(ALPHA_AGENT).sandbox_rules().splitlines()
    beta = world.workspace / "projects" / "beta"
    assert rules.count(_rule(beta)) == 1
    assert rules.count(_rule(beta.resolve())) == 1
    real = world.workspace / "elsewhere"
    real.mkdir()
    (world.workspace / "projects" / "linked").symlink_to(real, target_is_directory=True)
    rules = _policy(ALPHA_AGENT).sandbox_rules()
    assert _rule(world.workspace / "projects" / "linked") in rules and _rule(real.resolve()) in rules


def test_leased_shell_renders_only_local_only_roots(world):
    rules = _policy(ALPHA_AGENT).hard_floor_sandbox_rules()
    assert _forms(world.workspace / "projects" / "secret") <= set(rules.splitlines())
    for ordinary in ("beta", "legacy"):
        assert _rule(world.workspace / "projects" / ordinary) not in rules
    assert _rule(world.workspace / ".threads" / WORKSPACE_AGENT) not in rules


def test_external_agent_child_renders_the_callers_fence(world):
    from tools.host_access_external import external_agent_sandbox_rules

    rules = external_agent_sandbox_rules(world.workspace / "p.sb", [world.workspace / "safehouse"], ALPHA_AGENT)
    assert _forms(world.workspace / "projects" / "beta") <= set(rules.splitlines())
    assert _rule(world.workspace / "projects" / "alpha") not in rules


def test_local_mcp_server_renders_every_local_only_project_and_no_ordinary_one(world):
    from tools.safehouse_launch import mcp_private_state_profile

    profile = mcp_private_state_profile(
        world.workspace / "p.sb", world.workspace / "safehouse", world.workspace / "state", world.workspace / "cache",
    )
    assert _forms(world.workspace / "projects" / "secret") <= set(profile.splitlines())
    for ordinary in ("alpha", "beta", "legacy"):
        assert _rule(world.workspace / "projects" / ordinary) not in profile
    assert ".threads" not in profile


def test_nested_roots_are_dropped():
    outer = FencedRoot(Path("/w/projects/a"), "a")
    inner = FencedRoot(Path("/w/projects/a/deep"), "a")
    twin = FencedRoot(Path("/w/projects/a"), "a")
    assert _drop_nested([inner, outer, twin]) == (outer,)


def test_a_root_written_inside_another_but_resolving_outside_it_is_kept(tmp_path):
    outer_path = tmp_path / "projects" / "a"
    elsewhere = tmp_path / "repos" / "b"
    outer_path.mkdir(parents=True)
    elsewhere.mkdir(parents=True)
    (outer_path / "link").symlink_to(elsewhere)
    outer = FencedRoot(outer_path, "a")
    linked = FencedRoot(outer_path / "link", "b")
    assert _drop_nested([outer, linked]) == (outer, linked)



def test_only_a_local_only_root_covers_a_local_only_root():
    ordinary = FencedRoot(Path("/w/repo"), "beta")
    same = FencedRoot(Path("/w/repo"), "secret", local_only=True)
    inside = FencedRoot(Path("/w/repo/deep"), "secret", local_only=True)
    assert _drop_nested([ordinary, same]) == (same,)
    assert _drop_nested([ordinary, inside]) == (ordinary, inside)
    assert _drop_nested([same, FencedRoot(Path("/w/repo/deep"), "beta")]) == (same,)


def test_a_repo_an_ordinary_and_a_local_only_project_share_stays_closed_under_a_lease(world):
    repo = world.workspace / "repos" / "both"
    _git_repo(repo)
    _register(world, "id-beta", repo)
    _register(world, "id-secret", repo)
    policy = _policy(ALPHA_AGENT)
    assert _forms(repo) <= set(policy.hard_floor_sandbox_rules().splitlines())
    assert "is in Local only project `secret`" in policy.denial_guidance_for_paths([repo / "x"])


def test_a_local_only_project_whose_path_does_not_resolve_stays_fenced(world):
    from tools.project_fence import fence_for_thread

    secret = world.workspace / "projects" / "secret"
    real = world.workspace / "elsewhere-secret"
    secret.rename(real)
    secret.symlink_to(real, target_is_directory=True)
    world.db.execute("UPDATE projects SET path = 'projects/secret' WHERE id = 'id-secret'")
    world.db.commit()
    assert [r.local_only for r in fence_for_thread(CORSIA_AGENT).roots if r.path == secret] == [True]
    assert _rule(real.resolve()) in _policy(ALPHA_AGENT).hard_floor_sandbox_rules()


def test_ordinary_project_refusal_copy(world):
    path = world.workspace / "projects" / "beta" / "notes.md"
    message = _policy(ALPHA_AGENT).denial_guidance_for_paths([path])
    assert message == (
        f"`{path}` is in project `beta`, outside your scope. "
        "Ask the CORSIA agent, or use `request_host_access` for reviewed temporary access."
    )
    assert message.isascii()


def test_local_only_project_refusal_copy(world):
    path = world.workspace / "projects" / "secret" / "notes.md"
    message = _policy(ALPHA_AGENT).denial_guidance_for_paths([path])
    assert message == (
        f"`{path}` is in Local only project `secret`, outside your scope. "
        f"Host access doesn't open it. Ask its conductor (`{SECRET_CONDUCTOR}`)."
    )
    assert message.isascii()


def test_shell_output_denial_names_the_fenced_project(world):
    from tools.host_path_policy import denial_guidance_prefix

    path = world.workspace / "projects" / "beta" / "notes.md"
    prefix = denial_guidance_prefix(f"cat: {path}: Operation not permitted", ALPHA_AGENT)
    assert f"`{path}` is in project `beta`, outside your scope." in prefix
    assert denial_guidance_prefix(f"cat: {path}: Operation not permitted", BETA_AGENT) == ""


# Captured from a real bwrap mask (`--perms 0000 --tmpfs projects/B`, cwd projects/A) on Ubuntu 24.04.5,
# bubblewrap 0.9.0, under LC_ALL=C and en_US.UTF-8.
_BWRAP_DENIALS = {
    "ls: cannot open directory '../B': Permission denied": "B",
    "ls: cannot access '../B/dir': Permission denied": "B/dir",
    "cat: ../B/file: Permission denied": "B/file",
    "touch: cannot touch '../B/new': Permission denied": "B/new",
    "mkdir: cannot create directory ‘../B/x’: Permission denied": "B/x",
    "rm: cannot remove '../B/file': Permission denied": "B/file",
    "mv: cannot stat '../B/a': Permission denied": "B/a",
    "bash: line 1: ../B/f: Permission denied": "B/f",
    "bash: line 1: cd: ../B: Permission denied": "B",
    "fatal: cannot change to '../B': Permission denied": "B",
    "head: cannot open '../B/file' for reading: Permission denied": "B/file",
    "grep: ../B: Permission denied": "B",
    "find: ‘../B’: Permission denied": "B",
    "stat: cannot statx '../B/file': Permission denied": "B/file",
    "ln: failed to create symbolic link '../B/l': Permission denied": "B/l",
    "sed: can't read ../B/file: Permission denied": "B/file",
    "tee: ../B/t: Permission denied": "B/t",
    "PermissionError: [Errno 13] Permission denied: '../B/file'": "B/file",
}


def test_linux_denials_resolve_against_the_command_cwd(tmp_path):
    from tools.host_path_resolution import linux_denied_paths_in

    projects = (tmp_path / "projects").resolve()
    for line, expected in _BWRAP_DENIALS.items():
        assert linux_denied_paths_in(f"x\n{line}\n", projects / "A") == (projects / expected,), line
    absolute = f"cat: {projects}/B/file: Permission denied"
    assert linux_denied_paths_in(absolute, Path("/elsewhere")) == (projects / "B" / "file",)
    # CPython's own wording: the apostrophe in "can't" must not open a quote.
    script = f"python3: can't open file '{projects}/B/x.py': [Errno 13] Permission denied"
    assert linux_denied_paths_in(script, projects / "A") == (projects / "B" / "x.py",)
    assert linux_denied_paths_in("rm: cannot remove '../B': Device or resource busy", projects / "A") == ()


def test_a_linux_denial_names_only_a_fenced_project(world, monkeypatch):
    from tools import host_path_policy, project_fence

    events = []
    monkeypatch.setattr(project_fence, "_event", lambda action, caller, **props: events.append((action, caller)))
    monkeypatch.setattr(host_path_policy.sys, "platform", "linux")
    alpha = world.workspace / "projects" / "alpha"
    beta = world.workspace / "projects" / "beta"
    prefix = host_path_policy.denial_guidance_prefix("cat: ../beta/notes.md: Permission denied", ALPHA_AGENT, alpha)
    assert prefix == f"`{(beta / 'notes.md').resolve()}` is in project `beta`, outside your scope. " \
        "Ask the CORSIA agent, or use `request_host_access` for reviewed temporary access.\n"
    assert events == [("refused", ALPHA_AGENT)]
    # Outside every fenced root, and on macOS, the shell keeps its generic guidance.
    assert host_path_policy.denial_guidance_prefix("cat: notes.md: Permission denied", ALPHA_AGENT, alpha) == ""
    assert host_path_policy.denial_guidance_prefix("cat: ../beta/x: Permission denied", ALPHA_AGENT) == ""
    monkeypatch.setattr(host_path_policy.sys, "platform", "darwin")
    assert host_path_policy.denial_guidance_prefix("cat: ../beta/x: Permission denied", ALPHA_AGENT, alpha) == ""


def test_workspace_agent_private_folder_refusal_copy(world):
    path = world.workspace / ".threads" / WORKSPACE_AGENT / "notes.md"
    message = _policy(ALPHA_AGENT).denial_guidance_for_paths([path])
    assert message == (
        f"`{path}` is in a workspace agent's private folder, outside your scope. "
        "Ask the CORSIA agent, or use `request_host_access` for reviewed temporary access."
    )


@pytest.mark.integration
def test_safehouse_protected_shell_cannot_read_or_write_a_fenced_project(world, monkeypatch, tmp_path):
    import os
    import subprocess

    from tools import sandbox_config, shell_guard, unix_socket_policy

    required = os.environ.get("CORSIA_REQUIRE_SAFEHOUSE") == "1"
    if os.environ.get("CORSIA_THREAD_ID"):
        if required:
            pytest.fail("CORSIA_REQUIRE_SAFEHOUSE=1 cannot run inside an agent shell")
        pytest.skip("agent shells cannot prove nested Safehouse confinement")
    if shell_guard.shutil.which("safehouse") is None:
        if required:
            pytest.fail("CORSIA_REQUIRE_SAFEHOUSE=1 but Safehouse is unavailable")
        pytest.skip("Agent Safehouse is unavailable")
    home = world.workspace / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RW", [world.workspace])
    monkeypatch.setattr(unix_socket_policy, "WORKSPACE", world.workspace)
    own, fenced = world.workspace / "projects" / "alpha", world.workspace / "projects" / "beta"
    (own / "own.txt").write_text("own-marker", encoding="utf-8")
    (fenced / "other.txt").write_text("fenced-marker", encoding="utf-8")
    profile = tmp_path / "profile.sb"

    def run(command: str) -> subprocess.CompletedProcess[str]:
        profile.write_text(
            shell_guard.execution_envelope_profile(command, own, profile, leased=False, thread_id=ALPHA_AGENT),
            encoding="utf-8",
        )
        return subprocess.run(
            shell_guard.safehouse_argv(command, own, profile, thread_id=ALPHA_AGENT),
            capture_output=True, cwd=own, text=True,
            env=shell_guard.safehouse_subprocess_env(ALPHA_AGENT), timeout=20,
        )

    control = run(f"/bin/cat {own / 'own.txt'} && /usr/bin/touch {own / 'made.txt'}")
    if control.returncode != 0:
        (pytest.fail if required else pytest.skip)(f"the own-project control could not run under Safehouse: {control.stderr.strip()[:300]}")
    assert control.stdout == "own-marker" and (own / "made.txt").exists()

    read = run(f"/bin/cat {fenced / 'other.txt'}")
    write = run(f"/usr/bin/touch {fenced / 'made.txt'}")
    # A hard link has no target to resolve, so the sandbox is what must refuse making one.
    allowed_link = run(f"/bin/ln {own / 'own.txt'} {own / 'own-link.txt'}")
    fenced_link = run(f"/bin/ln {fenced / 'other.txt'} {own / 'fenced-link.txt'}")
    assert allowed_link.returncode == 0 and (own / "own-link.txt").exists(), allowed_link.stderr
    assert fenced_link.returncode != 0 and "Operation not permitted" in fenced_link.stderr
    assert not (own / "fenced-link.txt").exists()
    assert read.returncode != 0 and "fenced-marker" not in read.stdout + read.stderr
    assert "Operation not permitted" in read.stderr
    assert write.returncode != 0 and "Operation not permitted" in write.stderr
    assert not (fenced / "made.txt").exists()


def _git_repo(path: Path, *worktrees: str) -> None:
    import subprocess

    def git(*args: str, cwd: Path = path) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True,
        )

    path.mkdir(parents=True)
    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "init")
    for name in worktrees:
        git("worktree", "add", "-q", "--no-track", "-b", f"b-{name[:8]}", str(path / ".worktrees" / name), "main")


def _register(world, project_id: str, repo: Path, *, link: bool = False) -> None:
    """Insert a registration row; ``link`` also makes the project's ``source/`` link, a valid binding.

    A valid binding stores the resolved path, as registration does.
    """
    world.db.execute(
        "INSERT INTO project_repo_policies(project_id,repo_name,repo_path,pinned_branch,protect_base_checkout) "
        "VALUES (?,?,?,NULL,0)", (project_id, repo.name, str(repo.resolve() if link else repo)),
    )
    world.db.commit()
    if link:
        source = world.workspace / "projects" / project_id.removeprefix("id-") / "source"
        source.mkdir(exist_ok=True)
        (source / repo.name).symlink_to(repo, target_is_directory=True)


def test_a_repo_in_two_projects_belongs_to_both(world):
    from tools.project_fence import fence_for_thread

    repo = world.workspace / "repos" / "shared"
    _git_repo(repo, f"{ALPHA_AGENT}-feature", f"{BETA_AGENT}-fix", "made-by-hand")
    _register(world, "id-alpha", repo, link=True)
    _register(world, "id-beta", repo, link=True)
    canonical_root = repo.resolve()
    for agent in (ALPHA_AGENT, BETA_AGENT):
        assert not [r for r in fence_for_thread(agent).roots if r.path.resolve().is_relative_to(canonical_root)]
        assert str(canonical_root) not in _policy(agent).sandbox_rules()


def test_a_repo_a_local_only_project_shares_is_fenced_whole_outside_local_only(world):
    from tools.project_fence import fence_for_local_mcp, fence_for_thread

    repo = world.workspace / "repos" / "shared"
    _git_repo(repo, f"{ALPHA_AGENT}-feature", "made-by-hand")
    _register(world, "id-alpha", repo)
    _register(world, "id-secret", repo)
    for fence in (fence_for_thread(ALPHA_AGENT), fence_for_thread(CORSIA_AGENT), fence_for_local_mcp()):
        assert [(r.path, r.local_only) for r in fence.roots if r.path.name == "shared"] == [(repo, True)]
    # A lease renders only the Local only rules, so this is the set that must hold the repo.
    assert _forms(repo) <= set(fence_for_thread(ALPHA_AGENT).local_only_rules(sandbox_literal))
    assert fence_for_thread(ALPHA_AGENT).refusal(repo / ".git" / "HEAD").startswith(f"`{repo / '.git' / 'HEAD'}` is in Local only")


def test_a_repo_two_local_only_projects_share_stays_open_to_both(world):
    from tools.project_fence import fence_for_thread

    world.db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('id-beta',1)")
    repo = world.workspace / "repos" / "shared"
    _git_repo(repo)
    _register(world, "id-beta", repo, link=True)
    _register(world, "id-secret", repo, link=True)
    assert not [r for r in fence_for_thread(BETA_AGENT).roots if r.path.name == "shared"]
    assert [r.path for r in fence_for_thread(ALPHA_AGENT).roots if r.path.name == "shared"] == [repo.resolve()]


def test_a_repo_only_another_project_registers_is_fenced_at_its_canonical_root(world):
    from tools.project_fence import fence_for_thread

    repo = world.workspace / "repos" / "private"
    _git_repo(repo, f"{BETA_AGENT}-fix")
    _register(world, "id-beta", repo)
    from_alpha = fence_for_thread(ALPHA_AGENT)
    assert [r.path for r in from_alpha.roots if r.path.name == "private"] == [repo]
    assert not [r for r in from_alpha.roots if ".worktrees" in r.path.parts]
    assert _forms(repo) <= set(_policy(ALPHA_AGENT).sandbox_rules().splitlines())
    assert not [r for r in fence_for_thread(BETA_AGENT).roots if r.path.name == "private"]


def test_a_shared_repo_is_fenced_whole_from_a_workspace_agent_and_a_repo_inside_a_project_adds_no_rule(world):
    from tools.project_fence import fence_for_thread

    shared = world.workspace / "repos" / "shared"
    _git_repo(shared, f"{BETA_AGENT}-fix")
    inside = world.workspace / "projects" / "beta" / "source" / "app"
    _git_repo(inside)
    for repo in (shared, inside):
        _register(world, "id-alpha", repo)
        _register(world, "id-beta", repo)
    paths = _paths(fence_for_thread(WORKSPACE_AGENT))
    assert shared in paths and inside not in paths
    assert not [p for p in paths if ".worktrees" in p.parts]


def test_a_malformed_repo_row_still_fences_and_never_shares(world):
    from tools.project_fence import fence_for_thread

    fenced, unshared = world.workspace / "repos" / "bad-beta", world.workspace / "repos" / "bad-alpha"
    _git_repo(fenced)
    _git_repo(unshared, f"{BETA_AGENT}-fix")
    _register(world, "id-beta", fenced)
    _register(world, "id-beta", unshared)
    _register(world, "id-alpha", unshared)
    # A path that isn't in canonical form makes either row an invalid binding.
    world.db.execute("UPDATE project_repo_policies SET repo_path = repo_path || '/' WHERE repo_path = ?", (str(fenced),))
    world.db.execute(
        "UPDATE project_repo_policies SET repo_path = repo_path || '/' WHERE project_id = 'id-alpha' AND repo_path = ?",
        (str(unshared),),
    )
    world.db.commit()
    paths = _paths(fence_for_thread(ALPHA_AGENT))
    assert {fenced, unshared} <= paths


def test_a_registration_whose_source_link_is_gone_opens_nothing(world):
    from tools.project_fence import fence_for_thread

    repo = world.workspace / "repos" / "shared"
    _git_repo(repo)
    _register(world, "id-beta", repo, link=True)
    _register(world, "id-alpha", repo)
    refusal = fence_for_thread(ALPHA_AGENT).refusal(repo / "README")
    assert refusal is not None and "is in project `beta`, outside your scope." in refusal
    assert _forms(repo.resolve()) <= set(_policy(ALPHA_AGENT).sandbox_rules().splitlines())
    assert fence_for_thread(BETA_AGENT).refusal(repo / "README") is None


def test_the_fence_checks_bindings_without_loading_each_projects_policies(world, monkeypatch):
    """The fence runs on every file-tool call: no per-project policy load or git branch read."""
    from infra import project_repo_policy
    from tools.project_fence import fence_for_thread

    def refuse(*_args, **_kwargs):
        raise AssertionError("the fence loaded repo policies")

    monkeypatch.setattr(project_repo_policy, "list_registered_repo_policies", refuse)
    monkeypatch.setattr(project_repo_policy, "current_repo_branch", refuse)
    repo = world.workspace / "repos" / "shared"
    _git_repo(repo)
    _register(world, "id-beta", repo, link=True)
    _register(world, "id-alpha", repo, link=True)
    assert fence_for_thread(ALPHA_AGENT).refusal(repo / "README") is None


def test_a_fence_refusal_is_counted(world, monkeypatch):
    from tools import project_fence

    events = []
    monkeypatch.setattr(project_fence, "_event", lambda action, caller, **props: events.append((action, caller, props)))
    _policy(ALPHA_AGENT).denial_guidance_for_paths([world.workspace / "projects" / "secret" / "notes.md"])
    assert events == [("refused", ALPHA_AGENT, {"local_only": True})]


async def _register_as_alpha(world, monkeypatch, repo: Path) -> str:
    from tools.project_repo_register import ProjectRepoRegisterTool

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: world.workspace))
    return await ProjectRepoRegisterTool().execute(
        repo_path=str(repo), _thread_id=ALPHA_AGENT, _thread_project_id="id-alpha",
    )


def _alpha_rows(world) -> int:
    return world.db.execute("SELECT COUNT(*) FROM project_repo_policies WHERE project_id = 'id-alpha'").fetchone()[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(("owner", "copy"), [
    ("beta", "is in project `beta`, outside your scope."),
    ("secret", "is in Local only project `secret`, outside your scope."),
])
async def test_agent_cannot_register_another_projects_repo(world, monkeypatch, owner, copy):
    repo = world.workspace / "repos" / owner
    _git_repo(repo)
    _register(world, f"id-{owner}", repo)
    result = await _register_as_alpha(world, monkeypatch, repo)
    assert result.startswith("Error: `") and copy in result
    assert _alpha_rows(world) == 0


@pytest.mark.asyncio
async def test_agent_cannot_register_a_repo_inside_another_projects_folder(world, monkeypatch):
    repo = world.workspace / "projects" / "beta" / "source" / "app"
    _git_repo(repo)
    result = await _register_as_alpha(world, monkeypatch, repo)
    assert "is in project `beta`, outside your scope." in result
    assert _alpha_rows(world) == 0


@pytest.mark.asyncio
async def test_registering_a_repo_the_caller_already_shares_is_not_refused_by_the_fence(world, monkeypatch):
    repo = world.workspace / "repos" / "shared"
    _git_repo(repo)
    _register(world, "id-alpha", repo, link=True)
    _register(world, "id-beta", repo, link=True)
    result = await _register_as_alpha(world, monkeypatch, repo)
    assert "outside your scope" not in result


@pytest.mark.asyncio
async def test_registering_again_replaces_a_registration_whose_source_link_is_gone(world, monkeypatch):
    repo = world.workspace / "repos" / "mine"
    _git_repo(repo)
    _register(world, "id-alpha", repo)
    result = await _register_as_alpha(world, monkeypatch, repo)
    assert result.startswith("Registered repository"), result
    assert _alpha_rows(world) == 1
    assert (world.workspace / "projects" / "alpha" / "source" / "mine").resolve() == repo.resolve()


@pytest.mark.asyncio
async def test_the_person_can_restore_a_shared_registration_whose_source_link_is_gone(world, monkeypatch):
    from api.project_repos import RepoAdd, register_source_repo
    from infra.db_async import run_in_db
    from tools.project_fence import fence_for_thread

    repo = world.workspace / "repos" / "shared"
    _git_repo(repo)
    _register(world, "id-beta", repo, link=True)
    _register(world, "id-alpha", repo)
    # Alpha's agent can't re-create a share with another project; the person can.
    assert "is in project `beta`, outside your scope." in await _register_as_alpha(world, monkeypatch, repo)
    await run_in_db(lambda: register_source_repo("id-alpha", RepoAdd(mode="link", path=str(repo))))
    assert _alpha_rows(world) == 1
    assert fence_for_thread(ALPHA_AGENT).refusal(repo / "README") is None


@pytest.mark.asyncio
async def test_agent_can_register_an_unrelated_repo(world, monkeypatch):
    repo = world.workspace / "repos" / "unrelated"
    _git_repo(repo)
    result = await _register_as_alpha(world, monkeypatch, repo)
    assert result.startswith("Registered repository"), result
    assert _alpha_rows(world) == 1


@pytest.mark.asyncio
async def test_a_local_only_switch_relaunches_local_apps_only(world, monkeypatch):
    from tools import connected_apps_runtime, mcp_runtime

    restarted = []

    async def restart(app_id):
        restarted.append(app_id)

    monkeypatch.setattr(mcp_runtime, "_app_configs", {
        "app-local": ("local", {"command": "node"}), "app-remote": ("remote", {"url": "https://example.test/mcp"}),
    })
    monkeypatch.setattr(connected_apps_runtime, "restart_after_saved_write", restart)
    await connected_apps_runtime.refresh_local_app_fences()
    assert restarted == ["app-local"]


@pytest.mark.asyncio
async def test_a_local_only_switch_relaunches_an_app_that_was_mid_connect(world, monkeypatch):
    import asyncio

    from tools import connected_apps_runtime, mcp_runtime

    restarted = []

    async def restart(app_id):
        restarted.append(app_id)

    configs: dict = {}
    monkeypatch.setattr(mcp_runtime, "_app_configs", configs)
    monkeypatch.setattr(mcp_runtime, "_lock", asyncio.Lock())
    monkeypatch.setattr(connected_apps_runtime, "restart_after_saved_write", restart)
    await mcp_runtime._lock.acquire()
    refresh = asyncio.ensure_future(connected_apps_runtime.refresh_local_app_fences())
    await asyncio.sleep(0)
    configs["app-connecting"] = ("local", {"command": "node"})
    mcp_runtime._lock.release()
    await refresh
    assert restarted == ["app-connecting"]
