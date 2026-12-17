"""Keep state, cleanup records and migration contracts."""

from datetime import datetime, timedelta, timezone
import os

import pytest

from core.thread_lifecycle_trims import _unit_is_stale
from infra.database import get_db
from registry import models, pane_layout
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


def test_durable_registration_in_nested_working_directory_keeps_entry(db, tmp_path):
    thread = make_session(db, prefix='nested-working')
    path = tmp_path / '.threads' / thread / 'scratch' / 'working' / 'x.md'
    path.parent.mkdir(parents=True)
    path.write_text('x')
    models.register_artifact(integration='local', type='document', external_id=str(path),
                             path=str(path), parent_thread_id=thread, retention='durable', db=db)
    state = keep_state(path, db, datetime.now(timezone.utc), areas=WorkAreas(db, workspace=tmp_path))
    assert state is not None and state['kept'] and state['source'] == 'registration'
    ordinary = tmp_path / '.threads' / thread / 'working' / 'x.md'
    ordinary.parent.mkdir(parents=True)
    ordinary.write_text('x')
    models.register_artifact(integration='local', type='document', external_id=str(ordinary),
                             path=str(ordinary), parent_thread_id=thread, retention='durable', db=db)
    state = keep_state(ordinary, db, datetime.now(timezone.utc), areas=WorkAreas(db, workspace=tmp_path))
    assert state is not None and not state['kept']


def test_unresolved_registration_keeps_entry_and_live_predicate(db, tmp_path):
    from registry.keep_areas import is_in_work_area

    workspace = tmp_path / 'workspace'
    alias = tmp_path / 'alias'
    workspace.mkdir()
    alias.symlink_to(workspace, target_is_directory=True)
    thread = make_session(db, prefix='alias-keep')
    entry = workspace / '.threads' / thread / 'scratch'
    child = entry / 'result.md'
    entry.mkdir(parents=True)
    child.write_text('x')
    unresolved = alias / child.relative_to(workspace)
    models.register_artifact(integration='local', type='document', external_id=str(unresolved),
                             path=str(unresolved), parent_thread_id=thread, retention='durable', db=db)
    areas = WorkAreas(db, workspace=workspace)
    state = keep_state(entry, db, datetime.now(timezone.utc), areas=areas)
    assert state is not None and state['kept'] and state['source'] == 'registration'
    assert is_in_work_area(entry, db, areas=areas)
    alias_areas = WorkAreas(db, workspace=alias)
    assert alias_areas.entry_for(unresolved) == areas.entry_for(child)
    live = keep_state(entry, db, datetime.now(timezone.utc), areas=WorkAreas(db, workspace=workspace))
    assert live is not None and live['kept']


def test_parent_cached_paths_preserve_symlinked_root_and_leaf(tmp_path):
    from pathlib import Path
    from infra.path_resolve import resolve_with_memo

    root = tmp_path / 'work-area'
    root.mkdir()
    alias = tmp_path / 'work-area-alias'
    alias.symlink_to(root, target_is_directory=True)
    entry = root / 'entry'
    entry.write_text('result')
    link = root / 'link'
    link.symlink_to(entry)
    memo = {}
    assert resolve_with_memo(alias / 'entry', memo) == entry.resolve()
    directories = len(memo)
    assert resolve_with_memo(alias / 'link', memo) == entry.resolve()
    # The shared directories were resolved once; the second path adds only its leaf.
    assert len(memo) == directories + 1
    if Path('/var').resolve() == Path('/private/var'):
        assert resolve_with_memo('/var/tmp/keep-alias-test', {}) == Path('/private/var/tmp/keep-alias-test')


def test_unresolved_person_registration_excludes_entry(db, tmp_path):
    workspace = tmp_path / 'workspace'
    alias = tmp_path / 'alias'
    workspace.mkdir()
    alias.symlink_to(workspace, target_is_directory=True)
    entry = workspace / '.threads' / 'agent' / 'scratch'
    entry.mkdir(parents=True)
    child = entry / 'mine.md'
    child.write_text('x')
    unresolved = alias / child.relative_to(workspace)
    models.register_artifact(integration='local', type='document', external_id=str(unresolved),
                             path=str(unresolved), parent_thread_id='ui', db=db)
    assert WorkAreas(db, workspace=workspace).entry_for(entry) is None


def test_shown_presence_mark_has_no_person_id(db, tmp_path):
    from ws.presence_control import _keep_visible_artifact

    thread = make_session(db, prefix='shown', user_id='steve')
    path = tmp_path / 'shown.md'
    path.write_text('x')
    artifact = models.register_artifact(integration='local', type='document', external_id=str(path),
                                        path=str(path), parent_thread_id=thread, retention='ephemeral', db=db)
    assert _keep_visible_artifact(thread, 'steve', artifact['id']) is not None
    row = db.execute('SELECT kept_by_kind,kept_by_id,source FROM file_keeps WHERE path=?',
                     (str(path.resolve()),)).fetchone()
    assert tuple(row) == ('shown', None, 'pane_open')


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


def test_person_keep_route_keeps_a_row_this_list_only_subscribes_to(integration_client):
    """Keep is offered on every row with a leave date, subscribed rows included."""
    from auth_fixtures import OWNER_TOKEN
    from infra import config
    from tests.test_registry_api import _mk_session

    owner, viewer, stranger = _mk_session(), _mk_session(), _mk_session()
    target = config.WORKSPACE / '.threads' / owner / 'working' / 'subscribed.md'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('output')
    now = datetime.now(timezone.utc).isoformat()
    connection = get_db()
    try:
        artifact = models.register_artifact(integration='local', type='document', external_id=str(target),
                                            path=str(target), parent_thread_id=owner, retention='ephemeral',
                                            db=connection)
        connection.execute("""INSERT INTO artifact_registrations(id,artifact_id,parent_thread_id,relationship_state,
                           surfacing,created_at,updated_at) VALUES (?,?,?,'subscriber-recent','visible',?,?)""",
                           ('sub-viewer', artifact['id'], viewer, now, now))
        connection.commit()
    finally:
        connection.close()

    def row():
        pane = integration_client.get(f'/api/threads/{viewer}/artifacts', params={'token': OWNER_TOKEN}).json()
        return next(item for item in pane['nodes'] if item.get('id') == artifact['id'])

    assert row()['leave_date'] is not None  # so the list offers Keep on it
    url = f"/api/artifacts/{artifact['id']}/keep"
    # A thread whose list doesn't show the row still can't keep it.
    assert integration_client.patch(url, params={'token': OWNER_TOKEN}, json={'thread_id': stranger}).status_code == 404
    response = integration_client.patch(url, params={'token': OWNER_TOKEN}, json={'thread_id': viewer})
    assert response.status_code == 200, response.text
    assert row()['kept'] is True and row()['leave_date'] is None

    # A shared (sentinel-owned) file this list shows can be kept too.
    shared_target = config.WORKSPACE / '.threads' / viewer / 'working' / 'shared.md'
    shared_target.parent.mkdir(parents=True, exist_ok=True)
    shared_target.write_text('shared')
    connection = get_db()
    try:
        shared = models.register_artifact(integration='local', type='document', external_id=str(shared_target),
                                          path=str(shared_target), parent_thread_id='ui', retention='ephemeral',
                                          db=connection)
        connection.execute("""INSERT INTO artifact_registrations(id,artifact_id,parent_thread_id,relationship_state,
                           surfacing,created_at,updated_at) VALUES (?,?,?,'subscriber-recent','visible',?,?)""",
                           ('sub-viewer-shared', shared['id'], viewer, now, now))
        connection.commit()
    finally:
        connection.close()
    shared_url = f"/api/artifacts/{shared['id']}/keep"
    assert integration_client.patch(shared_url, params={'token': OWNER_TOKEN},
                                    json={'thread_id': stranger}).status_code == 404
    assert integration_client.patch(shared_url, params={'token': OWNER_TOKEN},
                                    json={'thread_id': viewer}).status_code == 200


@pytest.mark.parametrize('source', ['doc_comments', 'plan_node_holds'])
def test_migration_backfills_when_only_one_source_table_exists(tmp_path, source):
    import sqlite3
    from infra.migration_219_to_220_file_keep import migrate_219_to_220

    connection = sqlite3.connect(':memory:')
    connection.execute('CREATE TABLE artifact_identities(id TEXT PRIMARY KEY,path TEXT,state TEXT,retention TEXT)')
    path = str(tmp_path / 'document.md')
    connection.execute("INSERT INTO artifact_identities VALUES ('a',?,'active','ephemeral')", (path,))
    if source == 'doc_comments':
        connection.execute('CREATE TABLE doc_comments(artifact_id TEXT,author_kind TEXT,created_at TEXT)')
        connection.execute("INSERT INTO doc_comments VALUES ('a','user','2026-01-01T00:00:00Z')")
    else:
        connection.execute('CREATE TABLE plan_node_holds(owner_id TEXT,owner_kind TEXT,kind TEXT,created_at TEXT)')
        connection.execute("INSERT INTO plan_node_holds VALUES ('a','user','blocked','2026-01-01T00:00:00Z')")
    migrate_219_to_220(connection)
    assert connection.execute('SELECT path,source FROM file_keeps').fetchall() == [
        (path, 'comment' if source == 'doc_comments' else 'review')]
    connection.close()


def test_migration_backfills_latest_person_comment_and_user_ask(tmp_path):
    import sqlite3
    from infra.migration_219_to_220_file_keep import migrate_219_to_220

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
    migrate_219_to_220(connection)
    after = datetime.now(timezone.utc)
    rows = connection.execute("SELECT path,kept_at,kept_by_kind,kept_by_id,source FROM file_keeps").fetchall()
    assert set(rows) == {(path, '2026-02-01T00:00:00Z', 'shown', None, 'review'),
                         (comment_path, '2026-01-02T00:00:00Z', 'shown', None, 'comment')}
    rollout = connection.execute("SELECT rolled_out_at FROM file_cleanup_rollout").fetchone()
    assert before - timedelta(seconds=1) <= datetime.fromisoformat(rollout[0].replace('Z', '+00:00')) <= after
    assert connection.execute('SELECT value FROM file_keep_generation').fetchone()[0] == 3
    for table in ('file_keep_entry_facts', 'file_keep_paths', 'file_removals', 'file_removal_panes'):
        assert connection.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] == 0
    migrate_219_to_220(connection)
    assert connection.execute("SELECT rolled_out_at FROM file_cleanup_rollout").fetchone() == rollout
    assert connection.execute("SELECT COUNT(*) FROM file_keeps").fetchone()[0] == 2
    connection.close()


def test_migration_installs_every_keep_trigger_on_an_existing_database():
    import re
    import sqlite3
    from infra.keep_schema import KEEP_INVALIDATION_TRIGGERS
    from infra.migration_219_to_220_file_keep import migrate_219_to_220

    connection = sqlite3.connect(':memory:')
    connection.executescript("""
        CREATE TABLE artifact_identities(id TEXT PRIMARY KEY,path TEXT,state TEXT,retention TEXT);
        CREATE TABLE artifact_registrations(id TEXT PRIMARY KEY,artifact_id TEXT);
        CREATE TABLE project_repo_policies(project_id TEXT,repo_name TEXT,repo_path TEXT);
    """)
    migrate_219_to_220(connection)
    installed = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    expected = {re.search(r'EXISTS\s+(\w+)', statement).group(1) for statement in KEEP_INVALIDATION_TRIGGERS}
    assert expected <= installed
    # Deleting an entry's facts clears its path mappings on an upgraded database too.
    columns = [row[1] for row in connection.execute('PRAGMA table_info(file_keep_entry_facts)')]
    connection.execute(f"INSERT INTO file_keep_entry_facts({','.join(columns)}) VALUES ({','.join('?' * len(columns))})",
                       ['/w/entry' if name == 'path' else 0 for name in columns])
    connection.execute("INSERT INTO file_keep_paths(path,entry_path) VALUES ('/w/entry/a.md','/w/entry')")
    connection.execute("DELETE FROM file_keep_entry_facts WHERE path='/w/entry'")
    assert connection.execute('SELECT COUNT(*) FROM file_keep_paths').fetchone()[0] == 0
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


def test_folder_removal_retires_prefix_children_and_spares_prefix_text_siblings(db, tmp_path):
    now = datetime.now(timezone.utc)
    owner = make_session(db, prefix="folder-owner")
    subscriber = make_session(db, prefix="folder-subscriber")
    stranger = make_session(db, prefix="folder-stranger")
    folder = tmp_path / "report"
    child = folder / "notes.md"
    nested = folder / "deep" / "inner.md"
    nested.parent.mkdir(parents=True)
    child.write_text("x")
    nested.write_text("x")
    # Siblings that merely share the folder's prefix text are not under it.
    sibling_dash = tmp_path / "report-backup.md"
    sibling_digit = tmp_path / "report2.md"
    sibling_dash.write_text("x")
    sibling_digit.write_text("x")
    child_artifact = models.register_artifact(integration="local", type="document", external_id=str(child),
                                              path=str(child), parent_thread_id=owner, retention="ephemeral", db=db)
    nested_artifact = models.register_artifact(integration="local", type="document", external_id=str(nested),
                                               path=str(nested), parent_thread_id=owner, retention="ephemeral", db=db)
    siblings = [
        models.register_artifact(integration="local", type="document", external_id=str(path),
                                 path=str(path), parent_thread_id=stranger, retention="ephemeral", db=db)
        for path in (sibling_dash, sibling_digit)
    ]
    db.execute("""INSERT INTO artifact_registrations(id,artifact_id,parent_thread_id,relationship_state,
                   surfacing,created_at,updated_at) VALUES (?,?,?,'subscriber-recent','visible',?,?)""",
               ("folder-subscriber-row", child_artifact["id"], subscriber, now.isoformat(), now.isoformat()))
    db.commit()

    record_removal(folder, owner_thread_id=owner, is_folder=True, db=db, now=now)

    # The child identities were not retired beforehand: removing the folder
    # retires them, including the one nested two levels down.
    for artifact in (child_artifact, nested_artifact):
        row = db.execute("SELECT state,metadata FROM artifact_identities WHERE id=?", (artifact["id"],)).fetchone()
        assert row["state"] == "tombstone" and '"cleanup"' in row["metadata"]
    for artifact in siblings:
        row = db.execute("SELECT state FROM artifact_identities WHERE id=?", (artifact["id"],)).fetchone()
        assert row["state"] == "active"
    # The thread that saw the child gets one Deleted entry naming the folder. No
    # identity sits at the folder's own path, so the row carries no artifact_id.
    removed = removed_for_thread(db, subscriber, now)
    assert len(removed) == 1
    assert removed[0]["path"] == str(folder)
    assert removed[0]["is_folder"] == 1
    assert removed[0]["artifact_id"] is None
    assert not removed_for_thread(db, stranger, now)


def test_folder_removal_row_names_only_the_folders_own_identity(db, tmp_path):
    now = datetime.now(timezone.utc)
    owner = make_session(db, prefix="folder-own")
    folder = tmp_path / "report"
    folder.mkdir()
    child = folder / "notes.md"
    child.write_text("x")
    own = models.register_artifact(integration="local", type="document", external_id=str(folder),
                                   path=str(folder), parent_thread_id=owner, retention="durable", db=db)
    child_artifact = models.register_artifact(integration="local", type="document", external_id=str(child),
                                              path=str(child), parent_thread_id=owner, retention="durable", db=db)
    db.commit()

    record_removal(folder, owner_thread_id=owner, is_folder=True, db=db, now=now)

    # The folder's row names the identity at the folder's own path, never a
    # child file's id; both identities are retired either way.
    assert db.execute("SELECT artifact_id FROM file_removals").fetchone()["artifact_id"] == own["id"]
    for artifact in (own, child_artifact):
        row = db.execute("SELECT state FROM artifact_identities WHERE id=?", (artifact["id"],)).fetchone()
        assert row["state"] == "tombstone"


def test_folder_removal_leaves_one_deleted_entry_and_drops_the_child_from_the_pane(db, tmp_path):
    from registry.view import pane_for_thread

    now = datetime.now(timezone.utc)
    owner = make_session(db, prefix="folder-pane")
    folder = tmp_path / "report"
    nested = folder / "deep" / "inner.md"
    nested.parent.mkdir(parents=True)
    nested.write_text("x")
    # The thread's Files list showed only the child file, two levels down.
    child_artifact = models.register_artifact(integration="local", type="document", external_id=str(nested),
                                              path=str(nested), parent_thread_id=owner, retention="ephemeral", db=db)
    db.commit()
    pane = pane_for_thread(owner)
    assert child_artifact["id"] in {node.get("id") for node in pane["nodes"] if node.get("kind") == "artifact"}

    record_removal(folder, owner_thread_id=owner, is_folder=True, db=db, now=now)

    # One Deleted row per removed folder: the folder itself, not the child.
    removed = removed_for_thread(db, owner, now)
    assert len(removed) == 1
    assert removed[0]["path"] == str(folder)
    assert removed[0]["is_folder"] == 1
    pane = pane_for_thread(owner)
    assert child_artifact["id"] not in {node.get("id") for node in pane["nodes"] if node.get("kind") == "artifact"}
    deleted = [node for node in pane["nodes"] if node.get("key") == pane_layout.DELETED_GROUP_KEY]
    assert len(deleted) == 1
    assert [row["path"] for row in deleted[0]["children"]] == [str(folder)]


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


def test_refresh_observes_marker_deletion_and_inventory_failure(db, monkeypatch, caplog):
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
    artifact = models.register_artifact(integration='local', type='document', external_id=str(child),
                                        path=str(child), parent_thread_id=owner, retention='ephemeral', db=db)
    db.commit()
    notifications = []
    monkeypatch.setattr('registry.notifications.notify_changed', notifications.append)
    refresh_for_thread(owner)
    assert cached_states(db, [child])[child]['kept']
    notifications.clear()
    marker.unlink()
    refresh_for_thread(owner)
    assert not cached_states(db, [child])[child]['kept']
    assert notifications == [{'id': artifact['id'], 'integration': 'local', 'type': 'document',
                              'external_id': str(child), 'parent_thread_id': owner}]

    def fail(**kwargs):
        raise RepoPolicyQueryError('unavailable')

    previous = cached_states(db, [child])[child]
    row = tuple(db.execute('SELECT * FROM file_keep_entry_facts WHERE path=?', (str(entry.resolve()),)).fetchone())
    monkeypatch.setattr(areas_module, 'list_registered_repo_policies', fail)
    assert refresh_for_thread(owner) is False
    assert cached_states(db, [child])[child] == previous
    assert tuple(db.execute('SELECT * FROM file_keep_entry_facts WHERE path=?', (str(entry.resolve()),)).fetchone()) == row
    assert "RepoPolicyQueryError('unavailable')" in caplog.text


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
        marks = collect_marks(db, list(locations.values()), areas=areas)
        cached_states(db, paths)
    finally:
        db.set_trace_callback(None)
    assert str(paths[-2]) not in locations
    assert marks[paths[-1]][0][1] == 'manual'
    assert len(statements) == 4
