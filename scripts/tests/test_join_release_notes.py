"""Tests for scripts/join_release_notes.py."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from join_release_notes import main, note_bullets  # noqa: E402

CHANGELOG = """# Changelog

Intro.

## Unreleased

_How to add a note._

- A chat keeps its title.
- Files open faster.
  They used to wait.
- The list scrolls.

## v1.2.0 — Older

### Highlights

- An old line.
"""


def _repo(root: Path, notes: dict[str, str], changelog: str = CHANGELOG) -> Path:
    (root / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    (root / "changelog.d").mkdir()
    for name, text in notes.items():
        (root / "changelog.d" / name).write_text(text, encoding="utf-8")
    return root


def test_notes_land_in_alphabetical_place_and_their_files_go(tmp_path, capsys):
    repo = _repo(tmp_path, {
        "zoom.md": "- Zoom works on the timeline.\n",
        "export.md": "- Exports finish.\n- A backup is smaller.\n",
        "folders.md": "- Folders sort by name.\n",
    })

    assert main(repo) == 0

    expected = CHANGELOG.replace(
        "- A chat keeps its title.\n- Files open faster.\n  They used to wait.\n- The list scrolls.\n",
        "- A backup is smaller.\n- A chat keeps its title.\n- Exports finish.\n"
        "- Files open faster.\n  They used to wait.\n- Folders sort by name.\n- The list scrolls.\n"
        "- Zoom works on the timeline.\n",
    )
    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == expected
    assert list((repo / "changelog.d").iterdir()) == []
    printed = capsys.readouterr()
    assert printed.out == "changelog.d/export.md\nchangelog.d/folders.md\nchangelog.d/zoom.md\n"
    assert "Joined 4 release notes from 3 files" in printed.err


def test_a_list_that_is_out_of_order_comes_out_sorted(tmp_path):
    jumbled = CHANGELOG.replace(
        "- A chat keeps its title.\n", "- A chat keeps its title.\n- When an agent stops, it says so.\n- An agent rests.\n"
    )
    repo = _repo(tmp_path, {"search.md": "- Searching is faster.\n"}, jumbled)

    assert main(repo) == 0

    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == CHANGELOG.replace(
        "- A chat keeps its title.\n- Files open faster.\n  They used to wait.\n- The list scrolls.\n",
        "- A chat keeps its title.\n- An agent rests.\n- Files open faster.\n  They used to wait.\n"
        "- Searching is faster.\n- The list scrolls.\n- When an agent stops, it says so.\n",
    )


@pytest.mark.parametrize("ending", ["\n## v1.2.0 — Older\n", ""])
def test_the_first_note_after_a_release_goes_below_the_instruction(tmp_path, ending):
    empty = "# Changelog\n\n## Unreleased\n\n_How to add a note._\n"
    repo = _repo(tmp_path, {"zoom.md": "- Zoom works.\n"}, empty + ending)

    assert main(repo) == 0

    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == empty + "\n- Zoom works.\n" + ending


@pytest.mark.parametrize(
    ("text", "bullets"),
    [
        ("- One.\n\n- Two\n  wraps.\n", ["- One.", "- Two wraps."]),
        ("No dash,\nstill one note.", ["- No dash, still one note."]),
        ("- \n\n", []),
    ],
)
def test_a_note_file_reads_as_one_line_per_note(text, bullets):
    assert note_bullets(text) == bullets


@pytest.mark.parametrize("bad", [{"empty.md": "\n"}, {"note.txt": "- A note.\n"}])
def test_a_file_that_cannot_be_joined_stops_before_anything_is_written(tmp_path, capsys, bad):
    repo = _repo(tmp_path, {"a-good-one.md": "- Good.\n", **bad})

    assert main(repo) == 1

    assert f"changelog.d/{next(iter(bad))}" in capsys.readouterr().err
    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == CHANGELOG
    assert len(list((repo / "changelog.d").iterdir())) == 2


def test_a_changelog_with_no_unreleased_heading_keeps_the_note_files(tmp_path, capsys):
    repo = _repo(tmp_path, {"zoom.md": "- Zoom works.\n"}, "# Changelog\n\n## v1.2.0 — Older\n")

    assert main(repo) == 1

    assert "Unreleased" in capsys.readouterr().err
    assert (repo / "changelog.d" / "zoom.md").exists()


def test_no_note_files_changes_nothing(tmp_path, capsys):
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")

    assert main(tmp_path) == 0

    printed = capsys.readouterr()
    assert printed.out == ""
    assert "No release notes to join" in printed.err
    assert (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8") == CHANGELOG


def test_two_changes_that_each_add_a_note_merge_without_a_clash(tmp_path):
    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args],
            cwd=tmp_path, check=True, capture_output=True,
        )

    git("init", "-b", "main")
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "base")
    for name in ("one", "two"):
        git("checkout", "-b", name, "main")
        (tmp_path / "changelog.d").mkdir(exist_ok=True)
        (tmp_path / "changelog.d" / f"{name}.md").write_text(f"- Change {name}.\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-m", name)
    git("checkout", "main")
    git("merge", "--no-ff", "one", "-m", "merge one")
    git("merge", "--no-ff", "two", "-m", "merge two")

    assert main(tmp_path) == 0
    joined = (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "- Change one.\n- Change two.\n" in joined
