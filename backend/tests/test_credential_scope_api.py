"""Only the person can choose valid visible agents for a credential."""
import httpx
import pytest
from fastapi import FastAPI
from auth_fixtures import OWNER_SESSION_TOKEN, OWNER_TOKEN, OWNER_USER

from infra.database import get_db


@pytest.fixture
def client(isolated_db, tmp_path, monkeypatch):
    from api import credential_scope

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    db = get_db()
    db.execute("INSERT INTO projects (id,name,status,created_at,updated_at) VALUES ('p','Project','active','t','t')")
    for thread, user, parent in [('visible', OWNER_USER, None), ('child', OWNER_USER, 'visible'),
                                 ('foreign', 'another-user', None)]:
        db.execute('INSERT INTO threads (id,user_id,title,project_id,spawned_by,created_at,updated_at) '
                   'VALUES (?,?,?,?,?,?,?)', (thread, user, thread, 'p', parent, 't', 't'))
    db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at,lifecycle_state) "
               "VALUES (?,?,?,?,?,?)", ('purged', OWNER_USER, 'Purged', 't', 't', 'purged'))
    db.execute("INSERT INTO projects (id,name,status,created_at,updated_at) VALUES ('old','Old','archived','t','t')")
    db.execute("INSERT INTO threads (id,user_id,title,project_id,created_at,updated_at) "
               "VALUES (?,?,?,?,?,?)", ('old-agent', OWNER_USER, 'Old agent', 'old', 't', 't'))
    db.commit()
    db.close()
    app = FastAPI()
    app.include_router(credential_scope.router)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')


@pytest.mark.asyncio
async def test_person_save_checks_identity_eligibility_and_revision(client):
    from infra import saved_logins
    from infra.db_async import run_in_db

    login = await run_in_db(lambda: saved_logins.save_login(site='https://example.com', username='name',
                               password='test-password-only', saved_by=OWNER_USER))
    path = f'/api/credential-scope/login/{login}'
    person = {'Authorization': f'Bearer {OWNER_SESSION_TOKEN}'}
    agent = {'Authorization': f'Bearer {OWNER_TOKEN}'}
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['visible']}
    assert (await client.get(path, headers=agent)).status_code in (401, 403)
    assert (await client.get('/api/credential-scope/choices', headers=agent)).status_code in (401, 403)
    choices = await client.get('/api/credential-scope/choices', headers=person)
    assert choices.status_code == 200
    assert login in choices.json()['logins']
    assert 'provider-openai' not in choices.json()['items']
    initial = await client.get(path, headers=person)
    assert choices.json()['logins'][login] == initial.json()
    assert initial.status_code == 200
    options = await client.get(path + '/options', headers=person)
    assert options.status_code == 200
    assert {row['id'] for row in options.json()['agents']} == {'visible'}
    assert {row['id'] for row in options.json()['projects']} == {'p'}
    body = {'selection': selection, 'revision': initial.json()['revision'], 'signs_out': False}
    hidden_project = {**selection, 'projects': ['old']}
    assert (await client.put(path, headers=person, json={**body, 'selection': hidden_project})).status_code == 400
    assert (await client.put(path, headers=agent, json=body)).status_code in (401, 403)
    for invalid in ('child', 'foreign', 'missing', 'purged', 'old-agent'):
        denied = await client.put(path, headers=person, json={**body, 'selection': {**selection, 'agents': [invalid]}})
        assert denied.status_code == 400
    assert (await client.put('/api/credential-scope/item/provider-openai', headers=person, json=body)).status_code == 404
    assert (await client.put('/api/credential-scope/login/missing', headers=person, json=body)).status_code == 404
    saved = await client.put(path, headers=person, json=body)
    assert saved.status_code == 200
    assert saved.json()['selection'] == selection
    assert (await client.put(path, headers=person, json=body)).status_code == 409
    loaded = await client.get(path, headers=person)
    assert loaded.status_code == 200
    assert loaded.json() == saved.json()


@pytest.mark.asyncio
async def test_existing_inactive_selections_can_be_retained(client):
    from infra import credential_scope, saved_logins
    from infra.database import write_transaction
    from infra.db_async import run_in_db

    login = await run_in_db(lambda: saved_logins.save_login(site='https://example.com', username='name',
                               password='[REDACTED]', saved_by=OWNER_USER))
    selection = {'everyone': False, 'projects': ['old'], 'outside': False, 'agents': ['old-agent']}

    def seed():
        with write_transaction(None, scope='test_inactive_selection') as db:
            db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)",
                       ('untitled', OWNER_USER, '', 't', 't'))
            selection['agents'].append('untitled')
            credential_scope.set_selection(db, 'login', login, selection, expected_revision=0)

    await run_in_db(seed)
    person = {'Authorization': f'Bearer {OWNER_SESSION_TOKEN}'}
    path = f'/api/credential-scope/login/{login}'
    choice = (await client.get(path, headers=person)).json()
    options = (await client.get(path + '/options', headers=person)).json()
    assert 'old-agent' in {row['id'] for row in options['agents']}
    assert 'old' in {row['id'] for row in options['projects']}
    choices = (await client.get('/api/credential-scope/choices', headers=person)).json()
    assert choices['project_names']['old'] == 'Old'
    assert choices['agent_names']['old-agent'] == 'Old agent'
    assert choices['agent_names']['untitled'] == 'New Chat'
    assert next(row['title'] for row in options['agents'] if row['id'] == 'untitled') == 'New Chat'
    assert 'foreign' not in choices['agent_names']
    result = await client.put(path, headers=person, json={**choice, 'signs_out': False})
    assert result.status_code == 200
    assert result.json()['selection'] == selection


@pytest.mark.asyncio
async def test_options_include_hidden_matched_archived_outside_agent(client):
    from infra import credential_scope, saved_logins
    from infra.database import write_transaction
    from infra.db_async import run_in_db

    login = await run_in_db(lambda: saved_logins.save_login(site='https://example.com', username='name',
                               password='example', saved_by=OWNER_USER))
    selection = {'everyone': False, 'projects': [], 'outside': True, 'agents': []}

    def seed():
        with write_transaction(None, scope='test_hidden_scope_agent') as db:
            db.execute('INSERT INTO threads (id,user_id,title,created_at,updated_at,lifecycle_state,archived_reason) '
                       'VALUES (?,?,?,?,?,?,?)', ('archived-outside', OWNER_USER, 'Hidden', 't', 't', 'archived', 'user'))
            db.execute('INSERT INTO threads (id,user_id,title,created_at,updated_at,lifecycle_state,archived_reason) '
                       'VALUES (?,?,?,?,?,?,?)', ('foreign-archived', 'another-user', 'Foreign', 't', 't', 'archived', 'user'))
            credential_scope.set_selection(db, 'login', login, selection, expected_revision=0)

    await run_in_db(seed)
    response = await client.get(f'/api/credential-scope/login/{login}/options',
                                headers={'Authorization': f'Bearer {OWNER_SESSION_TOKEN}'})
    assert response.status_code == 200
    options = response.json()
    assert 'archived-outside' not in {row['id'] for row in options['agents']}
    assert sorted(options['hidden_matched_agents'], key=lambda row: row['id']) == [
        {'id': 'archived-outside', 'project_id': None}, {'id': 'purged', 'project_id': None},
    ]


@pytest.mark.asyncio
async def test_app_key_choices_show_the_app_reach_without_a_credential_scope(client):
    from connections.app_lifecycle import create_app
    from connections.app_reach import key_entry_names
    from infra.db_async import run_in_db

    config = {'command': 'app', 'key_refs': [{'kind': 'env', 'name': 'APP_KEY'}]}
    reach = {'mode': 'selected', 'project_ids': ['p'], 'outside_projects': False}
    await run_in_db(lambda: create_app('Example app', config, reach, app_id='app'))
    entry = next(iter(key_entry_names('app', config)))
    choices = (await client.get('/api/credential-scope/choices', headers={'Authorization': f'Bearer {OWNER_SESSION_TOKEN}'})).json()
    assert choices['app_keys'][entry] == {'id': 'app', 'name': 'Example app', 'state': 'disconnected',
                                         'revision': 1, 'reach': reach}
    assert entry not in choices['items']
    assert choices['project_names']['p'] == 'Project'
    assert {'id': 'p', 'name': 'Project', 'status': 'active'} in choices['app_projects']
    assert all(project['id'] != 'old' for project in choices['app_projects'])


@pytest.mark.asyncio
async def test_app_keys_use_approved_config_for_pending_and_legacy_apps(client):
    from connections.app_lifecycle import create_app, create_pending_app, propose_config
    from connections.app_reach import key_entry_names
    from infra.db_async import run_in_db

    reach = {'mode': 'all', 'project_ids': [], 'outside_projects': False}
    old = {'command': 'app', 'secret_env': ['OLD_KEY']}
    proposed = {'command': 'app', 'key_refs': [{'kind': 'env', 'name': 'NEW_KEY'}]}

    def seed():
        db = get_db()
        try:
            create_app('Legacy', old, reach, app_id='legacy', db=db)
            propose_config('legacy', proposed, actor_thread_id='visible', expected_revision=1, db=db)
            create_pending_app('Pending', proposed, reach, actor_thread_id='visible', app_id='pending', db=db)
        finally:
            db.close()

    await run_in_db(seed)
    choices = (await client.get('/api/credential-scope/choices', headers={'Authorization': f'Bearer {OWNER_SESSION_TOKEN}'})).json()
    legacy_entry = next(iter(key_entry_names('legacy', old)))
    assert choices['app_keys'][legacy_entry]['reach'] == reach
    assert not (key_entry_names('legacy', proposed) | key_entry_names('pending', proposed)) & choices['app_keys'].keys()


@pytest.mark.asyncio
async def test_choices_do_not_name_an_unavailable_selected_agent(client):
    from infra import credential_scope, saved_logins
    from infra.database import write_transaction
    from infra.db_async import run_in_db

    def seed():
        login = saved_logins.save_login(site='https://example.com', username='name',
                                        password='test-value-only', saved_by=OWNER_USER)
        with write_transaction(None, scope='test_unavailable_name') as db:
            credential_scope.set_selection(db, 'login', login,
                {'everyone': False, 'projects': [], 'outside': False, 'agents': ['purged']}, expected_revision=0)
        return login

    login = await run_in_db(seed)
    choices = (await client.get('/api/credential-scope/choices', headers={'Authorization': f'Bearer {OWNER_SESSION_TOKEN}'})).json()
    assert choices['logins'][login]['selection']['agents'] == ['purged']
    assert 'purged' not in choices['agent_names']


@pytest.mark.asyncio
async def test_scope_changes_do_not_expose_saved_secret(client, tmp_path, caplog, monkeypatch):
    import logging
    from infra import saved_logins
    from infra.db_async import run_in_db
    from test_saved_logins_leaks import _files_except_values, _forms, _sentinel

    password, marker = _sentinel()
    events = []
    from infra import product_events, outcome_events
    monkeypatch.setattr(product_events, 'emit_product_event', lambda *args, **kwargs: events.append(repr((args, kwargs))))
    monkeypatch.setattr(outcome_events, 'record_outcome_event', lambda *args, **kwargs: events.append(repr((args, kwargs))))
    with caplog.at_level(logging.DEBUG):
        login = await run_in_db(lambda: saved_logins.save_login(site='https://example.com', username='name',
                                                                 password=password, saved_by=OWNER_USER))
        headers = {'Authorization': f'Bearer {OWNER_SESSION_TOKEN}'}
        path = f'/api/credential-scope/login/{login}'
        initial = await client.get(path, headers=headers)
        selected = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['visible']}
        saved = await client.put(path, headers=headers, json={'selection': selected, 'revision': initial.json()['revision'], 'signs_out': False})
        assert saved.status_code == 200
        narrowed = await client.put(path, headers=headers, json={'selection': {**selected, 'agents': []},
                                                                   'revision': saved.json()['revision'], 'signs_out': True})
        assert narrowed.status_code == 200
        stale = await client.put(path, headers=headers, json={'selection': selected, 'revision': saved.json()['revision'], 'signs_out': False})
        assert stale.status_code == 409
        choices = await client.get('/api/credential-scope/choices', headers=headers)
        options = await client.get(path + '/options', headers=headers)
        texts = [response.text for response in (initial, saved, narrowed, stale, choices, options)]
        snapshot = _files_except_values(tmp_path)
    for path, data in snapshot.items():
        assert not any(form in data for form in _forms(password, marker)), path
    logged = caplog.text + ''.join(repr(record.args) + repr(record.msg) for record in caplog.records)
    assert all(password not in text and marker not in text for text in [logged, *events, *texts])


@pytest.mark.asyncio
async def test_stale_choice_cannot_change_recreated_item(client):
    from infra import key_store
    from infra.db_async import run_in_db

    def add():
        key_store.add_entry('example-key', 'Example', '', added_by_thread_id=None, added_by_name=None)

    await run_in_db(add)
    person = {'Authorization': f'Bearer {OWNER_SESSION_TOKEN}'}
    path = '/api/credential-scope/item/example-key'
    before = await client.get(path, headers=person)
    assert before.status_code == 200
    await run_in_db(lambda: key_store.remove_entry('example-key'))
    await run_in_db(add)
    selection = {'everyone': True, 'projects': [], 'outside': False, 'agents': []}
    result = await client.put(path, headers=person, json={'selection': selection, 'revision': before.json()['revision'], 'signs_out': False})
    assert result.status_code == 409


@pytest.mark.asyncio
async def test_item_eligibility_matches_prior_lookup_and_put_never_resolves_in_write(client, monkeypatch):
    from api import credential_scope as api
    from infra import key_store, key_store_values, saved_items
    from infra.db_async import run_in_db

    await run_in_db(lambda: key_store.add_entry('example-key', 'Example', '',
                                               added_by_thread_id=None, added_by_name=None))
    names = [next(iter(key_store.BUILTINS)), 'example-key']

    def previous_lookup(name):
        db = get_db()
        return saved_items.get_item(name, db=db)

    for name in names:
        assert (await run_in_db(previous_lookup, name)).name == name
        await run_in_db(lambda: api._eligible(get_db(), 'item', name, OWNER_USER))

    original = key_store_values.resolve
    calls_in_write = []

    def checked(db, *args, **kwargs):
        calls_in_write.append(db.in_transaction)
        return original(db, *args, **kwargs)

    monkeypatch.setattr(key_store_values, 'resolve', checked)
    headers = {'Authorization': f'Bearer {OWNER_SESSION_TOKEN}'}
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': []}
    for name in names:
        path = f'/api/credential-scope/item/{name}'
        choice = await client.get(path, headers=headers)
        assert choice.status_code == 200
        result = await client.put(path, headers=headers,
                                  json={'selection': selection, 'revision': choice.json()['revision'], 'signs_out': False})
        assert result.status_code == 200
    assert not any(calls_in_write)


@pytest.mark.asyncio
async def test_signout_confirmation_tracks_agents_at_save(client, monkeypatch):
    from infra import credential_scope, saved_logins
    from infra.database import write_transaction
    from infra.db_async import run_in_db

    login = await run_in_db(lambda: saved_logins.save_login(site='https://example.com', username='name',
                                                            password='example', saved_by=OWNER_USER))
    selected = {'everyone': False, 'projects': ['p'], 'outside': False, 'agents': []}
    empty = {**selected, 'projects': []}
    def seed():
        with write_transaction(None, scope='test_signout_confirmation') as db:
            credential_scope.set_selection(db, 'login', login, selected, expected_revision=0)
    await run_in_db(seed)
    headers = {'Authorization': f'Bearer {OWNER_SESSION_TOKEN}'}
    path = f'/api/credential-scope/login/{login}'
    choice = (await client.get(path, headers=headers)).json()
    calls = []
    monkeypatch.setattr('host_access.browser_grant_effects.stage_site_end', lambda *args, **kwargs: calls.append(args))
    body = {'selection': empty, 'revision': choice['revision'], 'signs_out': False}
    # An agent appears in the selected project after the picker was opened.
    def move(project):
        with write_transaction(None, scope='test_move_agent') as db:
            db.execute('UPDATE threads SET project_id=? WHERE id=?', (project, 'visible'))
    await run_in_db(move, None)
    assert not await run_in_db(lambda: credential_scope.signs_out(get_db(), 'login', login, selected, empty))
    await run_in_db(move, 'p')
    assert (await client.put(path, headers=headers, json=body)).status_code == 409
    assert (await client.get(path, headers=headers)).json() == choice
    assert calls == []
    # The reverse race is also rejected.
    await run_in_db(move, None)
    assert (await client.put(path, headers=headers, json={**body, 'signs_out': True})).status_code == 409
    assert (await client.get(path, headers=headers)).json() == choice
    assert calls == []
    for invalid in (0, 1, 'false', None):
        assert (await client.put(path, headers=headers, json={**body, 'signs_out': invalid})).status_code == 400
    saved = await client.put(path, headers=headers, json=body)
    assert saved.status_code == 200
    assert calls == []
    # A matching warning permits the removal and stages the sign-out.
    await run_in_db(move, 'p')
    restored = await client.put(path, headers=headers, json={
        'selection': selected, 'revision': saved.json()['revision'], 'signs_out': False})
    assert restored.status_code == 200
    removed = await client.put(path, headers=headers, json={
        'selection': empty, 'revision': restored.json()['revision'], 'signs_out': True})
    assert removed.status_code == 200
    assert len(calls) == 1
