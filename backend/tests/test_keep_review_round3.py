"""Regression tests for Keep invalidation and unknown pane state."""
from datetime import datetime, timezone

import pytest
from registry import models
from tests.registry_helpers import make_session
from infra.database import get_db


@pytest.fixture
def db(isolated_db):
    return get_db()


@pytest.mark.parametrize('operation', ['insert', 'retire', 'delete', 'path', 'state', 'invalidate'])
def test_deleting_facts_removes_mappings(db, tmp_path, operation):
    from registry.keep_facts import invalidate
    now = datetime.now(timezone.utc).isoformat()
    owner = make_session(db, prefix='mapping')
    entry = tmp_path / 'entry'
    child = entry / 'child'
    artifact = models.register_artifact(integration='local', type='document', external_id=str(child),
                                        path=str(child), parent_thread_id=owner, db=db)
    assert db.execute('PRAGMA foreign_keys').fetchone()[0] == 0
    db.execute('INSERT INTO file_keep_entry_facts VALUES (?,?,?,?,?,?,?,?)',
               (str(entry), str(tmp_path), 1, 0, None, None, 0, now))
    db.execute('INSERT INTO file_keep_paths VALUES (?,?)', (str(child), str(entry)))
    if operation == 'insert':
        subscriber = make_session(db, prefix='mapping-subscriber')
        db.execute("INSERT INTO artifact_registrations(id,artifact_id,parent_thread_id,relationship_state,surfacing,created_at,updated_at) VALUES (?,?,?,'subscriber-recent','visible',?,?)", ('extra', artifact['id'], subscriber, now, now))
    elif operation == 'retire':
        db.execute('UPDATE artifact_registrations SET retired_at=? WHERE artifact_id=?', (now, artifact['id']))
    elif operation == 'delete':
        db.execute('DELETE FROM artifact_registrations WHERE artifact_id=?', (artifact['id'],))
    elif operation == 'path':
        db.execute('UPDATE artifact_identities SET path=? WHERE id=?', (str(tmp_path / 'other'), artifact['id']))
    elif operation == 'state':
        db.execute("UPDATE artifact_identities SET state='tombstone' WHERE id=?", (artifact['id'],))
    else:
        invalidate(db, child)
    assert db.execute('SELECT count(*) FROM file_keep_paths p LEFT JOIN file_keep_entry_facts f ON f.path=p.entry_path WHERE f.path IS NULL').fetchone()[0] == 0
    assert db.execute('SELECT count(*) FROM file_keep_paths WHERE path=?', (str(child),)).fetchone()[0] == 0


def test_persist_computed_replaces_mapping(db, tmp_path):
    from registry.keep_facts import persist_computed
    now = datetime.now(timezone.utc)
    old, new, child = (tmp_path / name for name in ('old', 'new', 'child'))
    db.execute('INSERT INTO file_keep_entry_facts VALUES (?,?,?,?,?,?,?,?)', (str(old), None, 0, 0, None, None, None, now.isoformat()))
    db.execute('INSERT INTO file_keep_paths VALUES (?,?)', (str(child), str(old)))
    db.commit()
    generation = db.execute('SELECT value FROM file_keep_generation').fetchone()[0]
    assert persist_computed(generation, {child: (new, None, None)}, now)
    assert db.execute('SELECT entry_path FROM file_keep_paths WHERE path=?', (str(child),)).fetchone()[0] == str(new)


@pytest.mark.parametrize('failure', ['inventory', 'walk'])
def test_pane_unknown_and_outside_states(db, tmp_path, monkeypatch, failure):
    from registry import keep_pane
    from registry.view import _items_with_keep
    now = datetime.now(timezone.utc)
    root = tmp_path / '.threads' / 'agent' / 'working'
    bad, good = root / 'bad', root / 'good'
    for path in (bad, good):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('x')
    outside = tmp_path / 'outside'
    outside.write_text('x')
    paths = {str(path): path for path in (bad, good, outside)}
    original_areas = keep_pane.WorkAreas
    if failure == 'inventory':
        monkeypatch.setattr(keep_pane, 'WorkAreas', lambda db, **kw: original_areas(db, workspace=tmp_path, policy_invalid=True))
        fields = keep_pane.pane_keep_fields(db, paths, now)
        assert all(fields[str(path)] == (None, None) for path in (bad, good, outside))
        return
    monkeypatch.setattr(keep_pane, 'WorkAreas', lambda db, **kw: original_areas(db, workspace=tmp_path))
    original_walk = keep_pane.keep_state
    def walk(path, *args, **kwargs):
        if path == str(bad):
            raise OSError('unreadable')
        return original_walk(path, *args, **kwargs)
    monkeypatch.setattr(keep_pane, 'keep_state', walk)
    fields = keep_pane.pane_keep_fields(db, paths, now)
    assert fields[str(bad)] == (None, None)
    assert fields[str(good)][0] is False
    assert str(outside) not in fields
    arts = [{'id': str(i), 'path': str(path), 'integration': 'local', 'type': 'document',
             'external_id': str(path), 'retention': 'ephemeral', 'surfacing': 'visible',
             'relationship_state': 'owner-active', 'state': 'active'}
            for i, path in enumerate((bad, good, outside))]
    items = [item for _, item in _items_with_keep(arts, set(), fields)]
    assert [(item['kept'], item['leave_date']) for item in items][0] == (None, None)
    assert items[1]['kept'] is False and items[2]['kept'] is False


@pytest.mark.parametrize('failure', ['inventory', 'walk'])
def test_unknown_reaches_pane_api(integration_client, integration_workspace, monkeypatch, failure):
    from registry import keep_pane
    from tests.test_keep_pane_fill import _open, _setup
    thread, _, entries, _, _, _ = _setup(monkeypatch)
    outside = integration_workspace / 'outside.md'
    outside.write_text('outside')
    db = get_db()
    try:
        models.register_artifact(integration='local', type='document', external_id=str(outside),
                                 path=str(outside), parent_thread_id=thread, db=db)
        models.register_artifact(integration='local', type='document', external_id='https://example.com/item',
                                 path='https://example.com/item', parent_thread_id=thread, db=db)
        db.commit()
    finally:
        db.close()
    if failure == 'inventory':
        original = keep_pane.WorkAreas
        monkeypatch.setattr(keep_pane, 'WorkAreas', lambda db, **kw: original(db, policy_invalid=True))
    else:
        original = keep_pane.keep_state
        def walk(path, *args, **kwargs):
            if str(path) == str(entries[0]):
                raise OSError('walk failed')
            return original(path, *args, **kwargs)
        monkeypatch.setattr(keep_pane, 'keep_state', walk)
    nodes = {node['path']: node for node in _open(integration_client, thread)['nodes'] if node['kind'] == 'artifact'}
    assert nodes[str(entries[0])]['kept'] is None
    assert nodes[str(entries[0])]['leave_date'] is None
    assert nodes[str(entries[1])]['kept'] is (None if failure == 'inventory' else False)
    assert nodes[str(outside)]['kept'] is (None if failure == 'inventory' else False)
    assert nodes['https://example.com/item']['kept'] is False
