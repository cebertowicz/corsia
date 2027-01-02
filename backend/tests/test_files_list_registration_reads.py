"""A Files list reads every registration, so a Keep behind a link shows, and pays little for each."""
from datetime import datetime, timezone

import pytest

from infra import config
from infra.database import get_db
from registry import entry_index, keep_pane, models
from registry.keep_pane import pane_keep_fields
from registry.shared_principals import UI_PRINCIPAL
from tests.registry_helpers import make_thread


@pytest.fixture
def db(isolated_db):
    connection = get_db()
    yield connection
    connection.close()


def _register(db, path, owner):
    models.register_artifact(integration='local', type='document', external_id=str(path), path=str(path),
                             parent_thread_id=owner, retention='durable', db=db)


def _work_folder(db, prefix):
    thread = make_thread(db, prefix=prefix)
    folder = config.WORKSPACE.resolve() / '.threads' / thread / 'scratch'
    folder.mkdir(parents=True, exist_ok=True)
    return thread, folder


def _file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('x')
    return path


def _kept(db, rows):
    fields = pane_keep_fields(db, rows, datetime.now(timezone.utc))
    return {path: fields[path][0] for path in rows}


def test_a_keep_stored_through_a_link_no_row_goes_through_shows(db):
    _, folder = _work_folder(db, 'files-list')
    other, elsewhere = _work_folder(db, 'other-chat')
    row, plain = _file(folder / 'moved.md'), _file(folder / 'plain.md')
    _register(db, _file(elsewhere / 'moved.md'), other)
    db.commit()
    (elsewhere / 'moved.md').unlink()
    (elsewhere / 'moved.md').symlink_to(row)

    assert _kept(db, {str(row): row, str(plain): plain}) == {str(row): True, str(plain): False}


def test_a_keep_beside_a_row_shows_through_a_link_into_their_folder(db):
    mine, folder = _work_folder(db, 'files-list')
    other, _ = _work_folder(db, 'other-chat')
    row, beside = _file(folder / 'run' / 'sub' / 'f.md'), _file(folder / 'run' / 'sub' / 'g.md')
    link = config.WORKSPACE.resolve() / f'by-link-{mine}'
    link.symlink_to(row.parent)
    _register(db, link / beside.name, other)
    db.commit()

    assert _kept(db, {str(link / row.name): row}) == {str(link / row.name): True}


def test_a_link_that_changes_between_the_two_reads_is_followed_again(db, monkeypatch):
    _, folder = _work_folder(db, 'files-list')
    _, elsewhere = _work_folder(db, 'other-chat')
    row, outside = _file(folder / 'plain.md'), _file(elsewhere / 'outside.md')
    link = elsewhere / 'link.md'
    link.symlink_to(outside)
    _register(db, link, UI_PRINCIPAL)
    db.commit()
    marks = keep_pane.collect_marks

    def swapped_first(*args, **kwargs):
        link.unlink()
        link.symlink_to(row)
        return marks(*args, **kwargs)

    monkeypatch.setattr(keep_pane, 'collect_marks', swapped_first)

    assert _kept(db, {str(row): row}) == {str(row): True}


def test_each_folder_of_other_chats_is_worked_out_once_in_each_read(db, monkeypatch):
    _, folder = _work_folder(db, 'files-list')
    other, elsewhere = _work_folder(db, 'other-chat')
    row = _file(folder / 'plain.md')
    for run in range(3):
        for number in range(20):
            path = elsewhere / f'run-{run}' / f'file-{number}.md'
            _register(db, path, other if number % 2 else UI_PRINCIPAL)
    db.commit()
    followed = []
    original = entry_index.resolve_with_memo
    monkeypatch.setattr(entry_index, 'resolve_with_memo',
                        lambda path, memo: followed.append(str(path)) or original(path, memo))

    assert _kept(db, {str(row): row}) == {str(row): False}
    assert sorted(followed) == sorted(2 * [str(elsewhere / f'run-{run}') for run in range(3)])
