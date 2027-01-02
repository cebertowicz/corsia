"""Priorities ownership at creation and in the one-time repair."""
from tests.test_shared_document_ownership import ownership_scope as ownership_scope


def test_priority_creation_and_other_context_owner(ownership_scope):
    from registry import service
    from registry.shared_principals import artifact_owner
    scope = ownership_scope
    context = scope['root'] / 'context'
    context.mkdir(exist_ok=True)
    for name, expected in [('PRIORITIES.md', 'ui'), ('OTHER.md', scope['conductor'])]:
        path = context / name
        path.write_text('content\n')
        artifact = service.register_write_strict(scope['conductor'], str(path), db=scope['db'])
        assert artifact_owner(artifact['id'], db=scope['db']) == expected


def _register_while_unresolved(scope, path):
    """Register ``path`` from a workspace thread while its project's folder doesn't resolve, then again once it does."""
    import pytest
    from registry import service
    from tests.registry_helpers import make_thread

    db = scope['db']
    thread_id = make_thread(db, project_id=None, title='Workspace', prefix='workspace')
    stored = db.execute("SELECT path FROM projects WHERE id='project-alpha'").fetchone()['path']
    db.execute("UPDATE projects SET path=? WHERE id='project-alpha'", (stored.replace('/projects/', '/elsewhere/'),))
    db.commit()
    before = db.execute('SELECT COUNT(*) FROM artifact_identities').fetchone()[0]
    with pytest.raises(ValueError, match="can't be registered yet.*must name a direct child of projects/"):
        service.register_write_strict(thread_id, str(path), db=db)
    assert db.execute('SELECT COUNT(*) FROM artifact_identities').fetchone()[0] == before
    # A file outside projects/ belongs to no project, so it registers all the same.
    outside = scope['workspace'] / 'shared' / 'team.md'
    outside.parent.mkdir(exist_ok=True)
    outside.write_text('content\n')
    assert service.register_write_strict(thread_id, str(outside), db=db)['path'] == str(outside.resolve())
    db.execute("UPDATE projects SET path=? WHERE id='project-alpha'", (stored,))
    db.commit()
    return service.register_write_strict(thread_id, str(path), db=db)['id']


def test_priorities_are_the_persons_after_their_projects_folder_did_not_resolve(ownership_scope):
    from registry.shared_principals import artifact_owner

    path = ownership_scope['root'] / 'context' / 'PRIORITIES.md'
    path.parent.mkdir(exist_ok=True)
    path.write_text('content\n')
    artifact_id = _register_while_unresolved(ownership_scope, path)
    assert artifact_owner(artifact_id, db=ownership_scope['db']) == 'ui'


def test_a_moved_document_keeps_its_record_after_its_projects_folder_did_not_resolve(ownership_scope):
    from registry.shared_principals import artifact_owner
    from tests.test_shared_document_ownership import _write

    scope = ownership_scope
    first = _write(scope, 'old.md', 'same bytes\n')['artifact']['id']
    moved = scope['category'] / 'new.md'
    (scope['category'] / 'old.md').rename(moved)
    assert _register_while_unresolved(scope, moved) == first
    assert artifact_owner(first, db=scope['db']) == scope['owner']


def test_a_document_keeps_its_record_while_its_projects_folder_is_a_link_into_the_workspace(ownership_scope):
    import pytest
    from registry import service
    from registry.shared_principals import artifact_owner
    from tests.test_shared_document_ownership import _write

    scope, db = ownership_scope, ownership_scope['db']
    first = _write(scope, 'plan.md', 'content\n')['artifact']['id']
    root, away = scope['root'], scope['workspace'] / 'archive' / 'alpha'
    document = scope['category'] / 'plan.md'
    away.parent.mkdir()
    root.rename(away)
    root.symlink_to(away, target_is_directory=True)
    before = db.execute('SELECT COUNT(*) FROM artifact_identities').fetchone()[0]
    for path in (document, document.resolve()):
        with pytest.raises(ValueError, match="can't be registered yet.*cannot be a symlink"):
            service.register_write_strict(scope['owner'], str(path), db=db)
    assert db.execute('SELECT COUNT(*) FROM artifact_identities').fetchone()[0] == before
    # Beside the linked folder is still outside every project.
    beside = scope['workspace'] / 'archive' / 'notes.md'
    beside.write_text('content\n')
    assert service.register_write_strict(scope['owner'], str(beside), db=db)['path'] == str(beside.resolve())
    root.unlink()
    away.rename(root)
    assert service.register_write_strict(scope['owner'], str(document), db=db)['id'] == first
    assert artifact_owner(first, db=db) == scope['owner']


def test_observed_project_write_and_agent_edits(ownership_scope):
    import pytest
    from registry.observed_write import register_observed_write
    from registry.shared_principals import artifact_owner
    from registry.shared_write_errors import DurableWritePolicyError
    from tests.test_owner_only_edit import _managed

    scope = ownership_scope
    path = scope['root'] / 'context' / 'PRIORITIES.md'
    path.parent.mkdir(exist_ok=True)
    _managed(scope, path, 'conductor', 'content\n')
    artifact = register_observed_write(scope['conductor'], {'path': str(path)}, ('path', None), 'ok',
                                       name='write_file', is_cc_builtin=False, origin=None, db=scope['db'])
    assert artifact_owner(artifact['id'], db=scope['db']) == 'ui'
    with pytest.raises(DurableWritePolicyError, match='doc_comment_create'):
        _managed(scope, path, 'conductor', 'changed\n')
    with pytest.raises(DurableWritePolicyError, match='doc_comment_create'):
        _managed(scope, path, 'owner', 'changed\n')
    assert path.read_text() == 'content\n'


def test_ordinary_agent_is_sent_to_the_person_only_for_priorities(ownership_scope):
    import pytest
    from registry.shared_write_errors import DurableWritePolicyError
    from tests.test_owner_only_edit import _managed

    scope = ownership_scope
    context = scope['root'] / 'context'
    context.mkdir(exist_ok=True)
    agent_file = scope['root'] / '.threads' / scope['owner'] / 'context' / 'PRIORITIES.md'
    agent_file.parent.mkdir(parents=True, exist_ok=True)
    agent_file.write_text('content\n')
    with pytest.raises(DurableWritePolicyError, match='created only by the conductor'):
        _managed(scope, context / 'PRIORITIES.md', 'other', 'changed\n')
    with pytest.raises(DurableWritePolicyError) as refused:
        _managed(scope, agent_file, 'other', 'changed\n')
    assert 'doc_comment_create' in str(refused.value)
    assert 'Only the person edits it directly.' in str(refused.value)
    assert 'conductor thread' not in str(refused.value)
    with pytest.raises(DurableWritePolicyError, match='conductor thread') as refused:
        _managed(scope, context / 'OTHER.md', 'other', 'changed\n')
    assert 'doc_comment_create' not in str(refused.value)
    with pytest.raises(DurableWritePolicyError, match="not inside another thread's directory"):
        _managed(scope, agent_file.parent / 'NOTES.md', 'other', 'changed\n')
    assert agent_file.read_text() == 'content\n'
    assert not (context / 'PRIORITIES.md').exists()


def test_startup_completes_when_the_priorities_repair_fails(ownership_scope, monkeypatch):
    from app_startup_init import _hand_priorities_to_person
    from infra.settings import get_setting
    from registry import priorities_ownership

    def broken(workspace, *, db):
        from infra.settings import set_setting
        set_setting('priorities_person_ownership_v1', {'done': True}, db=db)
        raise RuntimeError('boom')

    logged = []

    class Logger:
        def exception(self, message, *args):
            logged.append(message)

    monkeypatch.setattr(priorities_ownership, 'migrate_priorities_ownership', broken)
    _hand_priorities_to_person(ownership_scope['workspace'], Logger())
    assert logged == ['priorities ownership repair failed; it runs again at the next start']
    assert not get_setting('priorities_person_ownership_v1', db=ownership_scope['db'])


def test_agent_cannot_create_its_own_priorities(ownership_scope):
    import pytest
    from registry.shared_write_errors import DurableWritePolicyError
    from tests.test_owner_only_edit import _managed

    scope = ownership_scope
    path = scope['root'] / '.threads' / scope['owner'] / 'context' / 'PRIORITIES.md'
    path.parent.mkdir(parents=True, exist_ok=True)
    with pytest.raises(DurableWritePolicyError, match='created only by the conductor'):
        _managed(scope, path, 'owner', 'made up\n')
    assert not path.exists()
    _managed(scope, path.parent / 'NOTES.md', 'owner', 'fine\n')


def test_thread_priority_refuses_agent_and_conductor(ownership_scope):
    import pytest
    from registry import service
    from registry.shared_write_errors import DurableWritePolicyError
    from tests.test_owner_only_edit import _managed

    scope = ownership_scope
    path = scope['root'] / '.threads' / scope['owner'] / 'context' / 'PRIORITIES.md'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('content\n')
    service.register_write_strict(scope['owner'], str(path), db=scope['db'])
    for actor in ('owner', 'conductor'):
        with pytest.raises(DurableWritePolicyError, match='doc_comment_create'):
            _managed(scope, path, actor, 'changed\n')
    assert path.read_text() == 'content\n'


def test_startup_repair_registers_and_rehomes_once(ownership_scope):
    from registry import service
    from registry.ownership import rehome_artifact
    from registry.priorities_ownership import migrate_priorities_ownership
    from registry.shared_principals import artifact_owner
    scope = ownership_scope
    db = scope['db']
    project = scope['root'] / 'context' / 'PRIORITIES.md'
    agent = scope['root'] / '.threads' / scope['owner'] / 'context' / 'PRIORITIES.md'
    for path in (project, agent):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('content\n')
    artifact = service.register_write_strict(scope['owner'], str(agent), db=db)
    rehome_artifact(integration=artifact['integration'], type=artifact['type'], external_id=artifact['external_id'],
                    new_owner_thread_id=scope['owner'], actor_thread_id=None, authority='test', reason='test',
                    source_path='test', db=db)
    assert artifact_owner(artifact['id'], db=db) == scope['owner']
    assert migrate_priorities_ownership(scope['workspace'], db=db) == 2
    for path in (project, agent):
        artifact = service.find_file_identity(str(path), db=db)
        assert artifact_owner(artifact['id'], db=db) == 'ui'
    events = db.execute('SELECT count(*) FROM artifact_registration_events').fetchone()[0]
    assert migrate_priorities_ownership(scope['workspace'], db=db) == 0
    assert db.execute('SELECT count(*) FROM artifact_registration_events').fetchone()[0] == events


def test_later_starts_register_missed_files_but_keep_the_persons_reassignment(ownership_scope):
    from registry import service
    from registry.ownership import rehome_artifact
    from registry.priorities_ownership import migrate_priorities_ownership
    from registry.shared_principals import artifact_owner
    scope = ownership_scope
    db = scope['db']
    project = scope['root'] / 'context' / 'PRIORITIES.md'
    project.parent.mkdir(parents=True, exist_ok=True)
    project.write_text('content\n')
    assert migrate_priorities_ownership(scope['workspace'], db=db) == 1
    artifact = service.find_file_identity(str(project), db=db)
    rehome_artifact(integration=artifact['integration'], type=artifact['type'], external_id=artifact['external_id'],
                    new_owner_thread_id=scope['conductor'], actor_thread_id=None, authority='test', reason='test',
                    source_path='test', db=db)
    missed = scope['root'] / '.threads' / scope['other'] / 'context' / 'PRIORITIES.md'
    missed.parent.mkdir(parents=True, exist_ok=True)
    missed.write_text('content\n')
    assert service.find_file_identity(str(missed), db=db) is None
    assert migrate_priorities_ownership(scope['workspace'], db=db) == 1
    assert artifact_owner(service.find_file_identity(str(missed), db=db)['id'], db=db) == 'ui'
    assert artifact_owner(artifact['id'], db=db) == scope['conductor']


def test_startup_repair_skips_symlinked_folders_leading_elsewhere(ownership_scope, tmp_path):
    from registry import service
    from registry.priorities_ownership import migrate_priorities_ownership
    scope = ownership_scope
    db = scope['db']
    outside = tmp_path / 'outside-thread'
    (outside / 'context').mkdir(parents=True)
    (outside / 'context' / 'PRIORITIES.md').write_text('content\n')
    (scope['root'] / '.threads').mkdir(parents=True, exist_ok=True)
    (scope['root'] / '.threads' / 'linked-out').symlink_to(outside, target_is_directory=True)
    inside = scope['root'] / 'shared' / 'notes'
    inside.mkdir(parents=True)
    (inside / 'PRIORITIES.md').write_text('content\n')
    linked_context = scope['root'] / '.threads' / 'linked-in'
    linked_context.mkdir(parents=True)
    (linked_context / 'context').symlink_to(inside, target_is_directory=True)
    assert migrate_priorities_ownership(scope['workspace'], db=db) == 0
    assert service.find_file_identity(str(inside / 'PRIORITIES.md'), db=db) is None
