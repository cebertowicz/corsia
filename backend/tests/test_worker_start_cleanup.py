"""Worker cleanup reports unexpected failures without removing nonempty inputs."""

import errno
import json
import sqlite3
from pathlib import Path

from loguru import logger


def test_unreadable_worker_records_warn_with_thread_id(monkeypatch):
    from automation import worker_inputs
    from subagents.cc_runtime_helpers import CCWorkingDirMissing

    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE threads (id TEXT, spawned_by TEXT, project_id TEXT, "
               "confinement TEXT, confined_read_dirs TEXT)")
    db.execute("INSERT INTO threads VALUES ('owner', NULL, 'project', NULL, NULL)")
    db.execute("INSERT INTO threads VALUES ('damaged', 'owner', NULL, 'untrusted', 'broken')")
    db.execute("INSERT INTO threads VALUES ('missing-root', 'owner', NULL, 'untrusted', ?)",
               (json.dumps(['/missing/workers/1']),))
    def missing(*_):
        raise CCWorkingDirMissing('', 'project')
    monkeypatch.setattr(worker_inputs, 'owner_root', missing)
    warnings = []
    sink = logger.add(lambda message: warnings.append(message.record['message']), level='WARNING')
    try:
        assert worker_inputs.worker_start_dirs(db, 'damaged') == []
        assert worker_inputs.worker_start_dirs(db, 'missing-root') == []
    finally:
        logger.remove(sink)
        db.close()
    assert len(warnings) == 2
    assert 'damaged' in warnings[0]
    assert 'missing-root' in warnings[1]


def test_cleanup_warns_on_unexpected_error_and_skips_expected(monkeypatch):
    from automation.worker_inputs import remove_empty_start_dirs

    def fail(path):
        number = {'missing': errno.ENOENT, 'full': errno.ENOTEMPTY, 'denied': errno.EACCES}[path.name]
        raise OSError(number, 'failure', str(path))
    monkeypatch.setattr(Path, 'rmdir', fail)
    warnings = []
    sink = logger.add(lambda message: warnings.append(message.record['message']), level='WARNING')
    try:
        remove_empty_start_dirs([Path('/tmp/missing'), Path('/tmp/full'), Path('/tmp/denied')])
    finally:
        logger.remove(sink)
    assert len(warnings) == 1
    assert '/tmp/denied' in warnings[0]
