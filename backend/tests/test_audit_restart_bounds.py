"""Restart attribution across checkpoint installs."""
from dataclasses import replace

import pytest

from tests.test_checkpoint_store import _capture, _db, _request, _seed_thread


@pytest.mark.parametrize('part', ['manifest', 'receipt'])
def test_restart_does_not_take_values_after_next_install(part):
    from api.audit_restart_holds import _measure_instructions, _measure_tools
    from infra import checkpoints
    from infra.input_admission import accept_thread_input
    from infra.queries import insert_message
    from infra.thread_inputs import start_idle_turn
    from infra.turn_manifest_binding import bind_turn_manifest

    db = _db()
    _seed_thread(db, 'thread-1')
    first = checkpoints.create_running(_request('thread-1', 'cp-1', through_seq=2), db=db)
    _capture(db, first.id)
    assert checkpoints.install(first.id, installed_at='2026-12-10T00:00:00', db=db).status == 'installed'
    second = checkpoints.create_running(replace(_request('thread-1', 'cp-2'), previous_generation_id=first.id), db=db)
    _capture(db, second.id)
    assert checkpoints.install(second.id, installed_at='2026-12-10T01:00:00', db=db).status == 'installed'
    accept_thread_input('thread-1', role='user', content='continue', intent='apply_now',
                        message_id='restart-input', db=db)
    assert start_idle_turn('thread-1', turn_id='turn', boot_epoch='b',
                           started_at='2026-12-10T02:00:00', db=db) is not None
    if part == 'manifest':
        db.execute("INSERT INTO context_manifests (id,harness,entries_json,entry_count,created_at) VALUES ('gm','native','[]',0,'t')")
        bind_turn_manifest(db, thread_id='thread-1', turn_id='turn', manifest_id='gm',
                           status='recorded')
        measured = {'_values': [], 'unavailable': 0}
        _measure_instructions(measured, db, 'thread-1', '2026-12-10T00:00:00', '2026-12-10T01:00:00')
        assert measured['unavailable'] == 1
    else:
        insert_message('thread-1', 'assistant', 'x', metadata={'turn_id': 'turn', 'context_usage': {'token_usage_available': True, 'token_source': 'measured', 'tool_def_tokens': 42}}, created_at='2026-12-10T02:00:00', db=db)
        measured = {'_values': [], 'null_reasons': {}}
        _measure_tools(measured, db, 'codex', 'thread-1', 2, '2026-12-10T01:00:00')
        assert measured['null_reasons'].get('no_terminal_receipt_after_install') == 1


def test_report_attributes_later_values_only_to_later_checkpoint(isolated_db, monkeypatch):
    import sqlite3

    from infra import audit_reads
    from tests.test_audit_restart_holds import _add_manifest_turn, _add_receipt, _install, _read, _seed_threads

    monkeypatch.setattr(audit_reads, 'DB_PATH', isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        _install(db, 'agent-1', cid='cp-1', through_seq=100, source_harness='codex')
        _install(db, 'agent-1', cid='cp-2', through_seq=102, source_harness='codex')
        db.execute("UPDATE checkpoints SET installed_at='2026-12-10T02:00:00' WHERE id='cp-2'")
        _add_manifest_turn(db, 'agent-1', tokens=77, started_at='2026-12-10T03:00:00')
        _add_receipt(db, 'agent-1', seq=103, receipt={'token_usage_available': True,
                     'token_source': 'measured', 'tool_def_tokens': 42})
        db.execute("UPDATE messages SET created_at='2026-12-10T03:00:00' WHERE thread_id='agent-1'")
        db.commit()
    row = next(r for r in _read(isolated_db)['rows'] if r['kind'] == 'persistent_agent')
    instructions = row['parts']['instructions_tokens']
    tools = row['parts']['tool_definition_tokens']
    assert instructions['unavailable'] == 1
    assert instructions['tokens']['total'] == 77
    assert tools['null_reasons']['no_terminal_receipt_after_install'] == 1
    assert tools['tokens']['total'] == 42


def test_receipt_prefix_excludes_backdated_message_after_future_row():
    from api.audit_restart_attribution import _measure_tools
    from infra.queries import insert_message

    db = _db()
    _seed_thread(db, 'thread-1')
    receipt = {'context_usage': {'token_usage_available': True, 'token_source': 'measured',
                                 'tool_def_tokens': 42}}
    insert_message('thread-1', 'user', 'future', created_at='2026-12-10T03:00:00', db=db)
    insert_message('thread-1', 'user', 'backdated', metadata=receipt,
                   created_at='2026-12-10T01:00:00', db=db)
    measured = {'_values': [], 'null_reasons': {}}
    _measure_tools(measured, db, 'codex', 'thread-1', 3, '2026-12-10T02:00:00')
    assert measured['_values'] == []
    assert measured['null_reasons']['no_terminal_receipt_after_install'] == 1


def test_manifest_prefix_excludes_backdated_turn_after_future_turn():
    from api.audit_restart_attribution import _measure_instructions

    db = _db()
    _seed_thread(db, 'thread-1')
    db.execute("INSERT INTO context_manifests (id,harness,entries_json,entry_count,created_at) VALUES ('gm','native','[]',0,'t')")
    for turn, started, manifest in (('future', '2026-12-10T03:00:00', None),
                                    ('backdated', '2026-12-10T01:00:00', 'gm')):
        db.execute("INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,boot_epoch,context_manifest_id) VALUES (?,'thread-1',0,'m','completed',?,'b',?)", (turn, started, manifest))
    measured = {'_values': [], 'unavailable': 0}
    _measure_instructions(measured, db, 'thread-1', '2026-12-10T00:00:00', '2026-12-10T02:00:00')
    assert measured['unavailable'] == 1
    assert measured['_values'] == []


def test_restart_turn_without_manifest_is_unavailable_not_a_later_turns_value():
    from api.audit_restart_attribution import _measure_instructions

    db = _db()
    _seed_thread(db, 'thread-1')
    db.execute("INSERT INTO context_manifests (id,harness,entries_json,entry_count,created_at) "
               "VALUES ('gm','native','[{\"prompt_tokens\":77}]',1,'t')")
    for turn, started, manifest in (('restart', '2026-12-10T01:00:00', None),
                                    ('later', '2026-12-10T01:30:00', 'gm')):
        db.execute("INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,boot_epoch,context_manifest_id) VALUES (?,'thread-1',0,'m','completed',?,'b',?)", (turn, started, manifest))
    measured = {'_values': [], 'unavailable': 0}
    _measure_instructions(measured, db, 'thread-1', '2026-12-10T00:00:00', '2026-12-10T02:00:00')
    assert measured['unavailable'] == 1
    assert measured['_values'] == []
