"""Startup reconciles stored script rules before delivering disconnected-rule advice."""
from __future__ import annotations

import asyncio
import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from loguru import logger

import app_startup_init
from automation import disconnected_rule_notice as notice
from events import rule_runs, rules
from infra.config import WORKSPACE
from infra.database import get_db, write_transaction
from infra.thread_recovery import recover_threads
from infra.time import utc_now_iso
from tests.test_disconnected_rule_notice import _left_behind, _told
from tests.test_event_rules_run_script import (  # noqa: F401 - shared fixtures
    OTHER, OWNER, _emit, _explained, _outcomes, _rule, _script, _sweep, _tool, _write, runs, world,
)
from tests.test_rule_script_scope import _move, projects  # noqa: F401
from tools.automations import AutomationListTool, AutomationScheduleTool

_RECOVERY = (
    "Only act in the rule's original scope. Elsewhere, leave it off and do not recreate it here. "
    "In its scope, inspect it with event_rules list. If still needed, register the script again "
    "with automation_schedule, then create the rule with event_rules using the new script id. "
    "Never resend or rerun a missed event, and do any work its item still needs by hand only "
    "in the rule's original scope."
)


def _mixed(world, name='private.sh', owner=OWNER, event='route'):
    script = _script(world, name, owner)
    rid = _rule(script, event, owner)['id']
    _write('UPDATE automation_schedules SET scope_id=? WHERE id=?', 'project-b', script)
    return rid, script


def _enabled(rid):
    with closing(get_db()) as db:
        return db.execute('SELECT enabled FROM event_rules WHERE id=?', (rid,)).fetchone()[0]


def _start():
    app_startup_init._tell_owners_of_disconnected_rules(logger)


def _rules(*ids):
    return [{'rule_id': rid, 'scope': 'project:project-a'} for rid in sorted(ids)]


@pytest.mark.parametrize('move_first', [True, False])
def test_one_report_even_if_the_writer_moves_before_or_after_storage(projects, move_first):
    one, script = _mixed(projects)
    two, _ = _mixed(projects, 'other.sh', event='two')  # never fired
    event = _emit(code='private-fact')
    if move_first:
        _move('project-b')
    _start()
    assert not _enabled(one) and not _enabled(two)
    if not move_first:
        _move('project-b')
    _start()
    [details] = _told()
    assert details['rules'] == _rules(one, two)
    assert set(details) == {'rules', 'next'}
    assert details['next'] == _RECOVERY
    with closing(get_db()) as db:
        [row] = db.execute('SELECT thread_id, content, metadata FROM messages WHERE content LIKE ?',
                           (f'[EVENT: {notice.EVENT}]%',)).fetchall()
        assert row['thread_id'] == OWNER
        assert json.loads(row['metadata'])['summary'] == 'Event rules start nothing'
        assert all(value not in row['content'] + row['metadata'] for value in
                   [script, 'private.sh', 'private-fact', event, 'qa.route', 'project-b'])
    recovered = recover_threads(boot_epoch='this-boot', recovered_at=utc_now_iso(),
                                successor_id=lambda thread: f'next-{thread}')
    assert [batch.thread_id for batch in recovered.batches] == [OWNER]
    _sweep()
    assert _outcomes(one) == [('skipped', rule_runs.OTHER_SCOPE)] and not projects['calls']
    assert json.loads(_tool(OWNER, operation='list'))['rules'] == []
    assert _explained(event) == []


def test_scope_skip_keeps_the_full_reason_even_if_a_late_failure_has_a_full_length_note(projects):
    rid, _ = _mixed(projects)
    event = _emit()
    _sweep()
    # A skip has no failure note. Even a late finish cannot shorten the stored advice.
    with write_transaction(None, scope='test_late_finish') as db:
        decision = db.execute('SELECT id FROM event_route_decisions WHERE rule_id=?', (rid,)).fetchone()
        rule_runs.finish(db, decision[0], failed='late failure', note='x' * rule_runs._REASON_LIMIT)
    reason = 'its script schedule was registered in another scope; ' + _RECOVERY
    assert _explained(event) == [('skipped', f"rule {rid} did not run {OWNER}'s script: {reason}")]


def test_restore_original_trigger_from_the_tools_for_future_events_only(projects):
    path = WORKSPACE / '.threads' / OWNER / 'booking.sh'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('# booking\n')

    def register(filename):
        result = asyncio.run(AutomationScheduleTool().execute(
            _thread_id=OWNER, kind='script', script_path=str(filename)))
        return json.loads(result)['schedule']

    old = register(path)
    rid = _rule(old['id'], 'two')['id']
    # Represent an existing mismatch, which the create tool now refuses.
    _write("UPDATE automation_schedules SET scope_id='project-b' WHERE id=?", old['id'])
    missed = _emit('qa.two', 'before')
    _start()
    _emit('qa.two', 'while-off')
    _sweep()
    [report] = _told()
    assert report == {'rules': _rules(rid), 'next': _RECOVERY}
    reason = 'its script schedule was registered in another scope; ' + _RECOVERY
    assert _explained(missed) == [('skipped', f"rule {rid} did not run {OWNER}'s script: {reason}")]
    [rule] = json.loads(_tool(OWNER, operation='list'))['rules']
    assert (rule['id'], rule['enabled'], rule['skips_24h']) == (rid, False, 1)
    [schedule] = json.loads(asyncio.run(AutomationListTool().execute(_thread_id=OWNER)))['schedules']
    assert schedule['id'] == rule['script_id'] and schedule['scope_id'] == 'project-b'
    new = register(schedule['script_path'])
    assert new['scope_id'] == 'project-a' and new['id'] != schedule['id']
    trigger = {key: rule[key] for key in ('connector', 'event_type', 'action', 'match')}
    replacement = json.loads(_tool(OWNER, operation='create', script_id=new['id'], **trigger))
    assert replacement['script_id'] == new['id'] and replacement['id'] != rid
    _start()
    _emit('qa.route', 'unrelated')
    _sweep()
    assert not projects['calls'] and _told() == [report]
    future = _emit('qa.two', 'after')
    _sweep()
    [(filename, event)] = projects['calls']
    assert (filename, event['id'], event['rule_id']) == (path.name, future, replacement['id'])
    assert _outcomes(replacement['id']) == [('ran', None)]
    assert _outcomes(rid) == [('skipped', reason)]


@pytest.mark.parametrize('prior_notice', [False, True])
def test_both_reports_survive_in_either_order(projects, prior_notice):
    old, _, _ = _left_behind(projects)
    if prior_notice:
        assert notice.tell_owners_of_disconnected_rules() == 1
    rid, _ = _mixed(projects, event='two')
    _start()
    _start()
    assert len(_told()) == 2
    assert {item['rules'][0]['rule_id'] for item in _told()} == {old['id'], rid}
    assert _enabled(old['id']) and not _enabled(rid)
    later, _ = _mixed(projects, 'later.sh', event='three')
    _start()
    assert len(_told()) == 3 and not _enabled(later)
    with closing(get_db()) as db:
        assert not db.execute('SELECT 1 FROM dead_letter_events').fetchone()


def test_same_rule_is_disabled_before_the_old_notice_looks_for_a_new_registration(projects):
    rule, old, _ = _left_behind(projects)
    _write("UPDATE automation_schedules SET scope_id='project-b' WHERE id=?", old)
    _start()
    [report] = _told()
    assert report['rules'] == _rules(rule['id'])


@pytest.mark.parametrize('archived', [False, True])
def test_failed_storage_rolls_back_only_that_writer_and_retries(projects, archived):
    first, _ = _mixed(projects)
    second, _ = _mixed(projects, 'second.sh', event='two')
    other, _ = _mixed(projects, 'third.sh', OTHER)
    if archived:
        _write("UPDATE threads SET lifecycle_state='archived', archived_reason='user' WHERE id=?", OWNER)
        _write("CREATE TRIGGER deny BEFORE INSERT ON dead_letter_events BEGIN SELECT RAISE(ABORT, 'deny'); END")
    else:
        _write(f"CREATE TRIGGER deny BEFORE INSERT ON messages WHEN NEW.thread_id='{OWNER}' "
               "BEGIN SELECT RAISE(ABORT, 'deny'); END")
    _start()
    assert _enabled(first) and _enabled(second) and not _enabled(other)
    assert not _told() and _told(OTHER)[0]['rules'] == _rules(other)
    with closing(get_db()) as db:
        assert not db.execute('SELECT 1 FROM dead_letter_events').fetchone()
    _write('DROP TRIGGER deny')
    _start()
    _start()
    assert not _enabled(first) and not _enabled(second) and len(_told(OTHER)) == 1
    if archived:
        assert not _told()
        with closing(get_db()) as db:
            [parked] = db.execute('SELECT * FROM dead_letter_events').fetchall()
        payload = json.loads(parked['payload_json'])
        assert parked['status'] == 'parked' and payload['owner'] == OWNER
        assert payload['rules'] == _rules(first, second)
        assert payload['next'] == _RECOVERY
        assert set(payload) == {'rules', 'next', 'owner', 'summary'}
    else:
        [report] = _told()
        assert report['rules'] == _rules(first, second)


def test_prune_once_per_affected_scope_in_the_notice_transaction(projects, monkeypatch):
    stale, fresh, outside = [_rule(_script(projects, name))['id'] for name in
                             ('old.sh', 'fresh.sh', 'outside.sh')]
    _emit()
    _sweep()
    assert all(_outcomes(rid) for rid in (stale, fresh, outside))
    first, _ = _mixed(projects)
    second, _ = _mixed(projects, 'second.sh', event='two')
    third, _ = _mixed(projects, 'third.sh', event='three')
    _write("UPDATE event_rules SET scope='workspace' WHERE id=?", third)
    _write("UPDATE event_rules SET scope='project:project-b' WHERE id=?", outside)
    old = datetime.now(timezone.utc) - rules.RETENTION - timedelta(days=1)
    _write('UPDATE event_rules SET enabled=0, updated_at=? WHERE id IN (?,?)', old.isoformat(), stale, outside)
    _write('UPDATE event_rules SET enabled=0, updated_at=? WHERE id=?', utc_now_iso(), fresh)
    _write("CREATE TRIGGER deny BEFORE INSERT ON messages BEGIN SELECT RAISE(ABORT, 'deny'); END")
    _start()
    assert _outcomes(stale) and _enabled(first) and not _told()
    _write('DROP TRIGGER deny')
    prune = Mock(wraps=rules.prune_disabled)
    monkeypatch.setattr(rules, 'prune_disabled', prune)
    _start()
    _start()
    with closing(get_db()) as db:
        assert not db.execute('SELECT 1 FROM event_rules WHERE id=?', (stale,)).fetchone()
    assert not _outcomes(stale) and _outcomes(fresh) and _outcomes(outside)
    assert all(not _enabled(rid) for rid in (first, second, third))
    [report] = _told()
    assert {item['rule_id'] for item in report['rules']} == {first, second, third}
    assert sorted(call.args[1] for call in prune.call_args_list) == ['project:project-a', 'workspace']


def test_recheck_under_write_lock_and_preserve_disabled_rules(projects):
    from automation import script_rule_repair as repair

    fixed, script = _mixed(projects)
    disabled, _ = _mixed(projects, 'disabled.sh', event='two')
    valid = _rule(_script(projects, 'valid.sh'), 'three')['id']
    _emit('qa.three')
    _write("UPDATE automation_schedules SET scope_id='project-a' WHERE id=?", script)
    _write('UPDATE event_rules SET enabled=0 WHERE id IN (?,?)', disabled, valid)
    with write_transaction(None, scope='test_recheck') as db:
        repair.repair_writer(db, OWNER, [fixed, disabled, valid])
    _start()
    assert _enabled(fixed) and not _enabled(disabled) and not _enabled(valid) and not _told()
    _sweep()
    assert _outcomes(valid) == [('skipped', rule_runs.TURNED_OFF)]
