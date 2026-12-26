"""Restart attribution across checkpoint installs."""
from dataclasses import replace

import pytest

from tests.test_checkpoint_store import _capture, _db, _request, _seed_thread


@pytest.mark.parametrize('part', ['manifest', 'receipt'])
def test_restart_does_not_take_values_after_next_install(part):
    from api.audit_restart_attribution import _measure_instructions, _measure_tools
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
        assert _measure_instructions(
            db, 'thread-1', '2026-12-10T00:00:00', '2026-12-10T01:00:00') == 'no_turn_since'
    else:
        insert_message('thread-1', 'assistant', 'x', metadata={'turn_id': 'turn', 'context_usage': {'token_usage_available': True, 'token_source': 'measured', 'tool_def_tokens': 42}}, created_at='2026-12-10T02:00:00', db=db)
        assert _measure_tools(
            db, 'codex', 'thread-1', 2, '2026-12-10T01:00:00') == 'no_finished_turn_since'


def test_report_bounds_the_estimates_by_the_next_install_outside_the_window(isolated_db, monkeypatch):
    """The window's latest checkpoint is not the chat's: a later one's values are not taken."""
    import sqlite3

    from infra import audit_reads
    from tests.test_audit_restart_holds import (
        _add_manifest_turn, _add_receipt, _install_at, _leave_unsaved, _read, _save_all, _seed_threads,
    )

    monkeypatch.setattr(audit_reads, 'DB_PATH', isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        _install_at(db, 'agent-1', cid='cp-1', at='2026-12-10T00:00:00', source_harness='codex')
        _save_all(db)
        _install_at(db, 'agent-1', cid='cp-2', at='2026-12-12T00:00:00', through_seq=102, source_harness='codex')
        _leave_unsaved(db, 'cp-2')
        _add_manifest_turn(db, 'agent-1', tokens=77, started_at='2026-12-12T03:00:00')
        _add_receipt(db, 'agent-1', seq=103, receipt={'token_usage_available': True,
                     'token_source': 'measured', 'tool_def_tokens': 42})
        db.execute("UPDATE messages SET created_at='2026-12-12T03:00:00' WHERE thread_id='agent-1'")
        db.commit()

        def latest(until):
            rows = _read(isolated_db, until=until)['rows']
            row = next(r for r in rows if r['kind'] == 'persistent_agent')
            return row['latest']['estimates_not_from_checkpoint']

        # Until cp-2's sizes are saved its install time still ends cp-1's life.
        for _ in range(2):
            early = latest('2026-12-11T00:00:00Z')
            assert early['instructions']['not_measured'] == {'no_turn_since': 1}
            assert early['tool_definitions']['not_measured'] == {'no_finished_turn_since': 1}
            _save_all(db)
    late = latest('2026-12-13T00:00:00Z')
    assert late['instructions']['tokens'][2] == 77
    assert late['tool_definitions']['tokens'][2] == 42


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
    assert _measure_tools(db, 'codex', 'thread-1', 3, '2026-12-10T02:00:00') == 'no_finished_turn_since'


def test_manifest_prefix_excludes_backdated_turn_after_future_turn():
    from api.audit_restart_attribution import _measure_instructions

    db = _db()
    _seed_thread(db, 'thread-1')
    db.execute("INSERT INTO context_manifests (id,harness,entries_json,entry_count,created_at) VALUES ('gm','native','[]',0,'t')")
    for turn, started, manifest in (('future', '2026-12-10T03:00:00', None),
                                    ('backdated', '2026-12-10T01:00:00', 'gm')):
        db.execute("INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,boot_epoch,context_manifest_id) VALUES (?,'thread-1',0,'m','completed',?,'b',?)", (turn, started, manifest))
    assert _measure_instructions(
        db, 'thread-1', '2026-12-10T00:00:00', '2026-12-10T02:00:00') == 'no_turn_since'


def test_restart_turn_without_manifest_is_unavailable_not_a_later_turns_value():
    from api.audit_restart_attribution import _measure_instructions

    db = _db()
    _seed_thread(db, 'thread-1')
    db.execute("INSERT INTO context_manifests (id,harness,entries_json,entry_count,created_at) "
               "VALUES ('gm','native','[{\"prompt_tokens\":77}]',1,'t')")
    for turn, started, manifest in (('restart', '2026-12-10T01:00:00', None),
                                    ('later', '2026-12-10T01:30:00', 'gm')):
        db.execute("INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,boot_epoch,context_manifest_id) VALUES (?,'thread-1',0,'m','completed',?,'b',?)", (turn, started, manifest))
    assert _measure_instructions(
        db, 'thread-1', '2026-12-10T00:00:00', '2026-12-10T02:00:00') == 'turn_has_no_manifest'
