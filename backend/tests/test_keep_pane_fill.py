"""Pane cache fills survive the invalidation and refresh lifecycle."""
from datetime import datetime, timezone

from infra.database import get_db
from registry import models
from tests.registry_helpers import make_session


def _setup(monkeypatch):
    from api import registry_pane
    from infra import config
    from registry import keep_pane

    db = get_db()
    thread = make_session(db, prefix='pane-fill')
    root = config.WORKSPACE / '.threads' / thread / 'working'
    entries = [root / f'entry-{number}.md' for number in range(2)]
    root.mkdir(parents=True, exist_ok=True)
    artifacts = []
    for entry in entries:
        entry.write_text('test')
        artifacts.append(models.register_artifact(integration='local', type='document', external_id=str(entry),
                                                   path=str(entry), parent_thread_id=thread, db=db))
    db.close()
    clock = [1000.0]
    monkeypatch.setattr(registry_pane, '_refresh_clock', lambda: clock[0])
    registry_pane._keep_refreshed_at[thread] = clock[0]
    count = []
    original = keep_pane.keep_state

    def counted(*args, **kwargs):
        count.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(keep_pane, 'keep_state', counted)
    return thread, root, entries, artifacts, count, clock


def _open(client, thread):
    from auth_fixtures import OWNER_TOKEN

    response = client.get(f'/api/threads/{thread}/artifacts', params={'token': OWNER_TOKEN})
    assert response.status_code == 200, response.text
    return response.json()


def test_invalidation_fills_once_inside_refresh_window(integration_client, monkeypatch):
    thread, root, entries, _, count, _ = _setup(monkeypatch)
    _open(integration_client, thread)
    assert len(count) == 2
    count.clear()
    _open(integration_client, thread)
    assert count == []
    db = get_db()
    try:
        models.register_artifact(integration='local', type='document', external_id=str(root), path=str(root),
                                 parent_thread_id=thread, db=db)
    finally:
        db.close()
    _open(integration_client, thread)
    assert len(count) == 2
    count.clear()
    _open(integration_client, thread)
    assert count == []

    from infra import config
    project = config.WORKSPACE / 'projects' / 'fill-project'
    repo = project / 'repo'
    (repo / '.git').mkdir(parents=True)
    now = datetime.now(timezone.utc).isoformat()
    db = get_db()
    try:
        db.execute('INSERT INTO projects(id,name,path,created_at,updated_at) VALUES (?,?,?,?,?)',
                   ('fill-project', 'fill-project', str(project), now, now))
        db.execute('INSERT INTO project_repo_policies(project_id,repo_name,repo_path) VALUES (?,?,?)',
                   ('fill-project', 'repo', str(repo)))
        db.commit()
    finally:
        db.close()
    _open(integration_client, thread)
    assert len(count) == 2
    count.clear()
    _open(integration_client, thread)
    assert count == []


def test_unresolved_registration_is_healed_by_full_refresh(integration_client, monkeypatch):
    from infra import config
    from registry.keep_facts import cached_states

    thread, _, _, _, _, clock = _setup(monkeypatch)
    entry = config.WORKSPACE / '.threads' / thread / 'scratch'
    entry.mkdir(parents=True)
    child = entry / 'result.md'
    child.write_text('x')
    db = get_db()
    try:
        models.register_artifact(integration='local', type='document', external_id=str(child),
                                 path=str(child), parent_thread_id=thread, retention='ephemeral', db=db)
    finally:
        db.close()
    _open(integration_client, thread)
    alias = config.WORKSPACE.parent / 'unresolved-workspace'
    alias.symlink_to(config.WORKSPACE, target_is_directory=True)
    unresolved = alias / child.relative_to(config.WORKSPACE)
    db = get_db()
    try:
        now = datetime.now(timezone.utc).isoformat()
        db.execute("INSERT INTO artifact_identities(id,integration,type,external_id,title,path,state,retention,created_at,updated_at) VALUES ('alias-identity','local','document',?,'alias',?,'active','durable',?,?)", (str(unresolved), str(unresolved), now, now))
        db.execute("INSERT INTO artifact_registrations(id,artifact_id,parent_thread_id,relationship_state,surfacing,created_at,updated_at) VALUES ('alias-registration','alias-identity',?,'owner-active','visible',?,?)", (thread, now, now))
        db.commit()
        assert not cached_states(db, [child.resolve()])[child.resolve()]['kept']
    finally:
        db.close()
    _open(integration_client, thread)
    db = get_db()
    try:
        assert not cached_states(db, [child.resolve()])[child.resolve()]['kept']
    finally:
        db.close()
    clock[0] += 601
    _open(integration_client, thread)
    db = get_db()
    try:
        state = cached_states(db, [child.resolve()])[child.resolve()]
        assert state['kept'] and state['source'] == 'registration'
    finally:
        db.close()


def test_generation_change_discards_response_fill(integration_client, monkeypatch):
    from registry import keep_pane
    from registry.keep_facts import cached_states
    from registry.keep_store import write_keep

    thread, _, entries, _, _, _ = _setup(monkeypatch)
    original = keep_pane.keep_state
    changed = []

    def mutate(*args, **kwargs):
        state = original(*args, **kwargs)
        if not changed:
            db = get_db()
            try:
                write_keep(entries[0], kind='person', by_id='owner', source='manual', db=db)
            finally:
                db.close()
            changed.append(True)
        return state

    monkeypatch.setattr(keep_pane, 'keep_state', mutate)
    _open(integration_client, thread)
    db = get_db()
    try:
        assert cached_states(db, [entry.resolve() for entry in entries]) == {}
    finally:
        db.close()
    monkeypatch.setattr(keep_pane, 'keep_state', original)
    _open(integration_client, thread)
    db = get_db()
    try:
        states = cached_states(db, [entry.resolve() for entry in entries])
        assert len(states) == 2 and states[entries[0].resolve()]['kept']
    finally:
        db.close()


def test_aborted_refresh_does_not_start_window(integration_client, monkeypatch):
    from api import registry_pane
    from registry import keep_facts

    thread, _, _, _, _, _ = _setup(monkeypatch)
    registry_pane._keep_refreshed_at.pop(thread)
    calls = []
    monkeypatch.setattr(keep_facts, 'refresh_for_thread', lambda owner: calls.append(owner) or False)
    _open(integration_client, thread)
    assert thread not in registry_pane._keep_refreshed_at
    _open(integration_client, thread)
    assert calls == [thread, thread]
    assert thread not in registry_pane._keep_refreshed_at


def test_pin_and_surfacing_do_not_invalidate(integration_client, monkeypatch):
    from registry.keep_facts import cached_states
    from registry.pinning import update_pinned

    thread, _, entries, artifacts, count, _ = _setup(monkeypatch)
    _open(integration_client, thread)
    db = get_db()
    try:
        update_pinned(artifacts[0]['id'], pinned=True, parent_thread_id=thread, db=db)
        db.execute("UPDATE artifact_registrations SET surfacing='quiet' WHERE artifact_id=?", (artifacts[0]['id'],))
        db.commit()
        assert entries[0].resolve() in cached_states(db, [entries[0].resolve()])
    finally:
        db.close()
    count.clear()
    _open(integration_client, thread)
    assert count == []


def test_repair_of_deleted_file_does_not_cold_fill_next_open(integration_client, monkeypatch):
    thread, _, entries, artifacts, count, _ = _setup(monkeypatch)
    _open(integration_client, thread)
    entries[0].unlink()
    count.clear()
    _open(integration_client, thread)
    db = get_db()
    try:
        assert db.execute('SELECT state FROM artifact_identities WHERE id=?', (artifacts[0]['id'],)).fetchone()[0] != 'active'
    finally:
        db.close()
    count.clear()
    _open(integration_client, thread)
    assert count == []


def test_presence_before_first_open_persists_computed_rows(integration_client, monkeypatch):
    from ws.presence_control import _keep_visible_artifact

    thread, _, _, artifacts, count, _ = _setup(monkeypatch)
    assert _keep_visible_artifact(thread, 'steve', artifacts[0]['id']) is not None
    _open(integration_client, thread)
    assert len(count) == 2
    count.clear()
    _open(integration_client, thread)
    assert count == []
