"""The signed-in person's choices for eligible saved credentials."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request

from api.saved_logins import require_person_write
from infra import credential_scope, key_store, saved_items, saved_logins
from infra.auth import require_human_user
from infra.database import get_db
from infra.db_async import run_in_db
from infra.key_store_values import KeyStoreError
from infra.thread_title_constants import DEFAULT_THREAD_TITLE

router = APIRouter(prefix='/api/credential-scope', tags=['credential-scope'])


def _eligible(db, kind: str, credential_id: str, user_id: str) -> None:
    try:
        if kind == 'login':
            login = saved_logins.get_login(credential_id, db=db)
            if login.saved_by != user_id:
                raise KeyStoreError('Unavailable')
        elif kind == 'item':
            if credential_id not in key_store.BUILTINS and not saved_items._added(credential_id):
                raise KeyStoreError('Unavailable')
            saved_items.item_metadata(credential_id, db=db)
        else:
            raise KeyStoreError('Unavailable')
    except KeyStoreError:
        raise HTTPException(404, 'Credential not found.') from None


def _validate_selection(db, selection: object, user_id: str, kind: str, credential_id: str) -> None:
    from infra.queries import thread_available_sql

    value = credential_scope._selection(selection)
    previous = credential_scope.get(db, kind, credential_id)
    old = previous['selection'] if previous else {'projects': [], 'agents': []}
    projects = db.execute(
        'SELECT id,status FROM projects WHERE id IN (SELECT value FROM json_each(?))',
        (json.dumps(value['projects']),),
    ).fetchall()
    agents = db.execute(
        'SELECT t.id,t.project_id,p.status AS project_status, '
        f'{thread_available_sql("t")} AS active FROM threads t '
        'LEFT JOIN projects p ON p.id=t.project_id '
        'WHERE t.user_id=? AND t.spawned_by IS NULL '
        f'AND {thread_available_sql("t", include_explicit_archives=True)} '
        'AND t.id IN (SELECT value FROM json_each(?))', (user_id, json.dumps(value['agents'])),
    ).fetchall()
    if (len(projects) != len(value['projects']) or len(agents) != len(value['agents']) or
            any(row['status'] != 'active' and row['id'] not in old['projects'] for row in projects) or
            any((not row['active'] or (row['project_id'] is not None and row['project_status'] != 'active'))
                and row['id'] not in old['agents'] for row in agents)):
        raise ValueError('Invalid credential scope')


def _choice(db, kind: str, credential_id: str) -> dict:
    from infra import credential_generations

    choice = credential_scope.get(db, kind, credential_id)
    if choice is not None:
        return choice
    # An absent choice still identifies the credential incarnation. A negative
    # generation cannot collide with a positive stored choice revision.
    generation = credential_generations.get(db, kind, credential_id) or 0
    return {'selection': None, 'revision': -generation}


def _read(kind: str, credential_id: str, user_id: str) -> dict:
    db = get_db()
    _eligible(db, kind, credential_id, user_id)
    return _choice(db, kind, credential_id)


def _choices(user_id: str) -> dict:
    from connections.app_reach import key_entry_names
    from infra.queries import thread_available_sql

    db = get_db()
    logins = {row['id'] for row in db.execute('SELECT id FROM saved_logins WHERE saved_by=?', (user_id,))}
    entries = db.execute('SELECT name,label FROM key_store_entries').fetchall()
    items = set(key_store.BUILTINS)
    items.update(row['name'] for row in entries if row['label'] is not None and saved_items._added(row['name']))
    scopes = {(row['kind'], row['credential_id']):
              {'selection': credential_scope._selection(json.loads(row['selection'])), 'revision': row['revision']}
              for row in db.execute('SELECT kind,credential_id,selection,revision FROM credential_scopes')}
    generations = {(row['kind'], row['credential_id']): row['generation']
                   for row in db.execute('SELECT kind,credential_id,generation FROM credential_generations')}
    def choice(kind, identifier):
        return scopes.get((kind, identifier), {'selection': None, 'revision': -generations.get((kind, identifier), 0)})
    login_choices = {identifier: choice('login', identifier) for identifier in logins}
    item_choices = {identifier: choice('item', identifier) for identifier in items}
    selections = [row['selection'] for row in (*login_choices.values(), *item_choices.values()) if row['selection']]
    project_ids = {identifier for selection in selections for identifier in selection['projects']}
    app_projects: dict[str, list[str]] = {}
    for row in db.execute('SELECT app_id,project_id FROM connected_app_reach'):
        app_projects.setdefault(row['app_id'], []).append(row['project_id'])
    app_keys = {}
    stored_entries = {row['name'] for row in entries}
    for row in db.execute('SELECT id,name,state,revision,config_json,reach_mode,outside_projects FROM connected_apps'):
        reach = {'mode': row['reach_mode'], 'project_ids': sorted(app_projects.get(row['id'], [])),
                 'outside_projects': bool(row['outside_projects'])}
        project_ids.update(reach['project_ids'])
        for entry in key_entry_names(row['id'], json.loads(row['config_json'])) & stored_entries:
            app_keys[entry] = {'id': row['id'], 'name': row['name'], 'state': row['state'],
                               'revision': row['revision'], 'reach': reach}
    agent_ids = {identifier for selection in selections for identifier in selection['agents']}
    projects = [dict(row) for row in db.execute('SELECT id,name,status FROM projects')]
    project_names = {row['id']: row['name'] for row in projects if row['id'] in project_ids}
    app_project_ids = {identifier for app in app_keys.values() for identifier in app['reach']['project_ids']}
    visible_app_projects = [row for row in projects if row['status'] == 'active' or row['id'] in app_project_ids]
    agent_names = {row['id']: (row['title'] or '').strip() or DEFAULT_THREAD_TITLE for row in db.execute(
        'SELECT t.id,t.title FROM threads t WHERE t.user_id=? AND t.spawned_by IS NULL '
        f'AND {thread_available_sql("t", include_explicit_archives=True)}', (user_id,))
        if row['id'] in agent_ids}
    return {'logins': login_choices, 'items': item_choices, 'app_keys': app_keys, 'app_projects': visible_app_projects,
            'project_names': project_names, 'agent_names': agent_names}


@router.get('/choices')
async def list_choices(user: dict = Depends(require_human_user)) -> dict:
    return await run_in_db(_choices, user['id'])


@router.get('/{kind}/{credential_id}')
async def get_scope(kind: str, credential_id: str, user: dict = Depends(require_human_user)) -> dict:
    return await run_in_db(_read, kind, credential_id, user['id'])


def _options(kind: str, credential_id: str, user_id: str) -> dict:
    from infra.queries import thread_available_sql

    db = get_db()
    _eligible(db, kind, credential_id, user_id)
    choice = credential_scope.get(db, kind, credential_id)
    selection = choice['selection'] if choice else {'projects': [], 'agents': []}
    rows = db.execute(
        'SELECT t.id,t.title,t.project_id,p.status AS project_status, '
        f'{thread_available_sql("t")} AS active FROM threads t '
        'LEFT JOIN projects p ON p.id=t.project_id '
        'WHERE t.user_id=? AND t.spawned_by IS NULL '
        f'AND {thread_available_sql("t", include_explicit_archives=True)}', (user_id,),
    ).fetchall()
    agents = [{**dict(row), 'title': (row['title'] or '').strip() or DEFAULT_THREAD_TITLE} for row in rows if
              (row['active'] and (row['project_id'] is None or row['project_status'] == 'active')) or
              row['id'] in selection['agents'] or row['project_id'] in selection['projects']]
    included_projects = set(selection['projects']) | {row['project_id'] for row in agents if row['project_id']}
    projects = [dict(row) for row in db.execute('SELECT id,name,status FROM projects').fetchall()
                if row['status'] == 'active' or row['id'] in included_projects]
    listed = {agent['id'] for agent in agents}
    hidden_matched_agents = []
    if kind == 'login' and choice:
        all_agents = db.execute('SELECT id,project_id FROM threads WHERE user_id=? AND spawned_by IS NULL',
                                (user_id,)).fetchall()
        hidden_matched_agents = [dict(row) for row in all_agents if row['id'] not in listed and
                                 credential_scope._matches(selection, row['id'], row['project_id'])]
    return {'projects': projects, 'agents': agents, 'hidden_matched_agents': hidden_matched_agents}


@router.get('/{kind}/{credential_id}/options')
async def scope_options(kind: str, credential_id: str, user: dict = Depends(require_human_user)) -> dict:
    return await run_in_db(_options, kind, credential_id, user['id'])


@router.put('/{kind}/{credential_id}')
async def put_scope(kind: str, credential_id: str, request: Request,
                    user: dict = Depends(require_person_write)) -> dict:
    try:
        body = await request.json()
        if not isinstance(body, dict) or set(body) != {'selection', 'revision', 'signs_out'}:
            raise ValueError('Invalid credential scope')
        selection, revision, signs_out = body['selection'], body['revision'], body['signs_out']
        if not isinstance(signs_out, bool) or isinstance(revision, bool) or not isinstance(revision, int):
            raise ValueError('Invalid credential scope')

        def change() -> dict:
            from infra import saved_login_scope

            def validate(db) -> None:
                _eligible(db, kind, credential_id, user['id'])
                _validate_selection(db, selection, user['id'], kind, credential_id)
                old = _choice(db, kind, credential_id)
                if old['revision'] != revision:
                    raise credential_scope.ScopeConflict('The credential choice changed. Review it and try again.')
                if credential_scope.signs_out(db, kind, credential_id, old['selection'],
                                              credential_scope._selection(selection)) != signs_out:
                    raise credential_scope.ScopeConflict('The credential choice changed. Review it and try again.')

            return saved_login_scope.change_scope(kind, credential_id, selection,
                                                  expected_revision=max(revision, 0), validate=validate)

        return await run_in_db(change)
    except credential_scope.ScopeConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except (ValueError, TypeError):
        raise HTTPException(400, 'Invalid credential scope.') from None
