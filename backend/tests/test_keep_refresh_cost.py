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


def _reference_marks(db, locations, areas):
    """The pairwise rule collect_marks must keep: every mark tested against every entry."""
    from pathlib import Path
    from registry.identity_bridge import OWNER_REGISTRATION_STATES
    from registry.keep_paths import canonical_path
    from registry.keep_state import _date

    states = ','.join('?' for _ in OWNER_REGISTRATION_STATES)
    rows = [(r[0], r[1], 'registration') for r in db.execute(
        f"""SELECT i.path,r.created_at FROM artifact_identities i
            JOIN artifact_registrations r ON r.artifact_id=i.id
            WHERE i.state='active' AND i.retention='durable' AND r.retired_at IS NULL
              AND r.relationship_state IN ({states}) AND i.path IS NOT NULL
              AND i.path != '' AND instr(i.path, '://')=0""", OWNER_REGISTRATION_STATES)]
    rows += [(r[0], r[1], r[2]) for r in db.execute('SELECT path,kept_at,source FROM file_keeps')]
    unique = list(dict.fromkeys(locations))
    result = {entry: [] for _, entry in unique}
    parents = {}
    for path, at, source in rows:
        mark = canonical_path(path, parents) if source == 'registration' else Path(path)
        for root, entry in unique:
            if source == 'registration' and areas.is_working_root(root) and (mark == root or root in mark.parents):
                continue
            if mark == entry or entry in mark.parents or (mark in entry.parents and (mark == root or root in mark.parents)):
                result[entry].append((_date(at), source))
    return result


def test_collect_marks_matches_the_pairwise_rule_and_tests_each_root_once(isolated_db, monkeypatch):
    from registry.keep_areas import WorkAreas
    from registry.keep_state import collect_marks

    db = get_db()
    thread = make_session(db, prefix='keep-marks')
    base = config.WORKSPACE / '.threads' / thread
    work, plain = base / 'working', base / 'plain'
    entries = []
    for index in range(6):
        for root in (work, plain):
            entry = root / f'entry-{index}'
            (entry / 'sub').mkdir(parents=True)
            (entry / 'sub' / 'f.md').write_text('x')
            entries.append(entry)
    when = datetime.now(timezone.utc).isoformat()
    for entry, retention in ((entries[0], 'durable'), (entries[1] / 'sub' / 'f.md', 'durable'),
                             (entries[3], 'durable'), (work, 'durable'), (plain, 'durable'),
                             (entries[5], 'ephemeral')):
        models.register_artifact(integration='local', type='document', external_id=str(entry), path=str(entry),
                                 parent_thread_id=thread, retention=retention, db=db)
    for path in (entries[2], plain / 'entry-3' / 'sub', base):
        db.execute("INSERT INTO file_keeps(path,kept_at,kept_by_kind,source) VALUES (?,?,'person','manual')",
                   (str(path.resolve()), when))
    db.commit()
    areas = WorkAreas(db)
    locations = list(areas.entries_for([str(entry.resolve()) for entry in entries]).values())
    assert len(locations) == len(entries)
    calls = []
    original = WorkAreas.is_working_root
    monkeypatch.setattr(WorkAreas, 'is_working_root', lambda self, root: calls.append(root) or original(self, root))
    marks = collect_marks(db, locations, areas=areas)
    tested = len(calls)
    reference = _reference_marks(db, locations, areas)
    assert {entry: sorted(found) for entry, found in marks.items()} == {entry: sorted(found) for entry, found in reference.items()}
    assert any(marks.values())
    assert tested <= len({root for root, _ in locations})
    db.close()
