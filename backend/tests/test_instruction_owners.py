"""Who may own an instruction or standards file, and the default owner an ownerless one gets.

Real registry, real loaders, a fresh workspace per test: nothing in ``registry`` or the context
loaders is stubbed.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from infra.conductor import WORKSPACE_SCOPE, set_scope_coordinator
from infra.database import get_db
from registry import service as registry_service
from registry.instruction_owners import (
    InstructionFile, agent_owners, assign_missing_owners, check_owner_change, classify, default_owner,
    is_allowed_owner, recorded_owner,
)
from tests.event_routing_helpers import mk_session
from tests.project_ref_helpers import project_ref, select_workspace, write_project_context
from tests.skill_sidecar_helpers import workflow_skill


@pytest.fixture
def workspace(isolated_db, tmp_path, monkeypatch):
    root = (tmp_path / "workspace").resolve()
    (root / "context").mkdir(parents=True)
    select_workspace(monkeypatch, root)
    monkeypatch.setattr(registry_service, "get_allowed_dirs_rw", lambda **_kwargs: [root])
    return root


def _project(root: Path, slug: str, *, conductor: str | None) -> str:
    db = get_db()
    try:
        db.execute(
            "INSERT INTO projects (id, name, path, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (slug, slug, project_ref(slug), "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"))
        db.commit()
        write_project_context(root, slug)
        if conductor:
            mk_session(conductor, project_id=slug)
            assert set_scope_coordinator(slug, conductor, db=db)
            db.commit()
        return slug
    finally:
        db.close()


def _lead(name="lead-agent") -> str:
    lead = mk_session(name)
    db = get_db()
    try:
        assert set_scope_coordinator(WORKSPACE_SCOPE, lead, db=db)
        db.commit()
    finally:
        db.close()
    return lead


def _with_db(fn):
    db = get_db()
    try:
        return fn(db)
    finally:
        db.close()


# --- the predicate, one test per branch -------------------------------------------------------

def test_workspace_file_allows_the_person_and_the_corsia_agent_only(workspace):
    lead, other = _lead(), mk_session("other-agent")
    file = _with_db(lambda db: classify(workspace / "context" / "X.md", workspace=workspace, db=db))
    assert file == InstructionFile(workspace / "context" / "X.md", "workspace", WORKSPACE_SCOPE)
    for owner, ok in (("ui", True), (lead, True), (other, False), (None, False)):
        assert _with_db(lambda db: is_allowed_owner(owner, file, db=db)) is ok, owner


def test_project_file_allows_its_own_sentinel_with_and_without_a_conductor(workspace):
    _project(workspace, "led", conductor="led-conductor")
    _project(workspace, "bare", conductor=None)
    led = _with_db(lambda db: classify(workspace / "projects/led/context/PROJECT.md", workspace=workspace, db=db))
    bare = _with_db(lambda db: classify(workspace / "projects/bare/context/PROJECT.md", workspace=workspace, db=db))
    assert (led.scope, led.scope_id, bare.scope, bare.scope_id) == ("project", "led", "project", "bare")
    assert _with_db(lambda db: agent_owners(led, db=db)) == ("led-conductor", "project:led")
    assert _with_db(lambda db: agent_owners(bare, db=db)) == ("project:bare",)
    assert _with_db(lambda db: is_allowed_owner("ui", led, db=db))
    assert not _with_db(lambda db: is_allowed_owner("project:led", bare, db=db))
    assert not _with_db(lambda db: is_allowed_owner(mk_session("stranger"), led, db=db))


def test_role_file_is_an_instruction_file_and_an_unknown_role_is_not(workspace):
    def read(db):
        return (classify(workspace / "context/roles/conductor/10-x.md", workspace=workspace, db=db),
                classify(workspace / "context/roles/nobody/10-x.md", workspace=workspace, db=db),
                classify(workspace / "shared/notes/x.md", workspace=workspace, db=db))
    role, unknown, ordinary = _with_db(read)
    assert role is not None and role.scope == "workspace"
    assert unknown is None and ordinary is None


def test_agent_file_allows_that_agent_or_the_person(workspace):
    _lead()
    agent, other = mk_session("agent-a"), mk_session("agent-b")
    path = workspace / ".threads" / agent / "context" / "RESPONSIBILITY.md"
    file = _with_db(lambda db: classify(path, workspace=workspace, db=db))
    assert (file.scope, file.scope_id) == ("agent", agent)
    for owner, ok in ((agent, True), ("ui", True), (other, False), ("lead-agent", False), (None, False)):
        assert _with_db(lambda db: is_allowed_owner(owner, file, db=db)) is ok, owner
    own_standards = workspace / ".threads" / agent / "shared" / "standards"
    standards = _with_db(lambda db: classify(own_standards / "ship.md", workspace=workspace, db=db))
    assert (standards.scope, standards.workflow_ref) == ("agent", "ship")
    assert _with_db(lambda db: agent_owners(standards, db=db)) == (agent,)  # no ship workflow yet
    workflow_skill(workspace, "ship", owner=mk_session("wf-owner"))
    assert _with_db(lambda db: agent_owners(standards, db=db)) == (agent, "wf-owner")
    assert _with_db(lambda db: default_owner(standards, db=db)) == agent


def test_standards_file_follows_its_workflow_owner_when_there_is_one(workspace):
    lead, owner = _lead(), mk_session("workflow-owner")
    workflow_skill(workspace, "ship", owner=owner)
    workflow_skill(workspace, "tidy")
    owned, unowned, unknown = (
        _with_db(lambda db: classify(workspace / "shared/standards" / name, workspace=workspace, db=db))
        for name in ("ship.md", "tidy.md", "nothing.md"))
    assert owned.workflow_ref == "ship"
    assert _with_db(lambda db: agent_owners(owned, db=db)) == (owner,)
    assert not _with_db(lambda db: is_allowed_owner(lead, owned, db=db))
    assert _with_db(lambda db: agent_owners(unowned, db=db)) == (lead,)
    assert _with_db(lambda db: agent_owners(unknown, db=db)) == (lead,)


def test_a_project_with_no_conductor_reads_no_workflow_owner(workspace):
    _project(workspace, "bare", conductor=None)
    workflow_skill(workspace, "ship", owner=mk_session("workflow-owner"))
    file = _with_db(lambda db: classify(
        workspace / "projects/bare/shared/standards/ship.md", workspace=workspace, db=db))
    assert _with_db(lambda db: agent_owners(file, db=db)) == ("project:bare",)


# --- default owners ------------------------------------------------------------------------------

def test_default_owner_is_the_lead_the_project_or_the_agent(workspace):
    lead = _lead()
    _project(workspace, "bare", conductor=None)
    agent = mk_session("agent-a")

    def defaults(db):
        return [default_owner(classify(path, workspace=workspace, db=db), db=db) for path in (
            workspace / "context/X.md", workspace / "projects/bare/context/PROJECT.md",
            workspace / ".threads" / agent / "context" / "RESPONSIBILITY.md")]
    assert _with_db(defaults) == [lead, "project:bare", agent]


def test_the_default_owner_is_an_allowed_owner_for_every_kind_of_file(workspace):
    _lead()
    _project(workspace, "led", conductor="led-conductor")
    _project(workspace, "bare", conductor=None)
    agent = mk_session("agent-a")
    workflow_skill(workspace, "ship", owner=mk_session("workflow-owner"))
    own = f".threads/{agent}"
    shapes = [
        "context/X.md", "context/roles/conductor/10-x.md", "shared/standards/ship.md", "shared/standards/tidy.md",
        "projects/led/context/PROJECT.md", "projects/led/shared/standards/ship.md",
        "projects/bare/context/PROJECT.md", "projects/bare/shared/standards/ship.md",
        f"{own}/context/RESPONSIBILITY.md", f"{own}/shared/standards/ship.md",
    ]

    def judged(db):
        files = [classify(workspace / relative, workspace=workspace, db=db) for relative in shapes]
        return [(default_owner(file, db=db), is_allowed_owner(default_owner(file, db=db), file, db=db)) for file in files]
    owners = _with_db(judged)
    assert [relative for relative, (owner, ok) in zip(shapes, owners) if owner is None or not ok] == []
    assert owners[2][0] == owners[5][0] == "workflow-owner"


def test_an_ownerless_standards_file_goes_to_its_workflows_owner_and_then_passes(workspace):
    lead, owner = _lead(), mk_session("workflow-owner")
    workflow_skill(workspace, "ship", owner=owner)
    path = workspace / "shared" / "standards" / "ship.md"
    path.parent.mkdir(parents=True)
    path.write_text("Be careful.\n")

    assert _with_db(lambda db: assign_missing_owners(workspace, db=db)) == (1, 0)

    assert _with_db(lambda db: recorded_owner(path, db=db)) == owner
    file = _with_db(lambda db: classify(path, workspace=workspace, db=db))
    assert _with_db(lambda db: is_allowed_owner(recorded_owner(path, db=db), file, db=db))
    assert _with_db(lambda db: check_owner_change(path, owner, workspace=workspace, db=db)).refusal is None
    assert _with_db(lambda db: check_owner_change(path, lead, workspace=workspace, db=db)).refusal is not None


def test_existing_install_gets_owners_for_its_unregistered_files_and_they_load(workspace):
    from core.workspace_context_sources import workspace_context_source_entries

    lead = _lead()
    _project(workspace, "led", conductor="led-conductor")
    agent = mk_session("agent-a")
    legacy = workspace / "context" / "LEGACY.md"
    legacy.write_text("# legacy\n")
    own = workspace / ".threads" / agent / "context" / "RESPONSIBILITY.md"
    own.parent.mkdir(parents=True)
    own.write_text("# mine\n")
    orphan = workspace / ".threads" / "gone-thread" / "context" / "OLD.md"
    orphan.parent.mkdir(parents=True)
    orphan.write_text("# nobody\n")
    kept = workspace / "context" / "KEPT.md"
    kept.write_text("# the person's\n")
    _with_db(lambda db: (registry_service.register_write_strict("ui", str(kept), db=db), db.commit()))

    registered, failed = _with_db(lambda db: assign_missing_owners(workspace, db=db))

    assert failed == 0 and registered == 4  # LEGACY, the agent's own, and the project's two files
    assert _with_db(lambda db: recorded_owner(legacy, db=db)) == lead
    assert _with_db(lambda db: recorded_owner(own, db=db)) == agent
    assert _with_db(lambda db: recorded_owner(workspace / "projects/led/context/PROJECT.md", db=db)) == "led-conductor"
    assert _with_db(lambda db: recorded_owner(orphan, db=db)) is None
    assert _with_db(lambda db: recorded_owner(kept, db=db)) == "ui"
    loaded = _with_db(lambda db: workspace_context_source_entries(workspace, db=db))
    assert any(row.metadata["path"] == str(legacy) and row.inclusion == "included" for row in loaded)
    assert _with_db(lambda db: assign_missing_owners(workspace, db=db)) == (0, 0)


def test_a_failed_default_is_logged_and_the_rest_carry_on(workspace, monkeypatch, caplog):
    import registry.instruction_owners as owners

    _lead()
    for name in ("A.md", "B.md"):
        (workspace / "context" / name).write_text("# x\n")
    real = owners.ensure_owner
    monkeypatch.setattr(owners, "ensure_owner", lambda path, **kw: (
        (_ for _ in ()).throw(RuntimeError("boom")) if Path(path).name == "A.md" else real(path, **kw)))
    assert _with_db(lambda db: assign_missing_owners(workspace, db=db)) == (1, 1)


def test_no_default_goes_to_a_file_in_a_missing_agents_folder_but_a_named_owner_does(workspace):
    from registry.instruction_owners import ensure_owner

    path = workspace / ".threads" / "gone-thread" / "context" / "NOTE.md"
    path.parent.mkdir(parents=True)
    path.write_text("# nobody\n")

    assert _with_db(lambda db: ensure_owner(path, workspace=workspace, db=db)) is None
    assert _with_db(lambda db: registry_service.find_file_identity(str(path), db=db)) is None
    assert _with_db(lambda db: ensure_owner(path, workspace=workspace, db=db, owner="ui")) == "ui"
    assert _with_db(lambda db: recorded_owner(path, db=db)) == "ui"


def _file_lists(owners) -> dict[str, list[str]]:
    """What each owner's file list shows, through the list's own predicate."""
    from registry.view import _artifacts_for_thread

    return _with_db(lambda db: {
        owner: sorted(row["id"] for row in _artifacts_for_thread(db, owner)) for owner in owners})


def _rows_taken_out() -> int:
    return _with_db(lambda db: db.execute(
        "SELECT COUNT(*) FROM artifact_registration_events WHERE event_type='ownership_row_retired' "
        "AND json_extract(metadata,'$.trigger')='instruction_default_owner'").fetchone()[0])


def test_recording_owners_changes_no_file_list_and_each_owner_still_reads(workspace):
    from registry import ownership

    lead = _lead()
    _project(workspace, "led", conductor="led-conductor")
    _project(workspace, "solo", conductor=None)
    agent, reader = mk_session("agent-a"), mk_session("agent-b")
    legacy = workspace / "context" / "LEGACY.md"
    legacy.write_text("# legacy\n")
    own = workspace / ".threads" / agent / "context" / "RESPONSIBILITY.md"
    seen = workspace / ".threads" / reader / "context" / "RESPONSIBILITY.md"
    for path in (own, seen):
        path.parent.mkdir(parents=True)
        path.write_text("# mine\n")
    handed = workspace / "context" / "HANDED.md"
    handed.write_text("# given up\n")

    def released(path: Path):
        # A file its agent's list already shows, with no owner: registered, then released.
        def run(db) -> str:
            row = registry_service.register_write_strict(reader, str(path), db=db)
            db.commit()
            ownership.release_artifact(
                integration=row["integration"], type=row["type"], external_id=row["external_id"],
                actor_thread_id=None, authority="test", reason="test", source_path="test:release", db=db)
            db.commit()
            return str(row["id"])
        return _with_db(run)

    shown = sorted([released(seen), released(handed)])
    owners = (lead, "led-conductor", agent, reader, "ui", "project:led", "project:solo")
    before = _file_lists(owners)
    assert before[reader] == shown
    assert _with_db(lambda db: (recorded_owner(seen, db=db), recorded_owner(handed, db=db))) == (None, None)

    assert _with_db(lambda db: assign_missing_owners(workspace, db=db)) == (8, 0)

    assert _file_lists(owners) == before  # no list gained a row, and the rows already shown are still there
    expected = {
        legacy: lead, own: agent, seen: reader, handed: lead,
        workspace / "projects/led/context/PROJECT.md": "led-conductor",
        workspace / "projects/solo/context/PROJECT.md": "project:solo",
    }
    for path, owner in expected.items():
        assert _with_db(lambda db, path=path: recorded_owner(path, db=db)) == owner
        file = _with_db(lambda db, path=path: classify(path, workspace=workspace, db=db))
        assert _with_db(lambda db, file=file, owner=owner: is_allowed_owner(owner, file, db=db))
    assert _rows_taken_out() == 6  # one per file the registry had never seen

    assert _with_db(lambda db: assign_missing_owners(workspace, db=db)) == (0, 0)
    assert _file_lists(owners) == before and _rows_taken_out() == 6


# --- creation routes -----------------------------------------------------------------------------

PASSWORD = "probe-Passw0rd-long-enough!"


def test_a_fresh_install_profile_is_owned_by_the_corsia_agent_and_loads(isolated_db, tmp_path, monkeypatch):
    from core.workspace_context_sources import workspace_context_source_entries
    from infra import accounts, config, user_profile
    from infra.corsia_agent import get_corsia_agent
    from infra.database import write_transaction

    root = (tmp_path / "fresh").resolve()
    root.mkdir()
    select_workspace(monkeypatch, root)
    with write_transaction(None, scope="fresh_install") as db:
        db.execute("DELETE FROM auth_tokens")
        db.execute("DELETE FROM users")
    accounts.create_first_account("newcomer", PASSWORD, full_name="New Comer", first_run_path="script")

    lead = get_corsia_agent()
    profile = config.WORKSPACE / user_profile.PROFILE_RELATIVE_PATH
    assert lead and profile.is_file()
    assert _with_db(lambda db: recorded_owner(profile, db=db)) == lead
    loaded = _with_db(lambda db: workspace_context_source_entries(root, db=db))
    assert [row.inclusion for row in loaded if row.metadata["path"] == str(profile)] == ["included"]
    # the no-projects workspace: its lead is the CORSIA agent, and the profile passes the rule
    file = _with_db(lambda db: classify(profile, workspace=root, db=db))
    assert _with_db(lambda db: is_allowed_owner(lead, file, db=db))


@pytest.mark.asyncio
async def test_installed_responsibility_is_owned_by_its_agent(workspace):
    import json

    from tools.conductor_instruction_create import ConductorInstructionFileCreateTool

    lead = _lead()
    target = mk_session("agent-target")
    receipt = json.loads(await ConductorInstructionFileCreateTool().execute(
        target_thread_id=target, kind="responsibility", expected_revision="absent",
        content="# Responsibility\n", _thread_id=lead))
    assert receipt["ok"], receipt
    assert _with_db(lambda db: recorded_owner(Path(receipt["path"]), db=db)) == target
