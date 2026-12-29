"""The Files list reads only the registrations that can hold one of its own rows."""
from datetime import datetime, timezone

import pytest

from infra import config
from infra.database import get_db
from registry import models
from registry.entry_index import EntryIndex
from registry.keep_areas import WorkAreas
from registry.keep_pane import pane_keep_fields
from registry.keep_state import collect_marks
from registry.shared_principals import UI_PRINCIPAL
from tests.registry_helpers import make_thread


@pytest.fixture
def db(isolated_db):
    connection = get_db()
    yield connection
    connection.close()


def _register(db, path, owner, retention='durable'):
    models.register_artifact(integration='local', type='document', external_id=str(path), path=str(path),
                             parent_thread_id=owner, retention=retention, db=db)


def _work_folder(db, prefix):
    thread = make_thread(db, prefix=prefix)
    folder = config.WORKSPACE.resolve() / '.threads' / thread / 'scratch'
    folder.mkdir(parents=True, exist_ok=True)
    return thread, folder


def _files(folder, names):
    paths = [folder / name for name in names]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('x')
    return paths


def test_other_chats_registrations_are_not_read(db, monkeypatch):
    mine, folder = _work_folder(db, 'files-list')
    other, elsewhere = _work_folder(db, 'other-chat')
    rows = _files(folder, ['kept.md', 'plain.md'])
    _register(db, rows[0], mine)
    _register(db, rows[1], mine, 'ephemeral')
    for number, path in enumerate(_files(elsewhere, [f'file-{number}.md' for number in range(20)])):
        _register(db, path, UI_PRINCIPAL if number % 2 else other)
    db.commit()
    looked_at = set()
    original = EntryIndex.touched

    def touched(self, path, **how):
        looked_at.add(str(path))
        return original(self, path, **how)

    monkeypatch.setattr(EntryIndex, 'touched', touched)
    statements = []
    db.set_trace_callback(statements.append)
    try:
        fields = pane_keep_fields(db, {str(row): row for row in rows}, datetime.now(timezone.utc))
    finally:
        db.set_trace_callback(None)

    assert (fields[str(rows[0])][0], fields[str(rows[1])][0]) == (True, False)
    assert looked_at == {str(rows[0])}
    reads = [sql for sql in statements if 'JOIN artifact_registrations' in sql]
    assert len(reads) == 2
    for sql in reads:
        plan = [step[3] for step in db.execute('EXPLAIN QUERY PLAN ' + sql)]
        assert sum('idx_artifact_identities_keep_path' in step for step in plan) == 2, plan
        assert not any(step.startswith(('SCAN i', 'SCAN r')) for step in plan), plan


def _both_reads(db, rows):
    """The entries and marks of these rows, by the narrow read and by the full one."""
    from registry.nearby_registrations import NearbyRegistrations

    answers = []
    for near in (NearbyRegistrations(rows), None):
        areas = WorkAreas(db)
        locations = areas.entries_for(list(rows), resolved=rows, near=near)
        assert areas.valid
        marks = collect_marks(db, list(locations.values()), areas=areas, near=near)
        answers.append((locations, {entry: sorted(found) for entry, found in marks.items()}))
    return answers


@pytest.mark.parametrize('owner', ['agent', 'person'])
def test_narrow_and_full_reads_agree(db, owner):
    mine, folder = _work_folder(db, 'files-list')
    other = UI_PRINCIPAL if owner == 'person' else make_thread(db, prefix='other-chat')
    plain = folder.parent / 'plain'  # an entry of the chat's own folder, whose root is no scratch folder
    names = ['at', 'under', 'b', 'b-2', 'b0', 'a%c', 'abc', 'a_d', 'aXd', 'none']
    files = _files(folder, [f'{name}/sub/f.md' for name in names]) + _files(plain, ['f.md'])
    held = [folder / 'at', folder / 'under' / 'sub' / 'f.md', folder / 'b-2', folder / 'a%c' / 'sub',
            folder / 'a_d', plain.parent, folder.parent.parent]
    for path in held:
        _register(db, path, other)
    db.commit()

    narrow, full = _both_reads(db, {str(path): path for path in files})

    assert narrow == full
    entries, marks = full
    kept = {entry.name for entry, found in marks.items() if found}
    left_out = {path.parent.parent.name for path in files[:-1] if str(path) not in entries}
    assert (left_out if owner == 'person' else kept - {'plain'}) == {'at', 'under', 'b-2', 'a%c', 'a_d'}
    # The registered chat folder is above plain, in plain's own work area.
    assert (str(files[-1]) not in entries) if owner == 'person' else 'plain' in kept


@pytest.mark.parametrize('owner', ['agent', 'person'])
def test_registration_stored_through_the_lists_own_link_is_found(db, owner):
    mine, folder = _work_folder(db, 'files-list')
    other = UI_PRINCIPAL if owner == 'person' else make_thread(db, prefix='other-chat')
    link = config.WORKSPACE.resolve() / f'by-link-{mine}'
    link.symlink_to(folder)
    row, *_ = _files(folder, ['run/f.md', 'run/deep/g.md', 'next/h.md', 'free/i.md'])
    for path in (link / 'run' / 'deep' / 'g.md', link / 'next'):
        _register(db, path, other)
    db.commit()
    rows = {str(link / 'run' / 'f.md'): row, str(folder / 'next' / 'h.md'): folder / 'next' / 'h.md',
            str(folder / 'free' / 'i.md'): folder / 'free' / 'i.md'}

    narrow, full = _both_reads(db, rows)

    assert narrow == full
    entries, marks = full
    if owner == 'person':
        assert list(entries) == [str(folder / 'free' / 'i.md')]
    else:
        assert {entry.name for entry, found in marks.items() if found} == {'run', 'next'}


def test_link_no_row_goes_through_is_the_one_known_difference(db):
    """Another chat's path that leads here only through a link: the list can miss that Keep, cleanup can't."""
    mine, folder = _work_folder(db, 'files-list')
    other, elsewhere = _work_folder(db, 'other-chat')
    row, = _files(folder, ['moved/f.md'])
    _register(db, elsewhere / 'moved' / 'f.md', other)
    db.commit()
    (elsewhere / 'moved').symlink_to(folder / 'moved')

    (_, narrow), (_, full) = _both_reads(db, {str(row): row})

    assert narrow == {folder / 'moved': []}
    assert [source for _, source in full[folder / 'moved']] == ['registration']


def test_unreadable_ownership_still_reads_unknown(db, monkeypatch):
    import sqlite3
    from registry import keep_areas

    mine, folder = _work_folder(db, 'files-list')
    row, = _files(folder, ['f.md'])

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError('unreadable')

    monkeypatch.setattr(keep_areas, 'person_owned_paths', fail)
    assert pane_keep_fields(db, {str(row): row}, datetime.now(timezone.utc)) == {str(row): (None, None)}
