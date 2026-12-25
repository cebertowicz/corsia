"""Which entries a document's paths point to: every way a path is written, and what is no path.

Approved file keep and cleanup design, project owner's decision 2026-12-21.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.file_cleanup_judge import Entry, WorkFolder
from core.file_cleanup_pointers import Pointers, comparable

LONG = "1a2b3c4d-1111-4222-8333-444455556666"
SHORT = "9f8e7d6c"
WORKSPACE = Path("/home/someone/Work")
PROJECT = WORKSPACE / "projects" / "garden"

#: What each work area holds, by the scope and the parts below it.
_HELD = {
    (PROJECT, (".threads", LONG)): ("notes.md", "tools", "state"),
    (PROJECT, (".threads", LONG, "scratch")): ("plan", "plan.md", "run-1", "run-2", "Été chart.png", ".hidden"),
    (PROJECT, (".threads", LONG, "working")): ("draft.txt",),
    (PROJECT, (".threads", SHORT, "scratch")): ("other",),
    (PROJECT, ("working",)): ("table.csv",),
    (WORKSPACE, (".threads", "helper", "scratch")): ("list.md",),
    (WORKSPACE, ("working",)): ("top.csv",),
}
_ENTRIES = [Entry(WorkFolder(scope, parts, parts[1] if len(parts) > 1 else None), name, 0.0)
            for (scope, parts), names in _HELD.items() for name in names]


def found(text: str, *, scope: Path = PROJECT, agent: str | None = None) -> set[str]:
    paths = Pointers(WORKSPACE, [WORKSPACE, PROJECT], _ENTRIES).in_text(comparable(text), scope=scope, agent=agent)
    return {str(path.relative_to(WORKSPACE)).replace("projects/garden/", "").replace(LONG, "L") for path in paths}


@pytest.mark.parametrize("before", [
    "", "./", "projects/garden/", f"{PROJECT}/", "~/Work/projects/garden/", "/Users/another/Work/projects/garden/",
])
@pytest.mark.parametrize("written", [LONG, LONG[:8], LONG.upper()])
def test_a_path_counts_from_every_root_and_with_either_id(before, written):
    assert found(f"See `{before}.threads/{written}/scratch/plan.md`.") == {".threads/L/scratch/plan.md"}


def test_a_full_id_finds_a_folder_named_by_its_first_eight_characters():
    assert found(f".threads/{SHORT}-1111-4222-8333-444455556666/scratch/other") == {f".threads/{SHORT}/scratch/other"}


def test_fewer_than_eight_characters_are_no_id():
    assert found(f".threads/{LONG[:7]}/scratch/plan.md") == set()


@pytest.mark.parametrize("after, entry", [
    ("scratch/plan/deep/result.json", "scratch/plan"), ("scratch/plan/", "scratch/plan"),
    ("scratch/plan.", "scratch/plan"), ("scratch/plan, then", "scratch/plan"), ("scratch/plan.md:12", "scratch/plan.md"),
    ("scratch/%C3%89t%C3%A9%20chart.png)", "scratch/Été chart.png"),
    ("scratch/E\u0301te\u0301\\ chart.png", "scratch/Été chart.png"), ("scratch/.hidden", "scratch/.hidden"),
    ("working/draft.txt", "working/draft.txt"), ("tools/bin/run.py", "tools"), ("notes.md", "notes.md"),
])
def test_a_path_at_or_inside_an_entry_names_that_entry(after, entry):
    assert found(f"[x](.threads/{LONG}/{after}") == {f".threads/L/{entry}"}


@pytest.mark.parametrize("after", [
    "scratch/plans", "scratch/plan-b", "scratch/plan.txt", "scratch/gone.md", "scratchpad/plan", "scratch-old/plan",
    "scratch/<topic>/", "scratch/<topic>", "scratch/…", "scratch/...", "scratch/$NAME/x", "tools-old/x", "", "context/x.md",
])
def test_a_path_to_something_else_names_nothing(after):
    assert found(f"`.threads/{LONG}/{after}`") == set()


def test_a_placeholder_id_names_nothing():
    assert found("`.threads/<id>/scratch/` and `.threads/$ID/scratch/plan.md`") == set()


@pytest.mark.parametrize("written", [
    "scratch", "scratch/", "scratch/`", "scratch)", "scratch.", "scratch/. Then", "scratch/*", "scratch, and", "scratch\n",
    "scratch/\\nmore", "scratch/</code>", "scratch: kept",
])
def test_a_bare_work_folder_names_each_entry_in_it(written):
    names = {f".threads/L/scratch/{name}" for name in _HELD[PROJECT, (".threads", LONG, "scratch")]}
    assert found(f".threads/{LONG}/{written}") == names


def test_a_pattern_names_what_it_matches():
    runs = {".threads/L/scratch/run-1", ".threads/L/scratch/run-2"}
    assert found(f".threads/{LONG}/scratch/run-*") == runs == found(f".threads/{LONG}/scratch/run-{{1,2}}/log.txt")


def test_shared_working_folders():
    assert found(f"{PROJECT}/working/table.csv") == {"working/table.csv"}
    assert found("projects/garden/working/", scope=WORKSPACE) == {"working/table.csv"}
    assert found("`working/table.csv` and `working/top.csv`") == {"working/table.csv", "working/top.csv"}
    assert found(f"{WORKSPACE}/working") == {"working/top.csv"}
    assert found("Put drafts in working/ and in `working/<name>`.") == set()


def test_an_agents_own_file_names_things_in_its_own_folder():
    own = "Run tools/build.sh, read `state` and notes.md, keep scratch/run-1 and working/draft.txt."
    assert found(own, agent=LONG) == {f".threads/L/{name}" for name in (
        "tools", "state", "notes.md", "scratch/run-1", "working/draft.txt")}
    assert found(own) == set()
    assert found("Say what state the tools are in; a/scratch/run-1 and $DIR/tools/x are elsewhere.", agent=LONG) == set()
    assert len(found("Everything goes in `scratch/`.", agent=LONG)) == 6


def test_only_paths_that_start_before_the_given_place_count():
    text = comparable(f".threads/{LONG}/scratch/run-1 .threads/{LONG}/scratch/run-2")
    paths = Pointers(WORKSPACE, [PROJECT], _ENTRIES).in_text(text, scope=PROJECT, until=20)
    assert [path.name for path in paths] == ["run-1"]
