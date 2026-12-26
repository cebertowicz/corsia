"""Which spellings name one file is the volume's call, never the text's.

A default Mac volume takes names that differ in capitals, or in how an accent is
composed, for one file; another volume keeps them apart. Each case asks the volume
it runs on and checks the outcome that follows, so the same test holds on both.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
import unicodedata

import pytest

from core import file_cleanup as cleanup, file_cleanup_remove as remover
from registry.keep_removals import removed_for_thread
from registry.keep_store import write_keep
from registry.path_spelling import Respelling
from registry.shared_principals import UI_PRINCIPAL
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, SOON, STARTED, WHEN, agent, db, just_before, make_file, make_folder, register, removals, state_of,
    workspace,
)

COMPOSED = unicodedata.normalize("NFC", "Résumé.md")
SPELLINGS = {"capitals": str.lower, "accents": lambda name: unicodedata.normalize("NFD", name)}
HOW = ["Keep", "person's registration", "durable registration"]


def _one_file(first: Path, second: Path) -> bool:
    """The volume's answer, asked while both names can still be looked up."""
    return first.exists() and second.exists() and first.samefile(second)


def _protect(db, how: str, path: Path) -> None:  # noqa: F811
    if how == "Keep":
        write_keep(path, kind="shown", by_id=None, source="review", db=db, at=SOON.isoformat())
    elif how == "person's registration":
        register(db, path, UI_PRINCIPAL)
    else:
        register(db, path, retention="durable")


@pytest.fixture
def unreadable(monkeypatch):
    """Make ``os.lstat`` fail for the paths added to the returned set."""
    paths: set[str] = set()
    real = os.lstat

    def lstat(path, *args, **kwargs):
        if str(path) in paths:
            raise OSError(errno.EIO, "unreadable")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    return paths


@pytest.mark.parametrize("spelling", SPELLINGS)
@pytest.mark.parametrize("how", HOW)
def test_a_mark_in_another_spelling_keeps_the_file_it_names(db, agent, spelling, how):  # noqa: F811
    target = make_file(agent / COMPOSED)  # A loose entry, where registrations count.
    other = agent / SPELLINGS[spelling](COMPOSED)
    one_file = _one_file(target, other)
    _protect(db, how, other)

    cleanup.run_cleanup(db, now=SOON)

    assert target.exists() is one_file


@pytest.mark.parametrize("how", HOW)
def test_a_mark_in_another_spelling_made_after_the_move_returns_the_file(db, agent, monkeypatch, how):  # noqa: F811
    """The moved file's own name is gone from its folder, so the names are compared where it is held."""
    target = make_file(agent / COMPOSED)
    other = agent / COMPOSED.lower()
    one_file = _one_file(target, other)
    just_before(monkeypatch, remover, "_record", lambda: _protect(db, how, other))

    report = cleanup.run_cleanup(db, now=SOON)

    assert target.exists() is one_file and report.put_back == ([target] if one_file else [])


@pytest.mark.parametrize("where", ["the working folder", "the entry", "a file inside", "through another spelling"])
def test_a_persons_path_in_another_spelling_protects_the_entry(db, agent, where):  # noqa: F811
    entry = agent / "working" / "Book"
    page = make_file(entry / "Part" / "Page.md")
    owned, original = {
        "the working folder": (agent / "WORKING", agent / "working"),
        "the entry": (agent / "working" / "book", entry),
        "a file inside": (entry / "part" / "page.md", page),
        "through another spelling": (agent / "working" / "book" / "part" / "page.md", page),
    }[where]
    one_file = _one_file(owned, original)
    register(db, owned, UI_PRINCIPAL)

    cleanup.run_cleanup(db, now=WHEN)

    # A path written inside the entry's own name protects it as text on every volume.
    assert page.exists() is (one_file or where == "a file inside")


@pytest.mark.parametrize("reserved", ["uploads", "context", "skills"])
def test_a_platform_folder_spelled_otherwise_is_no_entry_where_it_is_the_same(db, agent, reserved):  # noqa: F811
    holder = make_folder(agent / reserved.upper())
    one_folder = _one_file(holder, agent / reserved)

    report = cleanup.run_cleanup(db, now=WHEN)

    assert holder.exists() is one_folder and (holder in report.removed) is not one_folder


def test_a_repository_registered_in_another_spelling_keeps_the_entry(db, workspace, agent):  # noqa: F811
    entry = make_folder(agent / "working" / "Code")
    other = agent / "working" / "code"
    one_folder = _one_file(entry, other)
    repo = workspace / "repo"
    make_file(repo / ".git" / "worktrees" / "copy" / "gitdir", str(other / ".git"))
    (workspace / "projects" / "example").mkdir(parents=True)
    db.execute("INSERT INTO projects(id,name,path,status,created_at,updated_at) "
               "VALUES ('p','example',?,'active','t','t')", (str(workspace / "projects" / "example"),))
    db.execute("INSERT INTO project_repo_policies(project_id,repo_name,repo_path) VALUES ('p','repo',?)", (str(repo),))
    db.commit()

    cleanup.run_cleanup(db, now=WHEN)

    assert entry.exists() is one_folder


@pytest.mark.parametrize("how", HOW)
def test_a_mark_whose_file_cannot_be_read_keeps_what_it_could_be(db, agent, unreadable, how):  # noqa: F811
    target = make_file(agent / "Report.txt")
    other = agent / "report.txt"
    _protect(db, how, other)
    unreadable.add(str(other))

    report = cleanup.run_cleanup(db, now=SOON)

    assert target.exists() and report.removed == []


def test_a_similar_name_is_another_file(db, agent):  # noqa: F811
    target = make_file(agent / COMPOSED)
    _protect(db, "Keep", make_file(agent / "Resume.md"))
    register(db, agent / f"{COMPOSED}.bak", UI_PRINCIPAL)

    assert cleanup.run_cleanup(db, now=SOON).removed == [target]


def test_a_removed_folder_takes_what_was_registered_in_any_spelling(db, agent):  # noqa: F811
    book = agent / "working" / "Book"
    chapter = make_file(book / "Part" / "Chapter.txt")
    spelled = {book: agent / "working" / "book", chapter: agent / "working" / "BOOK" / "part" / "chapter.txt"}
    one_file = all(_one_file(path, other) for path, other in spelled.items())
    others = [register(db, other) for other in spelled.values()]
    exact = register(db, chapter)

    report = cleanup.run_cleanup(db, now=SOON)

    assert report.removed == [book] and removals(db) == [str(book)] and state_of(db, exact) == "tombstone"
    assert {state_of(db, other) for other in others} == ({"tombstone"} if one_file else {"active"})
    assert [row["path"] for row in removed_for_thread(db, AGENT, STARTED)] == [str(book)]


def test_respelling_changes_only_what_the_volume_says_is_the_same(tmp_path):
    entry = make_folder(tmp_path / "Entry")
    respell = Respelling([entry])
    one_folder = _one_file(entry, tmp_path / "entry")

    assert respell(entry / "SUB" / "x") == entry / "SUB" / "x"  # Below the entry the text is left alone.
    assert respell(tmp_path / "entry" / "x") == (entry if one_folder else tmp_path / "entry") / "x"
    assert respell(tmp_path / "Entry2") == tmp_path / "Entry2"
