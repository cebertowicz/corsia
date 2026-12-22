"""Every instruction file on a real install's owner table keeps its owner, passes the rule, and loads.

The table: a workspace profile owned by the person, three workspace files owned by the CORSIA agent,
two projects (one with seven context files, one with three) owned by the project or the person, and
three role files. Rebuilt on a fresh workspace with the same kinds of owner, then read through the real
collector (``collect_context_sources``) and the real registry.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from infra.conductor import WORKSPACE_SCOPE, set_scope_coordinator
from infra.database import get_db
from registry import service as registry_service
from registry.instruction_owners import assign_missing_owners, classify, is_allowed_owner, recorded_owner
from tests.project_ref_helpers import project_ref, select_workspace

LEAD, MAIN_CONDUCTOR, SIDE_CONDUCTOR, MEMBER = "corsia-agent", "main-conductor", "side-conductor", "member"

# (path, owner); owner "lead" stands for the CORSIA agent and "project:<id>" for that project.
TABLE = [
    ("context/50-USER-PROFILE.md", "ui"),
    ("context/GITHUB.md", LEAD),
    ("context/LOCAL-POSTGRES.md", LEAD),
    ("context/SPAWN-POLICY.md", LEAD),
    ("projects/main/context/PROJECT.md", "project:main"),
    ("projects/main/context/SAFETY-INVARIANTS.md", "project:main"),
    ("projects/main/context/COORDINATION-MODEL.md", "project:main"),
    ("projects/main/context/COORDINATION-CORE.md", "ui"),
    ("projects/main/context/PRIORITIES.md", "ui"),
    ("projects/main/context/SOURCES.md", "ui"),
    ("projects/main/context/WHO-DECIDES.md", "ui"),
    ("projects/side/context/PROJECT.md", "project:side"),
    ("projects/side/context/COORDINATION-MODEL.md", "project:side"),
    ("projects/side/context/PRIORITIES.md", "ui"),
    ("context/roles/conductor/10-workspace-conductor.md", LEAD),
    ("context/roles/corsia_agent/10-workspace-conductor.md", LEAD),
    ("projects/main/context/roles/agent/10-addendum.md", "ui"),
]


@pytest.fixture
def install(isolated_db, tmp_path, monkeypatch):
    from infra.corsia_agent import set_corsia_agent

    root = (tmp_path / "workspace").resolve()
    (root / "context").mkdir(parents=True)
    select_workspace(monkeypatch, root)
    monkeypatch.setattr(registry_service, "get_allowed_dirs_rw", lambda **_kwargs: [root])
    db = get_db()
    try:
        for project in ("main", "side"):
            db.execute("INSERT INTO projects (id,name,path,created_at,updated_at) VALUES (?,?,?,'t','t')",
                       (project, project.title(), project_ref(project)))
        for thread, project in ((LEAD, None), (MAIN_CONDUCTOR, "main"), (SIDE_CONDUCTOR, "side"), (MEMBER, "main")):
            db.execute("INSERT INTO threads (id,user_id,title,agent_enabled,project_id,created_at,updated_at) "
                       "VALUES (?,'user-1',?,1,?,'t','t')", (thread, thread, project))
        db.commit()
        set_corsia_agent(LEAD, db=db)
        db.commit()
        for scope, lead in ((WORKSPACE_SCOPE, LEAD), ("main", MAIN_CONDUCTOR), ("side", SIDE_CONDUCTOR)):
            assert set_scope_coordinator(scope, lead, db=db)
            db.commit()
        for relative, owner in TABLE:
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"# {path.stem}\n")
            registry_service.register_write_strict(owner, str(path), db=db)
        db.commit()
    finally:
        db.close()
    return root


def _loaded(thread: str, root: Path, project: str | None) -> set[Path]:
    from core.dynamic_context_registry import collect_context_sources

    db = get_db()
    try:
        sources = collect_context_sources(thread_id=thread, project_id=project, workspace=root, db=db).sources
    finally:
        db.close()
    return {Path(s.metadata["path"]).resolve() for s in sources
            if s.inclusion == "included" and s.metadata.get("path")}


def test_every_file_on_the_table_passes_keeps_its_owner_and_loads(install):
    root = install
    db = get_db()
    try:
        for relative, owner in TABLE:
            file = classify(root / relative, workspace=root, db=db)
            assert file is not None, relative
            assert is_allowed_owner(recorded_owner(root / relative, db=db), file, db=db), relative
        assert assign_missing_owners(root, db=db) == (0, 0)  # the startup pass changes none of them
        assert [recorded_owner(root / relative, db=db) for relative, _ in TABLE] == [owner for _, owner in TABLE]
    finally:
        db.close()

    loaded = (_loaded(LEAD, root, None) | _loaded(MAIN_CONDUCTOR, root, "main")
              | _loaded(SIDE_CONDUCTOR, root, "side") | _loaded(MEMBER, root, "main"))
    missing = [relative for relative, _ in TABLE if (root / relative).resolve() not in loaded]
    assert missing == []
