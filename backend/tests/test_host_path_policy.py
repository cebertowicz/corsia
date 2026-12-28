from __future__ import annotations

from pathlib import Path
import re

import pytest


def test_contains_recognizes_decomposed_fenced_root() -> None:
    from tools.host_path_resolution import contains

    assert contains(Path('/workspace/Café'), Path('/workspace/Cafe\u0301/file'))
    assert not contains(Path('/workspace/Café'), Path('/workspace/Cafe\u0301-other/file'))


def test_protected_policy_denies_sensitive_paths_but_preserves_safe_ssh_files(
    tmp_path,
) -> None:
    from tools.host_path_policy import ProtectedHostPathPolicy

    home = tmp_path / "home"
    state_root = tmp_path / "state"
    profile = tmp_path / "generated.sb"
    safehouse = tmp_path / "bin" / "safehouse"
    policy = ProtectedHostPathPolicy(
        home=home,
        state_root=state_root,
        generated_profile=profile,
        safehouse_paths=(safehouse,),
    )

    assert policy.denial(home / ".ssh" / "id_ed25519", for_write=False)
    assert policy.denial(home / ".ssh", for_write=False)
    assert policy.denial(home / ".corsia" / "state.db", for_write=False)
    assert "No host-access lease" in policy.denial(state_root / "project.json", for_write=False)
    assert policy.ordinary_denial(
        state_root / "project.json",
        for_write=False,
    )
    assert policy.ordinary_denial(
        tmp_path / "workspace" / ".corsia" / "project.json",
        for_write=False,
    ) is None
    assert policy.denial(
        home / ".config" / "safehouse" / "config.toml",
        for_write=False,
    )
    assert policy.denial(Path("/dev/rdisk4"), for_write=False)
    assert policy.denial(Path("/tmp/corsia-restart"), for_write=True)
    assert policy.denial(
        state_root / "runtime" / "corsia-restart.signal",
        for_write=True,
    )
    assert policy.denial(state_root / "logs" / "restart.log", for_write=True)
    assert policy.denial(state_root / "logs" / "self-restart.log", for_write=True)
    assert policy.denial(profile, for_write=True)
    assert policy.denial(safehouse, for_write=True)
    assert policy.denial(
        home / "Library" / "LaunchAgents" / "com.corsia.dev.plist",
        for_write=True,
    )

    assert policy.denial(home / ".ssh" / "config", for_write=False) is None
    assert policy.denial(home / ".ssh" / "config.d" / "work", for_write=False) is None
    assert policy.denial(home / ".ssh" / "known_hosts", for_write=True) is None
    assert policy.denial(home / "notes.txt", for_write=False) is None

    assert policy.denial(home / ".ssh" / "config", for_write=True)
    assert policy.denial(Path("/tmp/corsia-restart"), for_write=False) is None

    protected_denials = (
        policy.denial(home / ".ssh" / "id_ed25519", for_write=False),
        policy.denial(home / ".corsia" / "state.db", for_write=False),
        policy.denial(Path("/dev/rdisk4"), for_write=False),
        policy.denial(profile, for_write=True),
    )
    assert all("protected mode" in denial for denial in protected_denials if denial)
    assert all(
        "never lease-authorized" not in denial for denial in protected_denials if denial
    )


def test_protected_policy_exposes_only_protected_mode_rules(
    tmp_path,
) -> None:
    from tools.host_path_policy import ProtectedHostPathPolicy

    home = tmp_path / "home"
    state_root = tmp_path / "state"
    profile = tmp_path / "generated.sb"
    safehouse = tmp_path / "safehouse"
    policy = ProtectedHostPathPolicy(
        home=home,
        state_root=state_root,
        generated_profile=profile,
        safehouse_paths=(safehouse,),
    )

    from tools import host_path_policy

    assert not hasattr(host_path_policy, "universal_host_path_denial")
    assert not hasattr(host_path_policy, "UniversalHostPathPolicy")

    protected = policy.sandbox_rules()

    for path in (
        home / ".corsia",
        home / ".config" / "safehouse",
        home / ".ssh",
        profile,
        safehouse,
        Path("/tmp/corsia-restart"),
        state_root / "runtime" / "corsia-restart.signal",
    ):
        assert str(path) in protected
    assert str(state_root) in protected
    assert str(tmp_path / "workspace" / ".corsia") not in protected
    assert str(home / ".ssh" / "config") in protected
    assert str(home / ".ssh" / "known_hosts") in protected


def test_ordinary_policy_keeps_lexical_and_resolved_state_root_boundaries(
    tmp_path,
) -> None:
    from tools.host_path_policy import ProtectedHostPathPolicy

    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    state = tmp_path / "state"
    public = workspace / "public"
    state.mkdir(parents=True)
    public.mkdir(parents=True)
    state_to_public = state / "public-link"
    public_to_state = public / "state-link"
    composed_alias = workspace / "composed-alias"
    state_alias = workspace / "state-alias"
    loop_a = workspace / "loop-a"
    loop_b = workspace / "loop-b"
    state_to_public.symlink_to(public, target_is_directory=True)
    public_to_state.symlink_to(state, target_is_directory=True)
    composed_alias.symlink_to(state_to_public, target_is_directory=True)
    state_alias.symlink_to(state, target_is_directory=True)
    loop_a.symlink_to(loop_b, target_is_directory=True)
    loop_b.symlink_to(loop_a, target_is_directory=True)
    policy = ProtectedHostPathPolicy(
        home=home,
        state_root=state,
    )

    # Ordinary protection binds both what the agent named and where it resolves.
    assert policy.ordinary_denial(
        state_to_public / "notes.txt",
        for_write=False,
    )
    assert policy.ordinary_denial(
        public_to_state / "state.db",
        for_write=False,
    )
    assert policy.ordinary_denial(
        composed_alias / "notes.txt",
        for_write=False,
    )
    assert policy.ordinary_denial(
        state_alias / ".." / "public" / "notes.txt",
        for_write=False,
    )
    assert policy.ordinary_denial(loop_a / "notes.txt", for_write=False)


def test_live_policy_uses_configured_state_root(monkeypatch, tmp_path) -> None:
    from infra import config
    from tools import host_path_policy

    state_root = tmp_path / "application-state"
    monkeypatch.setattr(config, "STATE_ROOT", state_root)
    monkeypatch.setattr(host_path_policy.shutil, "which", lambda _name: None)

    policy = host_path_policy.current_protected_host_path_policy()

    assert policy.state_root == state_root.resolve(strict=False)
    assert policy.ordinary_denial(state_root / "corsia-prod.db", for_write=False)
    assert policy.ordinary_denial(
        tmp_path / "workspace" / ".corsia" / "old-state.db",
        for_write=False,
    ) is None


@pytest.mark.asyncio
async def test_sensitive_path_enters_exact_lease_review(
    tmp_path,
    monkeypatch,
) -> None:
    from tools import host_access_gate as gate

    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    reviewed = []

    lease = {
        "id": "lease-1",
        "revision": 4,
        "application_hash": "a" * 64,
        "state": "active",
    }

    async def active(_thread_id):
        return lease

    async def review(_lease_id, **kwargs):
        reviewed.append(kwargs)
        return {
            "lease": lease,
            "review": {
                "lease_id": "lease-1",
                "lease_revision": 4,
                "thread_id": "thread-1",
                "tool_name": "read_file",
                "action_hash": kwargs["action_hash"],
                "verdict": "allow",
                "permit_id": "permit-1",
            },
        }

    monkeypatch.setattr(gate, "_resolve_active_lease", active)
    monkeypatch.setattr(gate, "_review_host_action", review)

    authorization = await gate.authorize_host_action(
        thread_id="thread-1",
        project_id=None,
        tool=type("Tool", (), {"_workspace": tmp_path})(),
        tool_name="read_file",
        params={"path": str(home / ".ssh" / "id_ed25519")},
    )

    assert authorization.parameter_overrides == {}
    assert len(reviewed) == 1


def _token_policy(tmp_path):
    """Build a minimal policy with a disposable home and state root."""
    from tools.host_path_policy import ProtectedHostPathPolicy

    return ProtectedHostPathPolicy(
        home=tmp_path / "home",
        state_root=tmp_path / "state",
    )


def test_the_api_token_remains_hard_floor_denied(tmp_path) -> None:
    """The token authenticates mutating and admin API routes, so it stays shut.

    A readable token would let a thread enable automatic lease approval via
    ``PATCH /api/settings`` and restart the instance, self-granting the very
    authority host-access review exists to gate.
    """
    policy = _token_policy(tmp_path)
    folder = policy.home / ".corsia" / "credentials"
    token = folder / "api-token"

    assert folder in policy.credential_roots
    for for_write in (False, True):
        for path in (token, folder / "api-token.tmp-1", folder):
            message = policy.ordinary_denial(path, for_write=for_write)
            assert message and "No host-access lease can open it." in message, path
    assert f'(deny file-read* file-write* (subpath "{folder}"))' in policy.hard_floor_sandbox_rules()


def test_the_leased_floor_pins_every_folder_above_each_credential(tmp_path) -> None:
    policy = _token_policy(tmp_path)
    rules = policy.hard_floor_sandbox_rules()

    for folder in (policy.state_root, policy.state_root.parent, policy.home / ".corsia", policy.home):
        assert f'(deny file-write* (literal "{folder}"))' in rules
    assert '(literal "/")' not in rules


def test_a_linked_corsia_folder_is_pinned_as_written_and_as_resolved(tmp_path) -> None:
    from tools.host_path_policy import ProtectedHostPathPolicy

    home, target = tmp_path / "home", tmp_path / "elsewhere" / "corsia"
    home.mkdir()
    (target / "credentials").mkdir(parents=True)
    (home / ".corsia").symlink_to(target)
    policy = ProtectedHostPathPolicy(home=home, state_root=tmp_path / "state")
    rules = policy.hard_floor_sandbox_rules()

    assert target / "credentials" in policy.credential_roots
    assert f'(deny file-read* file-write* (subpath "{target / "credentials"}"))' in rules
    for folder in (home / ".corsia", home, target, target.parent):
        assert f'(deny file-write* (literal "{folder}"))' in rules, folder
    assert policy.ordinary_denial(home / ".corsia" / "credentials" / "api-token", for_write=False)


def test_the_floor_token_location_does_not_follow_the_environment(tmp_path, monkeypatch) -> None:
    """The floor's token folder is fixed under the home folder; an override is the person's own file."""
    from tools.host_path_policy import current_protected_host_path_policy

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    before = current_protected_host_path_policy().credential_roots
    monkeypatch.setenv("CORSIA_API_TOKEN_FILE", str(tmp_path / "chosen" / "token"))
    after = current_protected_host_path_policy()

    assert after.credential_roots == before
    assert (tmp_path / "home" / ".corsia" / "credentials").resolve() in after.credential_roots
    assert not any("chosen" in str(root) for root in after.credential_roots)


def test_only_places_no_lease_opens_say_so(tmp_path) -> None:
    """An agent must not request a lease that cannot help, nor be told that one cannot when it can."""
    from tools.host_path_policy import ProtectedHostPathPolicy

    home = tmp_path / "home"
    policy = ProtectedHostPathPolicy(
        home=home,
        state_root=tmp_path / "state",
        generated_profile=tmp_path / "generated.sb",
        safehouse_paths=(tmp_path / "bin" / "safehouse",),
    )

    launch_agent = home / "Library" / "LaunchAgents" / "com.corsia.dev.plist"
    leased_rules = policy.hard_floor_sandbox_rules(include_state=True)
    closed_files = set(re.findall(r'\(literal "([^"]+)"', leased_rules))
    closed_folders = [Path(folder) for folder in re.findall(r'\(subpath "([^"]+)"', leased_rules)]
    for path, for_write, closed_to_leases in (
        (home / ".corsia" / "credentials" / "file", False, True),
        (tmp_path / "state" / "corsia.db", False, True),
        (tmp_path / "generated.sb", True, True),
        (tmp_path / "bin" / "safehouse", True, True),
        (home, True, True),
        (home / ".corsia" / "config.json", False, False),
        (home / ".config" / "safehouse" / "config.toml", False, False),
        (home / ".ssh" / "id_ed25519", False, False),
        (Path("/dev/disk0"), False, False),
        (Path("/tmp/corsia-restart"), True, False),
        (launch_agent, True, False),
    ):
        message = policy.denial(path, for_write=for_write)
        assert message is not None, path
        assert ("No host-access lease can open it." in message) is closed_to_leases, path
        if not closed_to_leases:
            assert policy.hard_floor_denial(path, for_write=for_write) is None, path
            assert str(path) not in closed_files, path
            assert not any(path.is_relative_to(folder) for folder in closed_folders), path
    # A leased shell can't rename or replace the home folder either, so its denial keeps the ending.
    assert f'(deny file-write* (literal "{policy.home}"))' in leased_rules
    # It can read the folder above the stored secrets, but not rename or replace it.
    for for_write in (False, True):
        folder = policy.denial(home / ".corsia", for_write=for_write)
        assert folder is not None and folder.endswith("A host-access lease can read this folder but not change the folder itself.")
    assert f'(deny file-write* (literal "{home / ".corsia"}"))' in leased_rules


def test_state_root_denial_names_the_resolved_path(tmp_path) -> None:
    """The hard-floor denial names the state root and supported tools."""
    policy = _token_policy(tmp_path)
    state_root = tmp_path / "state"

    message = policy.ordinary_denial(state_root / "corsia.db", for_write=False)

    assert message is not None
    assert str(state_root) in message
    assert "audit_read" in message
    assert "No host-access lease can open it." in message


def test_state_root_denial_covers_logs_and_workspace_symlinks(tmp_path) -> None:
    policy = _token_policy(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    alias = workspace / "state-link"
    alias.symlink_to(state, target_is_directory=True)
    for path in (state / "corsia.db", state / "logs" / "x.log", alias / "corsia.db"):
        for for_write in (False, True):
            message = policy.ordinary_denial(path, for_write=for_write)
            assert message and "No host-access lease can open it." in message
            assert "audit_read" in message and "thread history" in message


def test_denied_paths_are_read_back_from_the_os_denial_output() -> None:
    """The OS names the refused path; parsing its output beats parsing commands."""
    from tools.host_path_policy import denied_paths_in

    text = (
        "ls: /Users/x/Library/Application Support/: Operation not permitted\n"
        "cat: /Users/x/.corsia/.api-token: Operation not permitted\n"
        "some unrelated line\n"
        "grep: relative/path: Operation not permitted\n"
    )

    found = denied_paths_in(text)

    assert Path("/Users/x/Library/Application Support") in found
    assert Path("/Users/x/.corsia/.api-token") in found
    # A relative path cannot be classified against an absolute policy.
    assert all(path.is_absolute() for path in found)
    assert len(found) == 2


def test_refusals_keep_the_failing_call_with_the_program() -> None:
    """``cp -p`` names its call before the path; the path is read the same way."""
    from tools.host_path_resolution import denied_paths_in, refusals_in

    text = (
        "cp: utimensat: /Users/x/repo/.worktrees/task/.: Operation not permitted\n"
        "touch: .: Operation not permitted\n"
    )

    assert refusals_in(text) == (("cp: utimensat", "/Users/x/repo/.worktrees/task/."), ("touch", "."))
    assert denied_paths_in(text) == (Path("/Users/x/repo/.worktrees/task/."),)


def test_shell_output_guidance_excludes_a_lease_only_where_none_can_help(
    tmp_path,
) -> None:
    """The state folder excludes lease access; a folder a reviewed lease can open does not."""
    policy = _token_policy(tmp_path)
    state_root = tmp_path / "state"

    reviewable = policy.denial_guidance_for_output(
        f"cat: {policy.home / '.corsia' / 'config.json'}: Operation not permitted"
    )
    assert reviewable is not None
    assert "blocked in protected mode" in reviewable
    assert "No host-access lease" not in reviewable

    state_guidance = policy.denial_guidance_for_output(
        f"sqlite3: {state_root / 'corsia.db'}: Operation not permitted"
    )
    assert state_guidance is not None
    assert str(state_root) in state_guidance
    assert "audit_read" in state_guidance
    assert "No host-access lease can open it." in state_guidance


@pytest.mark.asyncio
@pytest.mark.parametrize(("place", "names_a_lease"), [("home/.corsia/config.json", True), ("state/corsia.db", False)])
async def test_a_refused_shell_read_names_a_lease_only_where_one_can_help(tmp_path, monkeypatch, place, names_a_lease) -> None:
    from tools import host_path_policy, shell_cwd
    from tools.repo_worktree_guidance import shell_denial_guidance

    policy = _token_policy(tmp_path)
    monkeypatch.setattr(host_path_policy, "current_protected_host_path_policy", lambda **_: policy)

    async def no_lease(_thread_id):
        return False

    monkeypatch.setattr(shell_cwd, "_thread_has_live_lease", no_lease)
    said = await shell_denial_guidance(
        f"cat: {tmp_path / place}: Operation not permitted", tmp_path, [], "thread-1", leased=False, linux=False,
    )

    assert str(tmp_path / place) in said
    assert ("request_host_access" in said) is names_a_lease
    assert ("No host-access lease can open it." in said) is not names_a_lease


def test_shell_output_guidance_stays_silent_on_unrelated_failures(
    tmp_path,
) -> None:
    """An ordinary command failure must not be dressed up as a policy denial."""
    policy = _token_policy(tmp_path)

    assert policy.denial_guidance_for_output("bash: frobnicate: command not found") is None
    assert policy.denial_guidance_for_output("") is None
    assert (
        policy.denial_guidance_for_output(
            f"cat: {tmp_path / 'workspace' / 'ordinary.txt'}: Operation not permitted"
        )
        is None
    )


def test_shell_denial_guidance_names_path_and_next_step(
    tmp_path,
    monkeypatch,
) -> None:
    """The path-specific shell guidance names the hard floor and scoped route."""
    from tools import host_path_policy

    state_root = tmp_path / "state"
    monkeypatch.setattr(
        host_path_policy,
        "current_protected_host_path_policy",
        lambda **_: host_path_policy.ProtectedHostPathPolicy(
            home=tmp_path / "home",
            state_root=state_root,
        ),
    )

    combined_output = (
        f"sqlite3: {state_root / 'corsia.db'}: Operation not permitted"
    )
    composed = host_path_policy.denial_guidance_prefix(combined_output)

    assert str(state_root) in composed
    assert "No host-access lease can open it." in composed
    assert "audit_read" in composed
    # An ordinary failure contributes no prefix at all.
    assert host_path_policy.denial_guidance_prefix("bash: nope: not found") == ""


def test_key_store_guidance_is_more_specific_than_state_root(
    tmp_path,
) -> None:
    """Stored key values never get the lease-eligible message."""
    policy = _token_policy(tmp_path)
    state_root = tmp_path / "state"
    values = state_root / "keys" / "values.json"
    no_lease = "No host-access lease can open it."

    for for_write in (False, True):
        for path in (values, state_root / "keys", state_root / "keys" / "new.json"):
            for check in (policy.denial, policy.ordinary_denial):
                message = check(path, for_write=for_write)
                assert message is not None, (path, for_write)
                assert no_lease in message, (path, for_write)
                assert "requires reviewed host access" not in message

    # State siblings are also hard-floor paths with separate guidance.
    for sibling in (state_root / "corsia.db", state_root / "logs" / "x.log"):
        message = policy.ordinary_denial(sibling, for_write=False)
        assert message is not None
        assert str(state_root) in message
        assert "audit_read" in message
        assert no_lease in message
        assert policy.denial(sibling, for_write=False) == message
    assert "Stored secrets" in policy.hard_floor_denial(values)


def test_key_store_folder_cannot_be_reached_by_symlink_or_dotdot(tmp_path) -> None:
    policy = _token_policy(tmp_path)
    state_root = tmp_path / "state"
    (state_root / "keys").mkdir(parents=True)
    (state_root / "keys" / "values.json").write_text("{}", encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "dir-link").symlink_to(state_root / "keys", target_is_directory=True)
    (workspace / "file-link").symlink_to(state_root / "keys" / "values.json")
    (workspace / "state-link").symlink_to(state_root, target_is_directory=True)

    for path in (
        workspace / "dir-link" / "values.json",
        workspace / "file-link",
        workspace / "state-link" / "keys" / "values.json",
        workspace / "state-link" / "other" / ".." / "keys" / "values.json",
    ):
        for for_write in (False, True):
            message = policy.ordinary_denial(path, for_write=for_write)
            assert message is not None, path
            assert "No host-access lease can open it." in message, path


def test_key_store_folder_has_a_sandbox_deny_rule(tmp_path) -> None:
    policy = _token_policy(tmp_path)
    keys = tmp_path / "state" / "keys"

    rules = policy.sandbox_rules()

    assert f'(deny file-read* file-write* (subpath "{keys}"))' in rules
    assert keys in policy.credential_roots
    assert keys not in policy.private_roots


def test_private_roots_stay_protected_mode_only_while_credentials_are_hard_floor(
    tmp_path,
) -> None:
    """A lease may still review ~/.corsia; no lease may open the key store."""
    policy = _token_policy(tmp_path)
    corsia_file = tmp_path / "home" / ".corsia" / "corsia.db"
    key_file = tmp_path / "state" / "keys" / "values.json"

    assert policy.denial(corsia_file, for_write=False)
    assert policy.hard_floor_denial(corsia_file) is None
    assert policy.hard_floor_denial(key_file)
    assert "keys" not in policy.hard_floor_sandbox_rules().replace(
        str(tmp_path / "state" / "keys"), ""
    )
    # Only the token folder inside ~/.corsia is closed under a lease.
    assert f'(subpath "{corsia_file.parent}")' not in policy.hard_floor_sandbox_rules()


def test_rename_of_an_ancestor_is_pinned_for_every_protected_path_in_a_granted_root(
    tmp_path, monkeypatch,
) -> None:
    from tools import host_path_policy
    from tools.host_path_policy import ProtectedHostPathPolicy
    from tools.sandbox_git import sandbox_literal

    repo = tmp_path / "repo"
    workspace = repo / "ws"
    control = workspace / "ctl" / "restart"
    monkeypatch.setattr(host_path_policy, "_CONTROL_FILES", (control,))
    policy = ProtectedHostPathPolicy(
        home=tmp_path / "home",
        state_root=tmp_path / "state",
        workspace=workspace,
        write_roots=(workspace / "cache" / "apps",),
        granted_roots=(repo,),
    )

    pins = {
        workspace / ".corsia",
        workspace / "ctl",
        workspace / "cache",
        workspace,
        repo,
    }
    assert set(policy.ancestor_pins) == {Path(path).resolve() for path in pins}
    rules = policy.sandbox_rules().splitlines()
    for pin in policy.ancestor_pins:
        assert f'(deny file-write* (literal "{sandbox_literal(pin)}"))' in rules
    assert len(rules) == len(set(rules))
    assert tmp_path.resolve() not in policy.ancestor_pins


def test_ancestors_outside_every_granted_root_are_not_pinned(tmp_path) -> None:
    from tools.host_path_policy import ProtectedHostPathPolicy

    workspace = tmp_path / "ws"
    policy = ProtectedHostPathPolicy(
        home=tmp_path / "home", state_root=tmp_path / "state", workspace=workspace,
    )

    assert set(policy.ancestor_pins) == {(workspace / ".corsia").resolve(), workspace.resolve()}


def test_hard_floor_ignores_path_case(tmp_path):
    from tools.host_path_policy import ProtectedHostPathPolicy

    home = tmp_path / "home"
    state_root = tmp_path / "state"
    (home / ".ssh").mkdir(parents=True)
    (state_root / "keys").mkdir(parents=True)
    policy = ProtectedHostPathPolicy(home=home, state_root=state_root)

    assert policy.ordinary_denial(home / ".SSH" / "ID_ED25519", for_write=False)
    assert policy.hard_floor_denial(state_root / "KEYS" / "provider")
    assert policy.ordinary_denial(home / "notes" / "ssh.txt", for_write=False) is None
