"""The Files list reads Keep answers without walking a folder or storing an estimate."""
from datetime import datetime, timedelta, timezone
import os

import pytest

from infra.database import get_db
from registry import models
from tests.registry_helpers import make_thread, refresh_all_work_areas


def _setup(monkeypatch):
    from infra import config
    from registry import keep_pane

    db = get_db()
    thread = make_thread(db, prefix='pane-read')
    root = config.WORKSPACE / '.threads' / thread / 'working'
    entries = [root / f'entry-{number}.md' for number in range(2)]
    root.mkdir(parents=True, exist_ok=True)
    artifacts = []
    for entry in entries:
        entry.write_text('test')
        artifacts.append(models.register_artifact(integration='local', type='document', external_id=str(entry),
                                                   path=str(entry), parent_thread_id=thread, db=db))
    db.close()
    count = []
    original = keep_pane.keep_state

    def counted(*args, **kwargs):
        count.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(keep_pane, 'keep_state', counted)
    return thread, root, entries, artifacts, count


def _open(client, thread):
    from auth_fixtures import OWNER_TOKEN

    response = client.get(f'/api/threads/{thread}/artifacts', params={'token': OWNER_TOKEN})
    assert response.status_code == 200, response.text
    return response.json()


def _folder_entry(thread, nested_offset_days):
    """A work-area folder whose only file changed nested_offset_days from now."""
    from infra import config

    entry = config.WORKSPACE / '.threads' / thread / 'working' / 'folder'
    nested = entry / 'deep' / 'nested.md'
    nested.parent.mkdir(parents=True)
    nested.write_text('x')
    when = datetime.now(timezone.utc).timestamp() + nested_offset_days * 86400
    os.utime(nested, (when, when))
    return entry, nested


def _register(thread, path):
    db = get_db()
    try:
        return models.register_artifact(integration='local', type='document', external_id=str(path), path=str(path),
                                        parent_thread_id=thread, db=db)
    finally:
        db.close()


def _node(pane, path):
    return next(node for node in pane['nodes'] if node.get('path') == str(path))


def test_pane_open_never_walks_and_never_stores(integration_client, monkeypatch):
    from registry import keep_state, keep_walk

    thread, _, entries, _, count = _setup(monkeypatch)
    entry, _ = _folder_entry(thread, 30)
    db = get_db()
    try:
        models.register_artifact(integration='local', type='document', external_id=str(entry), path=str(entry),
                                 parent_thread_id=thread, db=db)
    finally:
        db.close()

    def refuse(*args, **kwargs):
        raise AssertionError('the Files list walked a folder')

    monkeypatch.setattr(keep_state, 'entry_facts', refuse)
    monkeypatch.setattr(keep_walk, 'entry_facts', refuse)
    for _ in range(2):
        pane = _open(integration_client, thread)
        assert _node(pane, entry)['kept'] is None and _node(pane, entry)['leave_date'] is None
    assert len(count) == 6
    db = get_db()
    try:
        for path in [*entries, entry]:
            params = (str(path.resolve()),)
            assert db.execute('SELECT 1 FROM file_keep_entry_facts WHERE path=?', params).fetchone() is None
            assert db.execute('SELECT 1 FROM file_keep_paths WHERE entry_path=?', params).fetchone() is None
    finally:
        db.close()


def test_estimate_matches_walk_when_the_entry_holds_its_newest_change(integration_client, monkeypatch):
    thread, _, entries, _, _ = _setup(monkeypatch)
    entry, nested = _folder_entry(thread, -1)
    later = datetime.now(timezone.utc).timestamp() + 30 * 86400
    os.utime(entry, (later, later))
    db = get_db()
    try:
        models.register_artifact(integration='local', type='document', external_id=str(entry), path=str(entry),
                                 parent_thread_id=thread, db=db)
    finally:
        db.close()
    estimated = _open(integration_client, thread)
    assert refresh_all_work_areas()
    walked = _open(integration_client, thread)
    for path in entries:
        assert _node(estimated, path)['leave_date'] == _node(walked, path)['leave_date']
        assert _node(estimated, path)['kept'] == _node(walked, path)['kept']
    assert _node(estimated, entry)['kept'] is None and _node(walked, entry)['kept'] is False


def test_unmarked_folder_reads_unknown_until_the_walk(integration_client, monkeypatch):
    thread, _, _, _, _ = _setup(monkeypatch)
    entry, _ = _folder_entry(thread, 30)
    db = get_db()
    try:
        models.register_artifact(integration='local', type='document', external_id=str(entry), path=str(entry),
                                 parent_thread_id=thread, db=db)
    finally:
        db.close()
    estimated = _node(_open(integration_client, thread), entry)
    assert estimated['kept'] is None and estimated['leave_date'] is None
    assert refresh_all_work_areas()
    walked = _node(_open(integration_client, thread), entry)
    assert walked['kept'] is False and walked['leave_date'] is not None


def test_folder_kept_by_a_nested_marker_never_reads_unkept_with_a_date(integration_client, monkeypatch):
    thread, _, _, _, _ = _setup(monkeypatch)
    entry, nested = _folder_entry(thread, -1)
    (nested.parent / '.corsia-keep').write_text('')
    db = get_db()
    try:
        models.register_artifact(integration='local', type='document', external_id=str(entry), path=str(entry),
                                 parent_thread_id=thread, db=db)
    finally:
        db.close()
    estimated = _node(_open(integration_client, thread), entry)
    assert estimated['kept'] is None and estimated['leave_date'] is None
    assert refresh_all_work_areas()
    assert _node(_open(integration_client, thread), entry)['kept'] is True


@pytest.mark.parametrize('walked', [False, True])
def test_passed_estimate_hides_the_date_but_a_walked_one_shows(integration_client, monkeypatch, walked):
    from registry import keep_pane

    thread, _, entries, _, _ = _setup(monkeypatch)
    row = entries[0]
    if walked:
        row, _ = _folder_entry(thread, 0)
        _register(thread, row)
    old = (datetime.now(timezone.utc) - timedelta(days=60)).timestamp()
    db = get_db()
    try:
        db.execute('UPDATE file_cleanup_rollout SET rolled_out_at=? WHERE singleton=1',
                   ((datetime.now(timezone.utc) - timedelta(days=90)).isoformat(),))
        db.commit()
    finally:
        db.close()
    monkeypatch.setattr(keep_pane, '_entry_time', lambda info: old)
    monkeypatch.setattr(keep_pane, 'entry_estimate', lambda entry: (old, None))
    if walked:
        from core import file_cleanup_dates
        from registry.keep_walk import EntryFacts
        monkeypatch.setattr(file_cleanup_dates, 'entry_facts', lambda entry: EntryFacts(old, None))
        assert refresh_all_work_areas()
    node = _node(_open(integration_client, thread), row)
    assert node['kept'] is False
    if walked:
        assert datetime.fromisoformat(node['leave_date']) < datetime.now(timezone.utc)
    else:
        assert node['leave_date'] is None


def test_row_change_after_the_walk_moves_the_date_later(integration_client, monkeypatch):
    thread, _, _, _, _ = _setup(monkeypatch)
    _, nested = _folder_entry(thread, 0)
    _register(thread, nested)
    assert refresh_all_work_areas()
    before = _node(_open(integration_client, thread), nested)['leave_date']
    later = datetime.now(timezone.utc).timestamp() + 30 * 86400
    os.utime(nested, (later, later))
    after = _node(_open(integration_client, thread), nested)['leave_date']
    assert datetime.fromisoformat(after) > datetime.fromisoformat(before)


def test_unresolved_registration_is_healed_by_the_walk(integration_client, monkeypatch, tmp_path):
    from infra import config
    from registry import keep_pane
    from registry.keep_facts import cached_states

    thread, _, _, _, _ = _setup(monkeypatch)
    entry = config.WORKSPACE / '.threads' / thread / 'scratch' / 'folder'
    entry.mkdir(parents=True)
    child = entry / 'result.md'
    child.write_text('x')
    db = get_db()
    try:
        models.register_artifact(integration='local', type='document', external_id=str(child),
                                 path=str(child), parent_thread_id=thread, retention='ephemeral', db=db)
    finally:
        db.close()
    assert refresh_all_work_areas()
    alias = tmp_path / 'unresolved-workspace'
    alias.symlink_to(config.WORKSPACE, target_is_directory=True)
    unresolved = alias / child.relative_to(config.WORKSPACE)
    db = get_db()
    try:
        now = datetime.now(timezone.utc).isoformat()
        db.execute("INSERT INTO artifact_identities(id,integration,type,external_id,title,path,state,retention,created_at,updated_at) VALUES ('alias-identity','local','document',?,'alias',?,'active','durable',?,?)", (str(unresolved), str(unresolved), now, now))
        db.execute("INSERT INTO artifact_registrations(id,artifact_id,parent_thread_id,relationship_state,surfacing,created_at,updated_at) VALUES ('alias-registration','alias-identity',?,'owner-active','visible',?,?)", (thread, now, now))
        db.commit()
        assert not cached_states(db, [entry.resolve()])[entry.resolve()]['kept']
    finally:
        db.close()
    assert refresh_all_work_areas()
    db = get_db()
    try:
        # Kept by a registration the list reads itself, so nothing is stored.
        assert cached_states(db, [entry.resolve()]) == {}
        assert keep_pane.pane_keep_fields(db, {str(child): child.resolve()}, datetime.now(timezone.utc)) == {
            str(child): (True, None)}
    finally:
        db.close()


def test_pin_and_surfacing_do_not_invalidate_walked_facts(integration_client, monkeypatch):
    from registry.keep_facts import cached_states
    from registry.pinning import update_pinned

    thread, _, _, _, _ = _setup(monkeypatch)
    entry, _ = _folder_entry(thread, 0)
    artifact = _register(thread, entry)
    assert refresh_all_work_areas()
    db = get_db()
    try:
        update_pinned(artifact['id'], pinned=True, parent_thread_id=thread, db=db)
        db.execute("UPDATE artifact_registrations SET surfacing='quiet' WHERE artifact_id=?", (artifact['id'],))
        db.commit()
        assert entry.resolve() in cached_states(db, [entry.resolve()])
    finally:
        db.close()
