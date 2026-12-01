"""Keep state, cleanup records and migration contracts."""

from datetime import datetime, timedelta, timezone
import os

import pytest

from core.thread_lifecycle_trims import _unit_is_stale
from infra.database import get_db
from registry import models
from registry.keep_areas import WorkAreas
from registry.keep_removals import record_removal, removed_for_thread
from registry.keep_state import keep_state, leave_date
from registry.keep_store import write_keep
from registry.keep_walk import entry_facts
from tests.registry_helpers import make_session


@pytest.fixture
def db(isolated_db):
    return get_db()


def test_walk_matches_existing_cleanup(tmp_path):
    root = tmp_path / "unit"
    (root / "deep").mkdir(parents=True)
    (root / "deep" / "file").write_text("a")
    (root / "link").symlink_to(tmp_path / "outside")
    cutoff = datetime.now(timezone.utc).timestamp() + 3600
    newest, marker = entry_facts(root)
    assert (newest < cutoff and marker is None) == _unit_is_stale(root, cutoff)
    (root / "deep" / ".corsia-keep").write_text("")
    newest, marker = entry_facts(root)
    assert marker is not None
    assert (newest < cutoff and marker is None) == _unit_is_stale(root, cutoff)
    (root / "deep" / ".corsia-keep").unlink()
    future = cutoff + 3600
    os.utime(root / "deep" / "file", (future, future))
    newest, marker = entry_facts(root)
    assert newest >= future
    assert (newest < cutoff and marker is None) == _unit_is_stale(root, cutoff)


def test_child_keep_applies_to_whole_entry_and_can_be_renewed(db, tmp_path):
    now = datetime.now(timezone.utc)
    root = tmp_path / ".threads" / "agent" / "scratch" / "folder"
    root.mkdir(parents=True)
    file = root / "result.txt"
    file.write_text("a")
    areas = WorkAreas(db, workspace=tmp_path)
    assert areas.entry_for(file)[1] == root.parent
    write_keep(file, kind="agent", by_id="agent", source="manual", db=db, at=(now - timedelta(days=80)).isoformat())
    state = keep_state(root, db, now, areas=areas)
    assert state["kept"] and state["source"] == "manual"
    date, shown = leave_date(state, db, now)
    assert date >= now + timedelta(days=89) and not shown
    later = now + timedelta(days=1)
    write_keep(file, kind="person", by_id="user", source="manual", db=db, at=later.isoformat())
    renewed = keep_state(file, db, later, areas=areas)
    assert renewed["kept_at"] == later
    assert leave_date(renewed, db, later)[0] >= later + timedelta(days=90)


def test_inventory_protects_nested_linked_worktree_and_person_file(db, tmp_path, monkeypatch):
    from types import SimpleNamespace
    import registry.keep_areas as areas_module

    repo = tmp_path / "repo"
    admin = repo / ".git" / "worktrees" / "linked"
    admin.mkdir(parents=True)
    entry = tmp_path / ".threads" / "agent" / "scratch"
    worktree = entry / "nested" / "copy"
    worktree.mkdir(parents=True)
    (admin / "gitdir").write_text(str(worktree / ".git"))
    monkeypatch.setattr(areas_module, "list_registered_repo_policies", lambda **kwargs: [SimpleNamespace(path=repo)])
    areas = WorkAreas(db, workspace=tmp_path)
    assert areas.entry_for(entry) is None
    plain = tmp_path / ".threads" / "agent" / "plain"
    (plain / ".git").mkdir(parents=True)
    assert areas.entry_for(plain) is not None
    owned = plain / "nested" / "mine.md"
    owned.parent.mkdir()
    owned.write_text("mine")
    models.register_artifact(integration="local", type="document", external_id=str(owned),
                             path=str(owned), parent_thread_id="ui", db=db)
    assert areas.entry_for(plain) is None


def test_two_hundred_row_probe_cost(db, tmp_path, monkeypatch):
    import time
    import registry.keep_walk as walk

    root = tmp_path / '.threads' / 'agent' / 'working'
    root.mkdir(parents=True)
    paths = [root / f'{i}.md' for i in range(200)]
    for path in paths:
        path.write_text('x')
    areas = WorkAreas(db, workspace=tmp_path)
    original = os.lstat
    count = 0

    def counted(*args, **kwargs):
        nonlocal count
        count += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(walk.os, 'lstat', counted)
    start = time.perf_counter()
    now = datetime.now(timezone.utc)
    for path in paths:
        assert keep_state(path, db, now, areas=areas) is not None
    print(f'200 rows: {count} lstat calls, {(time.perf_counter() - start) * 1000:.1f} ms')


def test_inventory_failure_fails_closed(db, tmp_path, monkeypatch):
    import registry.keep_areas as areas_module
    from infra.project_repo_policy import RepoPolicyQueryError

    def fail(**kwargs):
        raise RepoPolicyQueryError("unavailable")
    monkeypatch.setattr(areas_module, "list_registered_repo_policies", fail)
    areas = WorkAreas(db, workspace=tmp_path)
    assert not areas.valid
    assert areas.entry_for(tmp_path / ".threads" / "agent" / "scratch") is None


def test_person_keep_route_auth_and_pane(integration_client):
    from auth_fixtures import OWNER_TOKEN, OTHER_TOKEN
    from infra import config
    from tests.test_registry_api import _mk_session

    thread = _mk_session()
    target = config.WORKSPACE / '.threads' / thread / 'working' / 'output.md'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('output')
    connection = get_db()
    try:
        artifact = models.register_artifact(integration='local', type='document', external_id=str(target),
                                            path=str(target), parent_thread_id=thread, retention='ephemeral', db=connection)
    finally:
        connection.close()
    url = f"/api/artifacts/{artifact['id']}/keep"
    assert integration_client.patch(url, params={'token': OTHER_TOKEN}, json={'thread_id': thread}).status_code == 404
    response = integration_client.patch(url, params={'token': OWNER_TOKEN}, json={'thread_id': thread})
    assert response.status_code == 200, response.text
    pane = integration_client.get(f'/api/threads/{thread}/artifacts', params={'token': OWNER_TOKEN}).json()
    item = next(row for row in pane['nodes'] if row.get('id') == artifact['id'])
    assert item['kept'] is True and item['leave_date'] is None


def test_migration_backfills_latest_person_comment_and_user_ask(tmp_path):
    import sqlite3
    from infra.migration_215_to_216_file_keep import migrate_215_to_216

    connection = sqlite3.connect(":memory:")
    connection.executescript("""
        CREATE TABLE artifact_identities(id TEXT PRIMARY KEY,path TEXT,state TEXT,retention TEXT);
        CREATE TABLE artifact_registrations(id TEXT PRIMARY KEY,artifact_id TEXT);
        CREATE TABLE project_repo_policies(project_id TEXT,repo_name TEXT);
        CREATE TABLE doc_comments(artifact_id TEXT,author_kind TEXT,created_at TEXT);
        CREATE TABLE plan_node_holds(owner_id TEXT,owner_kind TEXT,kind TEXT,created_at TEXT);
    """)
    path = str(tmp_path / "file.md")
    connection.execute("INSERT INTO artifact_identities VALUES ('a',?,'active','ephemeral')", (path,))
    connection.execute("INSERT INTO doc_comments VALUES ('a','user','2026-01-01T00:00:00Z')")
    connection.execute("INSERT INTO doc_comments VALUES ('a','agent','2026-03-01T00:00:00Z')")
    connection.execute("INSERT INTO plan_node_holds VALUES ('a','user','blocked','2026-02-01T00:00:00Z')")
    comment_path = str(tmp_path / 'comment.md')
    connection.execute("INSERT INTO artifact_identities VALUES ('b',?,'active','ephemeral')", (comment_path,))
    connection.execute("INSERT INTO doc_comments VALUES ('b','user','2026-01-02T00:00:00Z')")
    before = datetime.now(timezone.utc)
    migrate_215_to_216(connection)
    after = datetime.now(timezone.utc)
    rows = connection.execute("SELECT path,kept_at,kept_by_kind,kept_by_id,source FROM file_keeps").fetchall()
    assert set(rows) == {(path, '2026-02-01T00:00:00Z', 'shown', None, 'review'),
                         (comment_path, '2026-01-02T00:00:00Z', 'shown', None, 'comment')}
    rollout = connection.execute("SELECT rolled_out_at FROM file_cleanup_rollout").fetchone()
    assert before - timedelta(seconds=1) <= datetime.fromisoformat(rollout[0].replace('Z', '+00:00')) <= after
    assert connection.execute('SELECT value FROM file_keep_generation').fetchone()[0] == 3
    for table in ('file_keep_entry_facts', 'file_keep_paths', 'file_removals', 'file_removal_panes'):
        assert connection.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] == 0
    migrate_215_to_216(connection)
    assert connection.execute("SELECT rolled_out_at FROM file_cleanup_rollout").fetchone() == rollout
    assert connection.execute("SELECT COUNT(*) FROM file_keeps").fetchone()[0] == 2
    connection.close()


def test_removal_snapshots_subscribers_and_prunes_memberships(db, tmp_path):
    now = datetime.now(timezone.utc)
    owner = make_session(db, prefix="keep-owner")
    subscriber = make_session(db, prefix="keep-subscriber")
    stranger = make_session(db, prefix="keep-stranger")
    path = str(tmp_path / "removed.md")
    artifact = models.register_artifact(integration="local", type="document", external_id=path,
                                        path=path, parent_thread_id=owner, retention="ephemeral", db=db)
    db.execute("""INSERT INTO artifact_registrations(id,artifact_id,parent_thread_id,relationship_state,
                   surfacing,created_at,updated_at) VALUES (?,?,?,'subscriber-recent','visible',?,?)""",
               ("subscriber", artifact["id"], subscriber, now.isoformat(), now.isoformat()))
    db.commit()
    record_removal(path, owner_thread_id=owner, is_folder=False, db=db, now=now)
    assert removed_for_thread(db, subscriber, now)[0]["path"] == path
    assert not removed_for_thread(db, stranger, now)
    row = db.execute("SELECT state,metadata FROM artifact_identities WHERE id=?", (artifact["id"],)).fetchone()
    assert row["state"] == "tombstone" and '"cleanup"' in row["metadata"]
    record_removal(tmp_path / "other", owner_thread_id=owner, is_folder=False, db=db, now=now + timedelta(days=31))
    assert db.execute("SELECT COUNT(*) FROM file_removal_panes").fetchone()[0] == 0


def test_cache_mutations_are_transactional(db, tmp_path):
    from registry.keep_facts import cached_states

    now = datetime.now(timezone.utc)
    root = tmp_path / '.threads' / 'agent' / 'working'
    entry = root / 'folder'
    entry.mkdir(parents=True)
    child = entry / 'file'
    child.write_text('x')
    owner = make_session(db, prefix='cache-owner')
    artifact = models.register_artifact(integration='local', type='document', external_id=str(child),
                                        path=str(child), parent_thread_id=owner, retention='durable', db=db)

    def seed(kept=False):
        db.execute('INSERT OR REPLACE INTO file_keep_entry_facts VALUES (?,?,?,?,?,?,?,?)',
                   (str(entry), str(root), 1, int(kept), now.isoformat() if kept else None,
                    'registration' if kept else None, now.timestamp(), now.isoformat()))
        db.execute('INSERT OR REPLACE INTO file_keep_paths VALUES (?,?)', (str(child), str(entry)))
        db.commit()

    seed()
    write_keep(child, kind='person', by_id='user', source='manual', db=db, at=now.isoformat())
    assert cached_states(db, [child])[child]['kept']
    seed(True)
    db.execute('BEGIN')
    db.execute('UPDATE artifact_registrations SET retired_at=? WHERE artifact_id=?', (now.isoformat(), artifact['id']))
    assert child not in cached_states(db, [child])
    db.rollback()
    assert cached_states(db, [child])[child]['kept']
    db.execute('UPDATE artifact_registrations SET retired_at=? WHERE artifact_id=?', (now.isoformat(), artifact['id']))
    assert child not in cached_states(db, [child])
    db.commit()
    db.execute('DELETE FROM file_keeps WHERE path=?', (str(child),))
    areas = WorkAreas(db, workspace=tmp_path)
    assert not keep_state(child, db, now, areas=areas)['kept']
    models.retire(artifact['id'], db=db)

    seed()
    record_removal(entry, owner_thread_id=owner, is_folder=True, db=db, now=now)
    assert child not in cached_states(db, [child])

    seed()
    db.execute("INSERT INTO projects(id,name,path,created_at,updated_at) VALUES ('p','p',?,?,?)",
               (str(tmp_path / 'project'), now.isoformat(), now.isoformat()))
    db.execute("INSERT INTO project_repo_policies(project_id,repo_name,repo_path) VALUES ('p','r',?)",
               (str(tmp_path / 'repo'),))
    assert child not in cached_states(db, [child])
    db.rollback()
    assert child in cached_states(db, [child])


def test_refresh_cannot_restore_a_result_older_than_keep(db, monkeypatch):
    from infra import config
    import registry.keep_state as state_module
    from registry.keep_facts import cached_states, refresh_for_thread

    owner = make_session(db, prefix='cache-race')
    entry = config.WORKSPACE / '.threads' / owner / 'working' / 'race'
    entry.mkdir(parents=True, exist_ok=True)
    child = entry / 'file'
    child.write_text('x')
    models.register_artifact(integration='local', type='document', external_id=str(child),
                             path=str(child), parent_thread_id=owner, retention='ephemeral', db=db)
    db.commit()
    original = state_module.keep_state

    def concurrent_keep(*args, **kwargs):
        stale = original(*args, **kwargs)
        write_keep(child, kind='person', by_id='user', source='manual', db=db)
        return stale

    monkeypatch.setattr(state_module, 'keep_state', concurrent_keep)
    assert not refresh_for_thread(owner)
    assert child not in cached_states(db, [child])
    assert state_module.keep_state is concurrent_keep
    assert original(child, db, datetime.now(timezone.utc))['kept']


def test_refresh_observes_marker_deletion_and_inventory_failure(db, monkeypatch):
    from infra import config
    from infra.project_repo_policy import RepoPolicyQueryError
    import registry.keep_areas as areas_module
    from registry.keep_facts import cached_states, refresh_for_thread

    owner = make_session(db, prefix='cache-refresh')
    entry = config.WORKSPACE / '.threads' / owner / 'working' / 'folder'
    entry.mkdir(parents=True, exist_ok=True)
    child = entry / 'file'
    child.write_text('x')
    marker = entry / '.corsia-keep'
    marker.write_text('')
    models.register_artifact(integration='local', type='document', external_id=str(child),
                             path=str(child), parent_thread_id=owner, retention='ephemeral', db=db)
    db.commit()
    monkeypatch.setattr('registry.notifications.notify_changed', lambda row: None)
    refresh_for_thread(owner)
    assert cached_states(db, [child])[child]['kept']
    marker.unlink()
    refresh_for_thread(owner)
    assert not cached_states(db, [child])[child]['kept']

    def fail(**kwargs):
        raise RepoPolicyQueryError('unavailable')

    monkeypatch.setattr(areas_module, 'list_registered_repo_policies', fail)
    refresh_for_thread(owner)
    assert cached_states(db, [child])[child] is None


def test_large_entry_batches_use_constant_queries_and_preserve_marks(db, tmp_path):
    from registry.keep_facts import cached_states
    from registry.keep_state import collect_marks

    root = tmp_path / '.threads' / 'agent' / 'working'
    paths = [root / f'entry-{i}' for i in range(401)]
    now = datetime.now(timezone.utc).isoformat()
    write_keep(paths[-1] / 'child', kind='person', by_id='user', source='manual', db=db, at=now)
    models.register_artifact(integration='local', type='document', external_id=str(paths[-2]),
                             path=str(paths[-2]), parent_thread_id='ui', db=db)
    areas = WorkAreas(db, workspace=tmp_path)
    statements = []
    db.set_trace_callback(statements.append)
    try:
        locations = areas.entries_for(paths)
        marks = collect_marks(db, list(locations.values()))
        cached_states(db, paths)
    finally:
        db.set_trace_callback(None)
    assert str(paths[-2]) not in locations
    assert marks[paths[-1]][0][1] == 'manual'
    assert len(statements) == 4
