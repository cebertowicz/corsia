"""After a night, the Files list shows the day a finished helper's folders leave.

Each test here runs the real nightly run and reads the real Files-list answer.
Approved file keep and cleanup design, project owner's decision 2026-12-01 (FK5).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import shutil
import sqlite3

import pytest

from core import file_cleanup as cleanup
from core import file_cleanup_dates as dates
from core.file_cleanup_state import activate
from core.thread_lifecycle import reactivate_retired_worker
from jobs import file_cleanup_run as run
from registry.keep_facts import cached_states
from registry.keep_pane import pane_keep_fields
from registry.keep_walk import entry_estimate
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    DAY, SECOND, STARTED, db, make_file, make_folder, register, workspace,
)
from tests.test_file_cleanup_first_wait import HELPER, STARTER, settled
from tests.test_file_cleanup_night import state, thread
from tests.test_file_cleanup_start import fresh  # noqa: F401  (fixture)
from tests.test_file_cleanup_whole_life import _midday


@pytest.fixture
def helpers(fresh, workspace):  # noqa: F811
    """An install whose cleanup covers finished helpers' files alone, started 30 days back."""
    thread(fresh, STARTER)
    activate(fresh, STARTED - 30 * DAY)
    return fresh


def _night(db, at):
    run.run_once(db, at)
    assert state(db, at)[0] == "ok"


def _shown(db, path):
    """What the Files list gives for one row: whether kept, and its leave date or None."""
    return pane_keep_fields(db, {str(path): path}, datetime.now(timezone.utc))[str(path)]


def _events(db):
    return [json.loads(row[0]) for row in db.execute(
        "SELECT attributes FROM outcome_events WHERE event_name='document.file_cleanup.dates_filled' ORDER BY rowid")]


def test_a_finished_helpers_folder_shows_the_day_it_leaves(helpers, workspace):
    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "drafts")
    page = make_file(drafts / "page.md")
    register(db, page, HELPER)
    register(db, page, STARTER)  # The starter's list holds the helper's file too.
    _night(db, _midday())

    kept, leaves = _shown(db, page)
    assert kept is False and leaves is not None
    events = _events(db)
    assert [event["result"] for event in events] == ["ok"] and events[0]["stored"] >= 1

    # The day the list shows is the day the cleanup uses.
    leaves_at = datetime.fromisoformat(leaves)
    assert cleanup.run_cleanup(db, now=leaves_at - SECOND).removed == []
    assert [str(path) for path in cleanup.run_cleanup(db, now=leaves_at + SECOND).removed] == [str(drafts)]


def test_a_lasting_agents_folder_and_a_repository_show_no_date(helpers, workspace):
    db = helpers
    settled(db)
    thread(db, "at-work")
    lasting = make_folder(workspace / ".threads" / "at-work" / "working" / "draft")
    register(db, lasting / "top.txt", "at-work")
    clone = make_folder(workspace / ".threads" / HELPER / "scratch" / "clone")
    (clone / ".git").mkdir()
    register(db, clone / "top.txt", HELPER)
    _night(db, _midday())

    assert _shown(db, lasting / "top.txt") == (None, None)
    assert _shown(db, clone / "top.txt") == (None, None)
    stored = db.execute("SELECT count(*) FROM file_keep_entry_facts WHERE path IN (?,?)",
                        (str(lasting.resolve()), str(clone.resolve()))).fetchone()[0]
    assert stored == 0


def test_a_folder_kept_by_a_nested_marker_reads_kept_with_no_date(helpers, workspace):
    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "kept")
    (drafts / "sub" / ".corsia-keep").write_text("")
    register(db, drafts / "top.txt", HELPER)
    _night(db, _midday())

    assert _shown(db, drafts / "top.txt") == (True, None)


def test_a_helper_started_again_loses_its_stored_answer_the_next_night(helpers, workspace):
    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "drafts")
    top = drafts / "top.txt"
    register(db, top, HELPER)
    at = _midday()
    _night(db, at)
    assert cached_states(db, [drafts])[drafts] is not None

    assert reactivate_retired_worker(db, HELPER)
    db.commit()
    _night(db, at + DAY)
    assert cached_states(db, [drafts]) == {}
    assert _shown(db, top) == (None, None)


def test_a_registration_during_the_walk_does_not_lose_the_fill(helpers, workspace, monkeypatch):
    from core import file_cleanup_dates as dates

    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "drafts")
    top = drafts / "top.txt"
    register(db, top, HELPER)
    real = dates.entry_facts
    walked_once = []

    def walking(entry):
        facts = real(entry)
        if not walked_once:
            walked_once.append(True)
            register(db, make_file(workspace / ".threads" / STARTER / "working" / "late.md"), STARTER)
        return facts

    monkeypatch.setattr(dates, "entry_facts", walking)
    fill = dates.refresh(db)
    assert fill.result == "ok"
    assert cached_states(db, [drafts])[drafts] is not None


def test_a_takeover_during_the_walk_loses_the_date(helpers, workspace, monkeypatch):
    from core import file_cleanup_dates as dates
    from registry.shared_principals import UI_PRINCIPAL

    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "drafts")
    top = drafts / "top.txt"
    register(db, top, HELPER)
    real = dates.entry_facts
    walked_once = []

    def walking(entry):
        facts = real(entry)
        if not walked_once:
            walked_once.append(True)
            register(db, drafts / "sub" / "result.txt", UI_PRINCIPAL)  # the person takes the folder over
        return facts

    monkeypatch.setattr(dates, "entry_facts", walking)
    fill = dates.refresh(db)
    assert walked_once and fill.result == "ok"
    assert cached_states(db, [drafts]) == {}


def test_a_repository_registered_during_the_walk_loses_the_date(helpers, workspace, monkeypatch):
    from core import file_cleanup_dates as dates
    from infra.project_repo_policy import register_repo_policy

    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "drafts")
    top = drafts / "top.txt"
    register(db, top, HELPER)
    db.execute("INSERT INTO projects(id,name,path,status,created_at,updated_at) "
               "VALUES ('p1','proj','','active','t','t')")
    db.commit()
    real = dates.entry_facts
    walked_once = []

    def walking(entry):
        facts = real(entry)
        if not walked_once:
            walked_once.append(True)
            register_repo_policy("p1", "drafts", drafts, pinned_branch=None,
                                 protect_base_checkout=False, db=db)
            db.commit()
        return facts

    monkeypatch.setattr(dates, "entry_facts", walking)
    fill = dates.refresh(db)
    assert walked_once and fill.result == "ok"
    assert cached_states(db, [drafts]) == {}


def test_a_fill_that_raises_leaves_the_night_ok_and_unretried(helpers, workspace, monkeypatch):
    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "drafts")
    register(db, drafts / "top.txt", HELPER)

    def raiser(*args, **kwargs):
        raise OSError("fill failed")

    monkeypatch.setattr(run, "refresh", raiser)
    at = _midday()
    _night(db, at)

    status, result = state(db, at)
    assert status == "ok" and result["notes_written"] is True
    assert [event["result"] for event in _events(db)] == ["failed"]
    assert not run.needs_worker(db, at + timedelta(hours=1))


def test_a_link_into_a_lasting_agents_folder_gets_no_date(helpers, workspace):
    db = helpers
    settled(db)
    thread(db, "at-work")
    lasting = make_folder(workspace / ".threads" / "at-work" / "working" / "draft")
    link = workspace / ".threads" / HELPER / "scratch" / "link"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(lasting)
    register(db, link / "top.txt", HELPER)
    register(db, lasting / "sub" / "result.txt", "at-work")
    _night(db, _midday())

    assert _shown(db, lasting / "top.txt") == (None, None)


def test_a_threads_name_inside_a_lasting_agents_folder_gets_no_date(helpers, workspace):
    db = helpers
    settled(db)
    thread(db, "at-work")
    page = make_file(workspace / ".threads" / "at-work" / "working" / "copy" / ".threads" / HELPER / "page.md")
    register(db, page, "at-work")
    _night(db, _midday())

    assert _shown(db, page) == (None, None)


def test_a_folder_the_person_took_over_stores_no_answer(helpers, workspace):
    from registry.shared_principals import UI_PRINCIPAL

    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "drafts")
    register(db, drafts / "top.txt", HELPER)
    register(db, drafts / "sub" / "result.txt", UI_PRINCIPAL)
    _night(db, _midday())

    assert _events(db)[0]["stored"] == 0


def test_a_gone_folder_is_not_unread(helpers, workspace):
    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "drafts")
    register(db, drafts / "top.txt", HELPER)
    shutil.rmtree(drafts)
    _night(db, _midday())

    assert _events(db)[0]["unread"] == 0


def test_a_failed_ownership_read_keeps_the_stored_dates(helpers, workspace, monkeypatch):
    from core import file_cleanup_dates as dates
    from registry import keep_areas

    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "drafts")
    top = drafts / "top.txt"
    register(db, top, HELPER)
    _night(db, _midday())
    before = _shown(db, top)
    assert before[1] is not None

    def unreadable(_db):
        raise sqlite3.OperationalError("ownership read failed")

    # Which files the person owns is not known, so no file may be taken for one outside every work area.
    with monkeypatch.context() as broken:
        broken.setattr(keep_areas, "person_owned_paths", unreadable)
        assert dates.refresh(db).result == "failed"
        assert _shown(db, top) == (None, None)
    assert _shown(db, top) == before


def test_a_read_that_fails_after_the_walk_counts_the_folder_once(helpers, workspace, monkeypatch):
    from core import file_cleanup_dates as dates

    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "drafts")
    register(db, drafts / "top.txt", HELPER)

    def raiser(*args, **kwargs):
        raise OSError("read failed")

    monkeypatch.setattr(dates, "repository_held", raiser)
    _night(db, _midday())

    assert _events(db)[0]["unread"] == 1
    assert _shown(db, drafts / "top.txt") == (None, None)


def test_project_inside_entry_is_not_cached(helpers, workspace):
    settled(helpers)
    entry = make_folder(workspace / '.threads' / HELPER / 'scratch' / 'draft')
    project = entry / 'sub' / 'inside'
    project.mkdir()
    (workspace / 'projects').symlink_to(entry / 'sub', target_is_directory=True)
    helpers.execute("INSERT INTO projects(id,name,path,status,created_at,updated_at) VALUES ('p','inside',?,'active','t','t')",
                    (str(workspace / 'projects' / 'inside'),))
    helpers.commit()
    top = entry / 'top.txt'
    register(helpers, top, HELPER)
    assert dates.refresh(helpers).result == 'ok'
    assert cached_states(helpers, [entry]) == {}


def test_only_a_covered_folders_rows_change_and_a_restart_undoes_it_at_once(helpers, workspace):
    """Every other row reads the same before any night, after one, after a restart and after the next."""
    db = helpers
    settled(db)
    scratch = workspace / '.threads' / HELPER / 'scratch'
    loose = make_file(scratch / 'loose.txt')
    folder = make_folder(scratch / 'draft') / 'top.txt'
    lapsing = make_folder(scratch / 'lapsing')
    make_file(lapsing / '.corsia-keep')
    now = datetime.now(timezone.utc)
    # A kept folder shows its date only in its last 14 of 90 days, so its row is read 80 days on.
    rows = {'loose': (loose, now), 'folder': (folder, now), 'lapsing': (lapsing / 'top.txt', now + 80 * DAY)}
    for row, _ in rows.values():
        register(db, row, HELPER)

    def read():
        return {name: pane_keep_fields(db, {str(row): row}, when)[str(row)] for name, (row, when) in rows.items()}

    before = read()
    assert before['folder'] == (None, None)
    assert before['loose'][0] is False and before['loose'][1] is not None
    assert before['lapsing'][0] is True and before['lapsing'][1] is not None

    at = _midday()
    _night(db, at)
    after = read()
    assert after['folder'][0] is False and after['folder'][1] is not None
    assert {**after, 'folder': None} == {**before, 'folder': None}

    assert reactivate_retired_worker(db, HELPER)
    db.commit()
    assert read() == before
    _night(db, at + DAY)
    assert read() == before


def test_a_loose_file_is_never_stored(helpers, workspace):
    settled(helpers)
    loose = make_file(workspace / '.threads' / HELPER / 'scratch' / 'loose.txt')
    register(helpers, loose, HELPER)
    assert dates.refresh(helpers) == dates.DatesFill('ok', 0, 0)
    assert cached_states(helpers, [loose]) == {}


@pytest.mark.parametrize('replace', [False, True], ids=['removed', 'replaced'])
def test_entry_gone_after_walk_is_not_cached(helpers, workspace, monkeypatch, replace):
    settled(helpers)
    entry = make_folder(workspace / '.threads' / HELPER / 'scratch' / 'draft')
    top = entry / 'top.txt'
    register(helpers, top, HELPER)
    walk = dates.entry_facts

    def remove_after_walk(path):
        facts = walk(path)
        shutil.rmtree(entry)
        if replace:
            make_folder(entry)
        return facts

    monkeypatch.setattr(dates, 'entry_facts', remove_after_walk)
    assert dates.refresh(helpers).result == 'ok'
    assert cached_states(helpers, [entry]) == {}


def test_a_keep_newer_than_the_stored_answer_wins_for_every_row(helpers, workspace):
    settled(helpers)
    entry = make_folder(workspace / '.threads' / HELPER / 'scratch' / 'draft')
    top, other = entry / 'top.txt', make_file(entry / 'other.txt')
    register(helpers, top, HELPER)
    assert dates.refresh(helpers).result == 'ok'
    (entry / '.corsia-keep').write_text('')
    now = datetime.now(timezone.utc)
    for rows in ([top, other], [other, top]):  # only ``top`` has a stored answer
        shown = pane_keep_fields(helpers, {str(row): row for row in rows}, now)
        assert shown == {str(top): (True, None), str(other): (True, None)}


@pytest.mark.parametrize('added', [True, False], ids=['added', 'removed'])
def test_registrations_are_read_again_after_the_walk(helpers, workspace, monkeypatch, added):
    settled(helpers)
    entry = make_folder(workspace / '.threads' / HELPER / 'scratch' / 'draft')
    top, sibling = entry / 'top.txt', entry / 'sub' / 'result.txt'
    register(helpers, top, HELPER)
    walk = dates.entry_facts

    def change_after_walk(path):
        facts = walk(path)
        if added:
            register(helpers, sibling, HELPER)
        else:
            helpers.execute('DELETE FROM artifact_registrations WHERE parent_thread_id=?', (HELPER,))
            helpers.commit()
        return facts

    monkeypatch.setattr(dates, 'entry_facts', change_after_walk)
    assert dates.refresh(helpers) == dates.DatesFill('ok', int(added), 0)
    if added:
        assert _shown(helpers, sibling) == _shown(helpers, top)
        assert _shown(helpers, top)[1] is not None
    else:
        assert cached_states(helpers, [entry]) == {}


def test_a_fill_that_loses_the_race_still_drops_a_date_it_knows_is_wrong(helpers, workspace, monkeypatch):
    settled(helpers)
    scratch = workspace / '.threads' / HELPER / 'scratch'
    held, leaving = make_folder(scratch / 'held') / 'top.txt', make_folder(scratch / 'leaving') / 'top.txt'
    register(helpers, held, HELPER)
    register(helpers, leaving, HELPER)
    assert dates.refresh(helpers).stored == 2
    before = _shown(helpers, leaving)
    (held.parent / 'sub' / '.git').mkdir()
    write = dates.write_transaction

    def after_another_registration(db, *, scope):
        register(db, make_file(workspace / '.threads' / STARTER / 'working' / 'late.md'), STARTER)
        return write(db, scope=scope)

    monkeypatch.setattr(dates, 'write_transaction', after_another_registration)
    assert dates.refresh(helpers).result == 'changed_meanwhile'
    assert _shown(helpers, held) == (None, None)
    assert _shown(helpers, leaving) == before and before[1] is not None


@pytest.mark.parametrize('listing', [1, 2])
def test_a_work_folder_that_cannot_be_listed_is_counted(helpers, workspace, monkeypatch, listing):
    from core import file_cleanup_judge as judge

    settled(helpers)
    entry = make_folder(workspace / '.threads' / HELPER / 'scratch' / 'draft')
    top = entry / 'top.txt'
    register(helpers, top, HELPER)
    real, opened = judge.open_folder, []

    def refuse(folder):
        if folder.path == entry.parent:
            opened.append(folder)
            if len(opened) == listing:
                raise PermissionError('refused')
        return real(folder)

    monkeypatch.setattr(judge, 'open_folder', refuse)
    assert dates.refresh(helpers) == dates.DatesFill('ok', 0, 1)
    assert len(opened) == 2
    assert _shown(helpers, top) == (None, None)


def test_registration_query_only_reads_covered_folders(helpers, workspace):
    settled(helpers)
    entry = make_folder(workspace / '.threads' / HELPER / 'scratch' / 'draft')
    top = entry / 'top.txt'
    register(helpers, top, HELPER)
    outside = make_file(workspace / 'outside.txt')
    register(helpers, outside, STARTER)
    statements = []
    helpers.set_trace_callback(statements.append)
    paths = [row[0] for row in dates._registrations(helpers, {entry.parent})]
    helpers.set_trace_callback(None)
    assert str(top) in paths
    assert str(outside) not in paths
    query = next(sql for sql in statements if 'r.surfacing=' in sql and 'artifact_registrations' in sql)
    plan = ' '.join(row[3] for row in helpers.execute('EXPLAIN QUERY PLAN ' + query))
    assert 'SEARCH i USING INDEX idx_artifact_identities_keep_path (path>? AND path<?)' in plan


def _rows(db, rows, now=None):
    """What the Files list gives for several rows opened together, in this order."""
    shown = pane_keep_fields(db, {str(row): row for row in rows}, now or datetime.now(timezone.utc))
    return [shown[str(row)] for row in rows]


def _unfilled(db, rows, now=None):
    """The same read on an install where no night has stored anything."""
    db.execute('SAVEPOINT unfilled')
    try:
        db.execute('DELETE FROM file_keep_entry_facts')
        return _rows(db, rows, now)
    finally:
        db.execute('ROLLBACK TO unfilled')
        db.execute('RELEASE unfilled')


@pytest.mark.parametrize('change', ['added', 'renewed', 'removed', 'above removed', 'lapsed'])
def test_a_keep_the_list_can_see_reads_as_if_nothing_were_stored(helpers, workspace, change):
    settled(helpers)
    entry = make_folder(workspace / '.threads' / HELPER / 'scratch' / 'draft')
    rows = [entry / 'top.txt', entry / 'sub' / 'result.txt']
    marker = (entry.parent if change == 'above removed' else entry) / '.corsia-keep'
    register(helpers, rows[0], HELPER)  # The other row had no registration on the night.
    if change != 'added':
        make_file(marker)
    assert dates.refresh(helpers).result == 'ok'
    now = datetime.now(timezone.utc)
    if change == 'added':
        make_file(marker)
    elif change == 'renewed':
        later = (now + 11 * DAY).timestamp()
        os.utime(marker, (later, later))
        now += 80 * DAY
    elif change == 'lapsed':
        now += 91 * DAY
    else:
        marker.unlink()
    for order in (rows, rows[::-1], rows[:1], rows[1:]):
        assert _rows(helpers, order, now) == _unfilled(helpers, order, now)


def test_every_row_of_a_folder_reads_the_same_alone_or_together(helpers, workspace):
    settled(helpers)
    entry = make_folder(workspace / '.threads' / HELPER / 'scratch' / 'draft')
    registered, other = entry / 'top.txt', entry / 'sub' / 'result.txt'
    register(helpers, registered, HELPER)
    assert dates.refresh(helpers).stored == 1
    together = _rows(helpers, [registered, other])
    assert together[0] == together[1] and together[0][1] is not None
    assert _rows(helpers, [registered]) == _rows(helpers, [other]) == together[:1]


def _leaves_after(item):
    """The date of an entry whose newest change is this item's own."""
    return (datetime.fromtimestamp(entry_estimate(item).newest, timezone.utc) + 7 * DAY).isoformat()


def test_a_date_counts_from_the_later_of_the_nights_walk_and_the_folder_now(helpers, workspace):
    settled(helpers)
    entry = make_folder(workspace / '.threads' / HELPER / 'scratch' / 'draft')
    row, deep = entry / 'top.txt', entry / 'sub' / 'result.txt'
    register(helpers, row, HELPER)
    deep.write_text('the newest change, which the list cannot see')
    assert dates.refresh(helpers).stored == 1
    assert _shown(helpers, row) == (False, _leaves_after(deep))
    make_file(entry / 'added.txt').unlink()  # Changes the folder itself and nothing the row names.
    assert _shown(helpers, row) == (False, _leaves_after(entry))
    assert _leaves_after(entry) > _leaves_after(deep)


def test_a_nested_keep_stands_when_the_folder_itself_was_the_newest_change(helpers, workspace):
    settled(helpers)
    entry = make_folder(workspace / '.threads' / HELPER / 'scratch' / 'draft')
    make_file(entry / 'sub' / '.corsia-keep')
    register(helpers, entry / 'top.txt', HELPER)
    make_file(entry / 'added.txt').unlink()
    assert dates.refresh(helpers).stored == 1
    assert _shown(helpers, entry / 'top.txt') == (True, None)


@pytest.mark.parametrize('nested_keep', [True, False], ids=['kept', 'unkept'])
@pytest.mark.parametrize('kind', ['file', 'link', 'folder'])
def test_a_folder_replaced_after_the_night_does_not_keep_its_answer(helpers, workspace, nested_keep, kind):
    settled(helpers)
    entry = make_folder(workspace / '.threads' / HELPER / 'scratch' / 'draft')
    if nested_keep:
        make_file(entry / 'sub' / '.corsia-keep')
    register(helpers, entry, HELPER)
    assert dates.refresh(helpers).stored == 1
    assert _shown(helpers, entry)[0] is nested_keep
    shutil.rmtree(entry)
    if kind == 'file':
        make_file(entry)
    elif kind == 'link':
        entry.symlink_to(make_folder(workspace / 'elsewhere'), target_is_directory=True)
    else:
        make_folder(entry)
    if kind == 'folder' and not nested_keep:
        assert _shown(helpers, entry) == (False, _leaves_after(entry))
    else:
        assert _rows(helpers, [entry]) == _unfilled(helpers, [entry])


@pytest.mark.parametrize('moment', ['before the walk', 'after the walk'])
def test_a_folder_that_becomes_a_file_during_the_fill_is_not_stored(helpers, workspace, monkeypatch, moment):
    settled(helpers)
    entry = make_folder(workspace / '.threads' / HELPER / 'scratch' / 'draft')
    register(helpers, entry, HELPER)
    at = (datetime.now(timezone.utc) + 2 * DAY).timestamp()
    os.utime(entry, (at, at))
    walk = dates.entry_facts

    def replace(path):
        facts = walk(path) if moment == 'after the walk' else None
        shutil.rmtree(path)
        make_file(path)
        os.utime(path, (at, at))  # The change time alone can't tell the two apart.
        return facts or walk(path)

    monkeypatch.setattr(dates, 'entry_facts', replace)
    assert dates.refresh(helpers) == dates.DatesFill('ok', 0, 0)
    assert _rows(helpers, [entry]) == _unfilled(helpers, [entry])


def test_only_a_folder_the_list_cannot_judge_is_stored(helpers, workspace):
    settled(helpers)
    scratch = workspace / '.threads' / HELPER / 'scratch'
    unkept, nested, marked = (make_folder(scratch / name) for name in ('unkept', 'nested', 'marked'))
    make_file(nested / 'sub' / '.corsia-keep')
    for marker in (marked / '.corsia-keep', marked / 'sub' / '.corsia-keep'):
        make_file(marker)
    for folder in (unkept, nested, marked):
        register(helpers, folder / 'top.txt', HELPER)
    assert dates.refresh(helpers).stored == 2
    assert set(cached_states(helpers, [unkept, nested, marked])) == {unkept, nested}
