"""Keep refresh writes only changed entries on repeated pane reads."""
import os
import time
from datetime import datetime, timezone

from infra import config
from infra.database import get_db
from registry import models
from registry import keep_facts
from registry.keep_state import leave_date
from tests.registry_helpers import make_session


def test_refresh_cost_is_constant_for_unchanged_entries_and_one_touch(isolated_db, monkeypatch):
    db = get_db()
    thread = make_session(db, prefix='keep-refresh-cost')
    root = config.WORKSPACE / '.threads' / thread / 'working'
    root.mkdir(parents=True, exist_ok=True)

    class SharedConnection:
        def __getattr__(self, name):
            return getattr(db, name)

        def close(self):
            pass

    monkeypatch.setattr(keep_facts, 'get_db', lambda: SharedConnection())
    paths = []

    def add_entries(count):
        for index in range(len(paths), count):
            entry = root / f'entry-{index}'
            path = entry / 'nested' / 'result.md'
            path.parent.mkdir(parents=True)
            path.write_text('x')
            future = time.time() + 30 * 86400
            os.utime(path, (future, future))
            paths.append(path)
            models.register_artifact(integration='local', type='document', external_id=str(entry),
                                     path=str(entry), parent_thread_id=thread, retention='ephemeral', db=db)

    def trace_refresh():
        statements = []
        db.set_trace_callback(statements.append)
        try:
            keep_facts.refresh_for_thread(thread)
        finally:
            db.set_trace_callback(None)
        return statements

    counts = []
    touch_counts = []
    for count in (2, 8):
        add_entries(count)
        trace_refresh()
        unchanged = trace_refresh()
        counts.append(len(unchanged))
        assert not any('INSERT INTO file_keep_' in sql for sql in unchanged)
        entry = paths[0].parent.parent.resolve()
        before = keep_facts.cached_states(db, [entry])[entry]
        assert before is not None
        before_date, _ = leave_date(before, db, datetime.now(timezone.utc))
        stat = paths[0].stat()
        paths[0].write_text('changed')
        os.utime(paths[0], (stat.st_mtime + 10, stat.st_mtime + 10))
        touched = trace_refresh()
        touch_counts.append(len(touched))
        writes = [sql for sql in touched if 'INSERT INTO file_keep_entry_facts' in sql]
        assert len(writes) == 1
        after = keep_facts.cached_states(db, [entry])[entry]
        assert after is not None and after['last_change'] > before['last_change']
        after_date, _ = leave_date(after, db, datetime.now(timezone.utc))
        assert after_date > before_date
    assert counts[0] == counts[1]
    assert touch_counts[0] == touch_counts[1]
    db.close()
