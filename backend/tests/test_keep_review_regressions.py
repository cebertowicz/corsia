"""Regression coverage for failed Keep computations."""
from datetime import datetime, timezone

import pytest
from infra.database import get_db
from tests.test_keep_pane_read import _open, _register, _setup


def test_invalid_inventory_never_caches_outside(integration_client, monkeypatch, caplog, request):
    from infra import config
    from tests.registry_helpers import refresh_all_work_areas

    thread, _, entries, _, _ = _setup(monkeypatch)
    project = config.WORKSPACE / 'projects' / 'bad-project'
    project.mkdir(parents=True, exist_ok=True)
    db = get_db()
    try:
        now = datetime.now(timezone.utc).isoformat()
        db.execute('INSERT INTO projects(id,name,path,created_at,updated_at) VALUES (?,?,?,?,?)',
                   ('bad-project', 'bad-project', str(project), now, now))
        db.execute('INSERT INTO project_repo_policies(project_id,repo_name,repo_path) VALUES (?,?,?)',
                   ('bad-project', '.hidden', '/srv/repo'))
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
    assert refresh_all_work_areas() is False
    _open(integration_client, thread)
    db = get_db()
    try:
        for entry in entries:
            assert db.execute('SELECT count(*) FROM file_keep_paths WHERE path=?', (str(entry.resolve()),)).fetchone()[0] == 0
            assert db.execute('SELECT count(*) FROM file_keep_entry_facts WHERE path=?', (str(entry.resolve()),)).fetchone()[0] == 0
    finally:
        db.close()
    assert 'WorkAreas' in caplog.text and 'policy' in caplog.text


def test_failed_walk_does_not_cache_entry(integration_client, monkeypatch, caplog):
    from registry import keep_facts
    from tests.registry_helpers import refresh_all_work_areas
    thread, root, _, _, _ = _setup(monkeypatch)
    entries = [root / 'unreadable', root / 'readable']
    for entry in entries:
        entry.mkdir()
        _register(thread, entry)
    original = refresh_all_work_areas
    from core import file_cleanup_dates
    actual = file_cleanup_dates.entry_facts
    def walk(path, *args, **kwargs):
        if str(path) == str(entries[0]):
            raise OSError('walk failed')
        return actual(path, *args, **kwargs)
    monkeypatch.setattr(file_cleanup_dates, 'entry_facts', walk)
    assert original()
    db = get_db()
    try:
        assert keep_facts.cached_states(db, [e.resolve() for e in entries]).keys() == {entries[1].resolve()}
    finally:
        db.close()
    assert 'walk failed' in caplog.text


def test_pane_failed_read_is_logged_and_not_cached(integration_client, monkeypatch, caplog):
    from registry import keep_pane
    from registry.keep_facts import cached_states
    thread, _, entries, _, _ = _setup(monkeypatch)
    original = keep_pane.keep_state
    def walk(path, *args, **kwargs):
        if str(path) == str(entries[0]):
            raise OSError('pane walk failed')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(keep_pane, 'keep_state', walk)
    _open(integration_client, thread)
    db = get_db()
    try:
        assert cached_states(db, [e.resolve() for e in entries]) == {}
    finally:
        db.close()
    assert 'pane walk failed' in caplog.text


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
