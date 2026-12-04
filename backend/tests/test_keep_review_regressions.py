"""Regression coverage for failed Keep computations."""
from datetime import datetime, timezone

import pytest
from infra.database import get_db
from tests.test_keep_pane_fill import _open, _setup


@pytest.mark.parametrize('failure', ['policy', 'gitdir'])
def test_invalid_inventory_never_caches_outside(integration_client, monkeypatch, tmp_path, caplog, request, failure):
    from registry import keep_facts
    from infra import config

    thread, _, entries, _, _, _ = _setup(monkeypatch)
    project = config.WORKSPACE / 'projects' / 'bad-project'
    repo = project / 'source' / 'repo'
    (repo / '.git' / 'worktrees' / 'broken').mkdir(parents=True, exist_ok=True)
    db = get_db()
    try:
        now = datetime.now(timezone.utc).isoformat()
        db.execute('INSERT INTO projects(id,name,path,created_at,updated_at) VALUES (?,?,?,?,?)',
                   ('bad-project', 'bad-project', str(project), now, now))
        name, path = ('.hidden', '/srv/repo') if failure == 'policy' else ('repo', str(repo))
        db.execute('INSERT INTO project_repo_policies(project_id,repo_name,repo_path) VALUES (?,?,?)',
                   ('bad-project', name, path))
        db.commit()
    finally:
        db.close()
    def cleanup():
        db = get_db()
        try:
            db.execute("DELETE FROM project_repo_policies WHERE project_id='bad-project'")
            db.execute("DELETE FROM projects WHERE id='bad-project'")
            db.commit()
        finally:
            db.close()
    request.addfinalizer(cleanup)
    assert keep_facts.refresh_for_thread(thread) is False
    _open(integration_client, thread)
    db = get_db()
    try:
        for entry in entries:
            assert db.execute('SELECT count(*) FROM file_keep_paths WHERE path=?', (str(entry.resolve()),)).fetchone()[0] == 0
            assert db.execute('SELECT count(*) FROM file_keep_entry_facts WHERE path=?', (str(entry.resolve()),)).fetchone()[0] == 0
    finally:
        db.close()
    assert 'WorkAreas' in caplog.text and ('policy' if failure == 'policy' else 'gitdir') in caplog.text


def test_failed_walk_does_not_cache_entry(integration_client, monkeypatch, caplog):
    from registry import keep_facts
    thread, _, entries, _, _, _ = _setup(monkeypatch)
    original = keep_facts.refresh_for_thread
    from registry import keep_state
    actual = keep_state.keep_state
    def walk(path, *args, **kwargs):
        if str(path) == str(entries[0]):
            raise OSError('walk failed')
        return actual(path, *args, **kwargs)
    monkeypatch.setattr(keep_state, 'keep_state', walk)
    assert original(thread)
    db = get_db()
    try:
        assert keep_facts.cached_states(db, [e.resolve() for e in entries]).keys() == {entries[1].resolve()}
    finally:
        db.close()
    assert 'walk failed' in caplog.text


def test_discarded_refresh_starts_interval(integration_client, monkeypatch):
    from api import registry_pane
    from registry import keep_facts, keep_state
    from registry.keep_store import write_keep
    thread, _, entries, _, _, clock = _setup(monkeypatch)
    _open(integration_client, thread)
    registry_pane._keep_refreshed_at.pop(thread)
    original_walk = keep_state.keep_state
    original_refresh = keep_facts.refresh_for_thread
    walks, results = [], []

    def concurrent_keep(*args, **kwargs):
        result = original_walk(*args, **kwargs)
        walks.append(args[0])
        if len(walks) == 1:
            db = get_db()
            try:
                write_keep(entries[0], kind='person', by_id='user', source='manual', db=db)
                db.commit()
            finally:
                db.close()
        return result

    def refresh(owner):
        result = original_refresh(owner)
        results.append(result)
        return result

    monkeypatch.setattr(keep_state, 'keep_state', concurrent_keep)
    monkeypatch.setattr(keep_facts, 'refresh_for_thread', refresh)
    _open(integration_client, thread)
    assert results == [False]
    assert registry_pane._keep_refreshed_at[thread] == clock[0]
    count = len(walks)
    assert count > 0
    _open(integration_client, thread)
    assert results == [False]
    assert len(walks) == count


def test_pane_failed_walk_is_logged_and_not_cached(integration_client, monkeypatch, caplog):
    from registry import keep_pane
    from registry.keep_facts import cached_states
    thread, _, entries, _, _, _ = _setup(monkeypatch)
    original = keep_pane.keep_state
    def walk(path, *args, **kwargs):
        if str(path) == str(entries[0]):
            raise OSError('pane walk failed')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(keep_pane, 'keep_state', walk)
    _open(integration_client, thread)
    db = get_db()
    try:
        assert set(cached_states(db, [e.resolve() for e in entries])) == {entries[1].resolve()}
    finally:
        db.close()
    assert 'pane walk failed' in caplog.text


def test_raised_refresh_starts_interval(integration_client, monkeypatch):
    from api import registry_pane
    from registry import keep_facts
    thread, _, _, _, _, _ = _setup(monkeypatch)
    registry_pane._keep_refreshed_at.pop(thread)
    calls = []
    def fail(owner):
        calls.append(owner)
        raise OSError('refresh failed')
    monkeypatch.setattr(keep_facts, 'refresh_for_thread', fail)
    _open(integration_client, thread)
    _open(integration_client, thread)
    assert calls == [thread]


def test_comment_survives_failed_keep(integration_client, integration_workspace, monkeypatch, caplog):
    from auth_fixtures import OWNER_TOKEN
    from registry import keep_store
    path = integration_workspace / 'comment-failure.md'
    path.write_text('Hello world')
    registered = integration_client.post(f'/api/files/register?token={OWNER_TOKEN}', json={'path': str(path)})
    assert registered.status_code == 200
    artifact = registered.json()['artifact']['id']
    def fail(*args, **kwargs):
        raise OSError('keep failed')
    monkeypatch.setattr(keep_store, 'write_keep', fail)
    response = integration_client.post(f'/api/artifacts/{artifact}/comments?token={OWNER_TOKEN}', json={'body': 'A comment', 'delivery_policy': 'immediate'})
    assert response.status_code == 200
    assert response.json()['comment']['body'] == 'A comment'
    assert 'keep failed' in caplog.text
