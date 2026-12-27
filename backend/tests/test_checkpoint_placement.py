"""The checkpoint placement pass: fork review, marks, and the placement worker."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import threading
from pathlib import Path

import pytest

from tests.test_continuity_staging import (
    _capture_install,
    _connect,
    _db,
    _running,
    _seed_thread,
    _tool_db,
)
from tests.v041_database import fresh_database, upgraded_v041


def _lesson(text: str, refs: list[dict] | None = None) -> dict:
    return {"statement": text, "source_refs": refs if refs is not None else [
        {"kind": "user", "reference": "said so in chat"},
    ]}


def _add(db, field: str, body: dict, thread_id: str = "thread-1") -> int:
    from infra.continuity_store import add_entry

    entry_id = add_entry(
        db, thread_id=thread_id, history_epoch=0, field=field, body=body,
    )
    db.commit()
    return entry_id


def _place_queued(db, params: dict):
    """Place an entry in-turn through the worker's queue: checked, then written, as the tool does."""
    from tools.continuity import _live_operation
    from tools.continuity_place import check_queued

    return _live_operation(db, "thread-1", "place", params, check_queued(db, "thread-1", 0, params))


@pytest.mark.parametrize("verdict", ["proposed", "trial", "written"])
def test_a_queued_place_without_its_check_is_refused_at_once(verdict) -> None:
    from tools.continuity import _live_operation

    db = _db()
    _seed_thread(db)
    entry = _add(db, "decisions", {**_lesson("one"), "rationale": "r"})
    before = tuple(_mark(db, entry))
    params = {"operation": "place", "entry_id": entry, "verdict": verdict, "placement": _raw()}
    with pytest.raises(ValueError, match="run check_queued before the write transaction"):
        _live_operation(db, "thread-1", "place", params)
    assert tuple(_mark(db, entry)) == before


def _mark(db, entry_id: int, thread_id: str = "thread-1"):
    return db.execute(
        "SELECT state,revision,placement_state,placement_revision,placement_detail "
        "FROM continuity_entries WHERE thread_id=? AND entry_id=?",
        (thread_id, entry_id),
    ).fetchone()


# -- schema --------------------------------------------------------------------


@pytest.mark.parametrize("build", [fresh_database, upgraded_v041])
def test_staged_edits_admit_a_review_and_placement_marks_are_checked(build) -> None:
    db = build()
    db.execute("PRAGMA foreign_keys=OFF")
    db.execute(
        "INSERT INTO checkpoint_staged_edits (checkpoint_id,edit_order,operation,"
        "entry_id,field) VALUES ('cp',1,'review',3,'decisions')"
    )
    entry = (
        "INSERT INTO continuity_entries (thread_id,history_epoch,entry_id,field,body,"
        "created_at,updated_at,placement_state,placement_revision,placement_detail) "
        "VALUES ('t',0,?,'facts','{}','t','t',?,1,'where it went')"
    )
    db.execute(entry, (1, "written"))
    with pytest.raises(sqlite3.IntegrityError, match="placement_state"):
        db.execute(entry, (2, "bogus"))
    db.close()


# -- fork review ---------------------------------------------------------------


def _review_setup(tmp_path, monkeypatch):
    path = tmp_path / "review.db"
    db = _db(str(path))
    _seed_thread(db)
    lesson = _add(db, "decisions", {**_lesson("prefer small commits"), "rationale": "r"})
    fact = _add(db, "facts", _lesson("a plain fact"))
    _running(db)
    db.commit()
    monkeypatch.setattr("infra.config.WORKSPACE", tmp_path)
    return path, db, lesson, fact


def test_review_block_asks_the_fork_where_unmarked_lessons_go(
    tmp_path, monkeypatch
) -> None:
    from core.placement_decide import GUIDE
    from core.placement_review import review_block

    _, db, lesson, fact = _review_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "core.placement_answer.history", lambda db, thread_id, entry: [],
    )
    block = review_block("cp-1", "thread-1", 8_000, db=db)
    assert block is not None
    assert GUIDE in block
    where = json.loads(block.split("Where it can go:\n", 1)[1].split("\n\nEntries:", 1)[0])
    assert set(where) == {"thread", "destinations"}
    offered = json.loads(block.split("Entries:\n", 1)[1])
    assert [item["entry_id"] for item in offered] == [lesson, fact]
    assert [item["kind"] for item in offered] == ["lesson", "work_state"]
    assert offered[0]["earlier_history"] == []
    assert "earlier_history" not in offered[1]


def test_review_block_skips_child_threads(tmp_path, monkeypatch) -> None:
    from core.placement_review import review_block

    _, db, _, _ = _review_setup(tmp_path, monkeypatch)
    _seed_thread(db, "parent")
    db.execute("UPDATE threads SET spawned_by='parent' WHERE id='thread-1'")
    assert review_block("cp-1", "thread-1", 8_000, db=db) is None


def test_staged_verdicts_publish_marks_only_when_the_checkpoint_installs(
    tmp_path, monkeypatch
) -> None:
    from infra.continuity_store import add_entry

    path, db, lesson, fact = _review_setup(tmp_path, monkeypatch)
    already = add_entry(
        db, thread_id="thread-1", history_epoch=0, field="known_failures",
        body={"result": "x", "evidence": "y", "source_refs": []},
    )
    db.commit()
    # A new checkpoint so the frozen view includes the third lesson.
    db.execute("DELETE FROM checkpoints")
    db.commit()
    _running(db)
    db.commit()
    db.close()
    continuity = _tool_db(path, monkeypatch)

    bare_select = continuity._run(
        "thread-1", "review", {"entry_id": lesson, "verdict": "select"}, "cp-1",
    )
    bad_answer = continuity._run(
        "thread-1", "review",
        {"entry_id": lesson, "verdict": "select", "placement": _raw(q1="galaxy")},
        "cp-1",
    )
    selected = continuity._run(
        "thread-1", "review",
        {"entry_id": lesson, "verdict": "select", "placement": _raw(q1="agent")},
        "cp-1",
    )
    kept_lesson = continuity._run(
        "thread-1", "review",
        {"entry_id": already, "verdict": "reaffirm", "reason": "still matters"},
        "cp-1",
    )
    no_reason = continuity._run(
        "thread-1", "review", {"entry_id": fact, "verdict": "reaffirm"}, "cp-1",
    )
    stray = continuity._run(
        "thread-1", "review",
        {"entry_id": fact, "verdict": "reaffirm", "reason": "still true",
         "placement": _raw()},
        "cp-1",
    )
    twice = continuity._run(
        "thread-1", "review", {"entry_id": lesson, "verdict": "reaffirm"}, "cp-1",
    )
    bare_already = continuity._run(
        "thread-1", "review",
        {"entry_id": already, "verdict": "already", "destination": "context/X.md"},
        "cp-1",
    )
    (tmp_path / "context").mkdir()
    (tmp_path / "context" / "X.md").write_text("# X\n\n- Keep commits small.\n")
    unsaid = continuity._run(
        "thread-1", "review",
        {"entry_id": already, "verdict": "already", "destination": "context/X.md",
         "quote": "Run every test first."},
        "cp-1",
    )
    done = continuity._run(
        "thread-1", "review",
        {"entry_id": already, "verdict": "already", "destination": "context/X.md",
         "quote": "- Keep commits small."},
        "cp-1",
    )
    live = continuity._run("thread-1", "review", {"entry_id": lesson, "verdict": "select"})

    assert bare_select == "Error: verdict select requires placement"
    assert bad_answer == "Error: q1 or q2 is outside the table"
    assert selected == f"Staged entry {lesson} verdict select."
    assert kept_lesson.startswith("Error: a lesson is never kept in continuity")
    assert no_reason.startswith("Error: verdict reaffirm requires reason")
    assert stray == "Error: placement and room go only with verdict select"
    assert "already has a staged edit" in twice
    assert bare_already == "Error: verdict already requires destination and quote"
    assert unsaid.startswith("Error: context/X.md does not contain the quoted line")
    assert done == f"Staged entry {already} verdict already."
    assert live == "Error: review runs only inside a checkpoint"

    db = _connect(str(path))
    assert _mark(db, lesson)["placement_state"] is None  # nothing before install
    _capture_install(db)
    db.commit()
    marked = _mark(db, lesson)
    assert (marked["placement_state"], marked["placement_revision"]) == (
        "selected", marked["revision"],
    )
    stored = json.loads(marked["placement_detail"])
    assert stored["checkpoint"] == "checkpoint:cp-1"
    assert stored["answer"] == {"placement": _raw(q1="agent"), "room": None}
    retired = _mark(db, already)
    assert (retired["state"], retired["placement_state"]) == ("retired", "already")
    assert retired["placement_detail"] == "context/X.md"


def test_checkpoint_stages_a_flagged_trial_with_its_checkpoint_epoch(tmp_path, monkeypatch) -> None:
    path, db, lesson, _ = _review_setup(tmp_path, monkeypatch)
    db.close()
    continuity = _tool_db(path, monkeypatch)
    trial = _raw(
        q2="task_start", text="On 2026-10-14, name the exact commit a check ran on.",
        skill_name="commit-check", skill_description="Record exact commits for check results.",
        trial={"kind": "hypothesis", "review_after": "2099-01-01", "boundary": None},
    )

    result = continuity._run(
        "thread-1", "review", {"entry_id": lesson, "verdict": "select", "placement": trial}, "cp-1",
    )

    assert result.startswith(f"Staged entry {lesson} verdict select")
    db = _connect(str(path))
    row = db.execute(
        "SELECT history_epoch,entry_id,revision FROM lesson_placement_checks"
    ).fetchone()
    assert tuple(row) == (0, lesson, 1)


def test_already_conflicts_when_the_file_stopped_saying_it_before_install(
    tmp_path, monkeypatch
) -> None:
    path, db, lesson, _ = _review_setup(tmp_path, monkeypatch)
    target = tmp_path / "context" / "X.md"
    target.parent.mkdir()
    target.write_text("- Keep commits small.\n")
    db.close()
    continuity = _tool_db(path, monkeypatch)
    staged = continuity._run(
        "thread-1", "review",
        {"entry_id": lesson, "verdict": "already", "destination": "context/X.md",
         "quote": "Keep commits small."},
        "cp-1",
    )
    target.write_text("- Something else entirely.\n")

    db = _connect(str(path))
    _capture_install(db)
    db.commit()

    assert staged == f"Staged entry {lesson} verdict already."
    kept = _mark(db, lesson)
    assert (kept["state"], kept["placement_state"]) == ("active", None)
    outcome = db.execute(
        "SELECT outcome FROM checkpoint_staged_edits WHERE entry_id=?", (lesson,),
    ).fetchone()
    assert outcome["outcome"] == "conflict"


def test_select_over_the_cap_asks_the_fork_for_room_in_the_same_loop(
    tmp_path, monkeypatch
) -> None:
    path, db, lesson, _ = _review_setup(tmp_path, monkeypatch)
    full = "# R\n\n## Lessons\n" + "".join(f"- lesson {n}\n" for n in range(5))
    context = tmp_path / ".threads" / "thread-1" / "context"
    context.mkdir(parents=True)
    (context / "RESPONSIBILITY.md").write_text(full)
    db.close()
    continuity = _tool_db(path, monkeypatch)
    params = {"entry_id": lesson, "verdict": "select", "placement": _raw()}

    asked = continuity._run("thread-1", "review", params, "cp-1")
    unasked = continuity._run(
        "thread-1", "review",
        {**params, "placement": _raw(q1="everywhere"), "room": []}, "cp-1",
    )
    unusable = continuity._run(
        "thread-1", "review",
        {**params, "room": [{"op": "remove", "start": 4, "end": None, "text": None,
                             "basis": None, "path": None, "quote": None}]},
        "cp-1",
    )
    fold = [{"op": "fold", "start": 4, "end": None, "text": _raw()["text"],
             "basis": None, "path": None, "quote": None}]
    staged = continuity._run("thread-1", "review", {**params, "room": fold}, "cp-1")

    assert asked.startswith("Error: this line would pass its destination's cap.")
    assert f"for entry {lesson} with the same placement and room" in asked
    assert "4: - lesson 0" in asked
    assert unasked.startswith("Error: room is only for a write that would pass its cap")
    assert unusable.startswith("Error: this room cannot apply to the numbered file (no-room)")
    assert f"for entry {lesson} with the same placement and corrected room" in unusable
    assert staged == f"Staged entry {lesson} verdict select."
    db = _connect(str(path))
    _capture_install(db)
    db.commit()
    stored = json.loads(_mark(db, lesson)["placement_detail"])["answer"]
    assert stored["room"]["base"] == full
    assert [op["op"] for op in stored["room"]["operations"]] == ["fold"]


def test_select_with_empty_room_stages_the_honest_no_room(tmp_path, monkeypatch) -> None:
    path, db, lesson, _ = _review_setup(tmp_path, monkeypatch)
    full = "# R\n\n## Lessons\n" + "".join(f"- lesson {n}\n" for n in range(5))
    context = tmp_path / ".threads" / "thread-1" / "context"
    context.mkdir(parents=True)
    (context / "RESPONSIBILITY.md").write_text(full)
    db.close()
    continuity = _tool_db(path, monkeypatch)

    staged = continuity._run(
        "thread-1", "review",
        {"entry_id": lesson, "verdict": "select", "placement": _raw(), "room": []},
        "cp-1",
    )

    assert staged == f"Staged entry {lesson} verdict select."
    db = _connect(str(path))
    _capture_install(db)
    db.commit()
    stored = json.loads(_mark(db, lesson)["placement_detail"])["answer"]
    assert stored["room"] == {"base": full, "operations": []}


def _lesson_skill(tmp_path, body: str, description: str = "Use when merging.") -> Path:
    """A trial-lesson skill in thread-1's tray, as lesson_files writes one."""
    skill = tmp_path / ".threads" / "thread-1" / "skills" / "gate" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        f"---\nname: gate\ndescription: {description}\ncorsia:\n  lesson:\n"
        "    id: 9ece0e89-3e4d-5e77-b235-d678598db53b\n    state: trial\n"
        "    owner: thread-1\n    review_after: '2026-10-22T00:00:00+00:00'\n"
        "    source_refs:\n    - kind: turn\n      reference: turn-1\n"
        f"---\n\n{body}"
    )
    return skill


def test_a_lesson_skill_asks_for_room_at_the_lesson_cap(tmp_path, monkeypatch) -> None:
    path, db, lesson, _ = _review_setup(tmp_path, monkeypatch)
    long_line = "- " + " ".join(["word"] * 140)
    skill = _lesson_skill(tmp_path, f"# Trial lesson\n\n{long_line}\n")
    db.close()
    continuity = _tool_db(path, monkeypatch)
    params = {"entry_id": lesson, "verdict": "select",
              "placement": _raw(q2="task_start", skill_name="gate")}

    asked = continuity._run("thread-1", "review", params, "cp-1")
    number = skill.read_text().split("\n").index(long_line) + 1
    fold = [{"op": "fold", "start": number, "end": None, "text": _raw()["text"],
             "basis": None, "path": None, "quote": None}]
    staged = continuity._run("thread-1", "review", {**params, "room": fold}, "cp-1")

    assert asked.startswith("Error: this line would pass its destination's cap.")
    assert "body is 152 words; cap 150" in asked
    assert staged == f"Staged entry {lesson} verdict select."


def test_a_skill_write_the_loader_refuses_goes_back_to_the_fork(
    tmp_path, monkeypatch
) -> None:
    path, db, lesson, _ = _review_setup(tmp_path, monkeypatch)
    _lesson_skill(tmp_path, "# Trial lesson\n\n- one rule\n",
                  description=" ".join(["Use"] * 41))
    db.close()
    continuity = _tool_db(path, monkeypatch)

    refused = continuity._run(
        "thread-1", "review",
        {"entry_id": lesson, "verdict": "select",
         "placement": _raw(q2="task_start", skill_name="gate")},
        "cp-1",
    )

    assert refused.startswith(
        "Error: the skill would not load after this write "
        "(a lesson description is at most 40 words)."
    )
    assert f"for entry {lesson} with another destination" in refused


def _ignored_repo_setup(tmp_path, monkeypatch, *extra_ignores: str):
    """A review setup whose workspace is a real Git repo ignoring one skill folder."""
    path, db, lesson, fact = _review_setup(tmp_path, monkeypatch)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text(
        "".join(line + "\n" for line in (".threads/thread-1/skills/quarantine/", *extra_ignores))
    )
    return path, db, lesson, fact


def test_an_ignored_destination_is_refused_when_the_answer_is_given(
    tmp_path, monkeypatch
) -> None:
    path, db, lesson, _ = _ignored_repo_setup(tmp_path, monkeypatch)
    db.close()
    continuity = _tool_db(path, monkeypatch)

    refused = continuity._run(
        "thread-1", "review",
        {"entry_id": lesson, "verdict": "select",
         "placement": _raw(q2="task_start", skill_name="quarantine")},
        "cp-1",
    )
    staged = continuity._run(
        "thread-1", "review",
        {"entry_id": lesson, "verdict": "select", "placement": _raw()},
        "cp-1",
    )

    assert refused.startswith(
        "Error: .threads/thread-1/skills/quarantine/SKILL.md is ignored by Git, "
        "so a lesson saved there would not be kept."
    )
    assert f"Call review again for entry {lesson} with another destination." in refused
    assert staged == f"Staged entry {lesson} verdict select."
    db = _connect(str(path))
    rows = db.execute(
        "SELECT operation FROM checkpoint_staged_edits WHERE checkpoint_id='cp-1'"
    ).fetchall()
    assert [row["operation"] for row in rows] == ["review"]


def test_an_ignored_in_turn_place_is_refused_and_stays_unmarked(
    tmp_path, monkeypatch
) -> None:
    path, db, lesson, _ = _ignored_repo_setup(tmp_path, monkeypatch)
    db.close()
    continuity = _tool_db(path, monkeypatch)

    refused = continuity._run(
        "thread-1", "place",
        {"entry_id": lesson, "verdict": "written",
         "placement": _raw(q2="task_start", skill_name="quarantine"),
         "decision": "placing a lesson without checking where it lands",
         "rule": "Check the destination is kept before placing a lesson there.",
         "second_case": "Filing a note into a folder another rule excludes.",
         "not_when": "The destination is the thread's own bootloader file."},
    )

    assert refused.startswith(
        "Error: .threads/thread-1/skills/quarantine/SKILL.md is ignored by Git"
    )
    assert f"Call place again for entry {lesson} with another destination." in refused
    db = _connect(str(path))
    kept = _mark(db, lesson)
    assert kept["placement_state"] is None


def test_the_git_check_never_runs_inside_the_write_transaction(
    tmp_path, monkeypatch
) -> None:
    path, db, lesson, _ = _ignored_repo_setup(tmp_path, monkeypatch)
    db.close()
    continuity = _tool_db(path, monkeypatch)
    from infra import history_ignore

    real = history_ignore.ignored
    outcomes: list[str] = []

    def watched(repo, rels, **kwargs):
        other = sqlite3.connect(str(path), timeout=2)
        try:
            other.execute("UPDATE threads SET updated_at=updated_at WHERE id='thread-1'")
            other.commit()
            outcomes.append("free")
        except sqlite3.OperationalError:
            outcomes.append("locked")
        finally:
            other.close()
        return real(repo, rels, **kwargs)

    monkeypatch.setattr(history_ignore, "ignored", watched)
    refused = continuity._run(
        "thread-1", "review",
        {"entry_id": lesson, "verdict": "select",
         "placement": _raw(q2="task_start", skill_name="quarantine")},
        "cp-1",
    )

    assert outcomes == ["free"]
    assert refused.startswith(
        "Error: .threads/thread-1/skills/quarantine/SKILL.md is ignored by Git"
    )


def test_a_duplicate_already_at_an_ignored_destination_is_staged(
    tmp_path, monkeypatch
) -> None:
    path, db, lesson, _ = _ignored_repo_setup(
        tmp_path, monkeypatch, ".threads/thread-1/context/"
    )
    context = tmp_path / ".threads" / "thread-1" / "context"
    context.mkdir(parents=True)
    (context / "LESSONS.md").write_text("- run the smallest affected tests\n")
    db.close()
    continuity = _tool_db(path, monkeypatch)

    staged = continuity._run(
        "thread-1", "review",
        {"entry_id": lesson, "verdict": "select",
         "placement": _raw(duplicate_of="run the smallest affected tests")},
        "cp-1",
    )

    # The file already says the lesson: the worker settles it already with no
    # save, so the ignored path is never written and the answer stands.
    assert staged == f"Staged entry {lesson} verdict select."


@pytest.mark.parametrize("ignored", [True, False])
def test_a_symlinked_destination_never_breaks_the_answer(
    tmp_path, monkeypatch, ignored
) -> None:
    ignores = (".threads/thread-1/context/",) if ignored else ()
    path, db, lesson, _ = _ignored_repo_setup(tmp_path, monkeypatch, *ignores)
    context = tmp_path / ".threads" / "thread-1" / "context"
    context.mkdir(parents=True)
    (context / "kept.md").write_text("- another lesson\n")
    (context / "LESSONS.md").symlink_to(context / "kept.md")
    db.close()
    continuity = _tool_db(path, monkeypatch)

    answer = continuity._run(
        "thread-1", "review",
        {"entry_id": lesson, "verdict": "select",
         "placement": _raw()},
        "cp-1",
    )

    if ignored:
        assert "is ignored by Git" in answer
    else:
        assert answer == f"Staged entry {lesson} verdict select."


def test_a_held_trial_at_an_ignored_skill_path_is_staged(
    tmp_path, monkeypatch
) -> None:
    path, db, lesson, _ = _ignored_repo_setup(tmp_path, monkeypatch)
    db.close()
    continuity = _tool_db(path, monkeypatch)

    staged = continuity._run(
        "thread-1", "review",
        {"entry_id": lesson, "verdict": "select",
         "placement": _raw(
             q2="task_start", skill_name="quarantine",
             skill_description="Use when reporting a check result.",
             trial={"kind": "hypothesis", "review_after": "2099-01-01",
                    "boundary": None},
         )},
        "cp-1",
    )

    # A held trial is captured to its own file, never to the ignored skill
    # path, so the refusal must not fire on a path it never writes.
    assert staged.startswith(f"Staged entry {lesson} verdict select")


@pytest.mark.parametrize("skill_name", ["commit-check", None, "Bad Name"])
def test_a_held_trial_whose_own_file_is_ignored_is_refused(
    tmp_path, monkeypatch, skill_name
) -> None:
    path, db, lesson, _ = _ignored_repo_setup(tmp_path, monkeypatch, ".threads/")
    db.close()
    continuity = _tool_db(path, monkeypatch)

    refused = continuity._run(
        "thread-1", "review",
        {"entry_id": lesson, "verdict": "select",
         "placement": _raw(
             q2="task_start", skill_name=skill_name,
             skill_description="Use when reporting a check result.",
             trial={"kind": "hypothesis", "review_after": "2099-01-01", "boundary": None},
         )},
        "cp-1",
    )

    assert refused.startswith("Error: .threads/thread-1/context/captures/")
    # Its file is the same for every destination, so another one is not offered.
    assert refused.endswith(
        f"a trial held there would not be kept. Answer entry {lesson} another way."
    )


@pytest.mark.asyncio
async def test_the_git_check_holds_no_database_worker(tmp_path, monkeypatch) -> None:
    path, db, lesson, _ = _ignored_repo_setup(tmp_path, monkeypatch)
    db.close()
    continuity = _tool_db(path, monkeypatch)
    from infra import history_ignore

    real = history_ignore.ignored
    threads: list[str] = []

    def watched(repo, rels, **kwargs):
        threads.append(threading.current_thread().name)
        return real(repo, rels, **kwargs)

    monkeypatch.setattr(history_ignore, "ignored", watched)
    monkeypatch.setattr(
        continuity.continuity_runtime, "require_context", lambda _kwargs: ("thread-1", {}),
    )
    refused = await continuity.ContinuityEditTool().execute(
        operation="review", entry_id=lesson, verdict="select",
        placement=_raw(q2="task_start", skill_name="quarantine"),
        _thread_id="thread-1", _checkpoint_id="cp-1",
    )

    assert "is ignored by Git" in refused
    assert len(threads) == 1 and not threads[0].startswith("db")


def test_an_activated_trial_at_an_ignored_skill_path_is_refused(
    tmp_path, monkeypatch
) -> None:
    path, db, lesson, _ = _ignored_repo_setup(tmp_path, monkeypatch)
    entry = _add(db, "decisions", {
        "statement": "citing the head avoids rework", "rationale": "r",
        "source_refs": [{"kind": "turn", "reference": "turn-1"}],
    })
    db.close()
    continuity = _tool_db(path, monkeypatch)

    refused = continuity._run(
        "thread-1", "review",
        {"entry_id": entry, "verdict": "select",
         "placement": _raw(
             q2="task_start", skill_name="quarantine",
             skill_description="Use when reporting a check result on a pull request.",
             trial={"kind": "hypothesis", "review_after": "2099-01-01",
                    "boundary": "A one-line typo fix."},
         )},
        "cp-1",
    )

    assert refused.startswith(
        "Error: .threads/thread-1/skills/quarantine/SKILL.md is ignored by Git"
    )
    assert f"Call review again for entry {entry} with another destination." in refused


def _answered() -> str:
    """A selected mark's detail, as an install stores it."""
    return json.dumps({"checkpoint": "checkpoint:cp-1",
                       "answer": {"placement": _raw(), "room": None}})


def test_a_rewrite_unmarks_the_entry(tmp_path, monkeypatch) -> None:
    from infra.continuity_store import replace_entry
    from infra.placement_marks import selected_entries, set_mark

    db = _db()
    _seed_thread(db)
    entry = _add(db, "decisions", {**_lesson("one"), "rationale": "r"})
    revision = _mark(db, entry)["revision"]
    set_mark(db, thread_id="thread-1", history_epoch=0, entry_id=entry,
             state="selected", revision=revision, detail=_answered())
    assert [row["entry_id"] for row in selected_entries(db)] == [entry]
    replace_entry(db, thread_id="thread-1", history_epoch=0, entry_id=entry,
                  body={**_lesson("one, revised"), "rationale": "r"})
    assert selected_entries(db) == []


def test_an_earlier_epoch_selection_is_neither_queued_nor_counted() -> None:
    from infra.placement_marks import outstanding_count, selected_entries, set_mark

    db = _db()
    _seed_thread(db)
    entry = _add(db, "decisions", {**_lesson("one"), "rationale": "r"})
    set_mark(db, thread_id="thread-1", history_epoch=0, entry_id=entry,
             state="selected", revision=_mark(db, entry)["revision"],
             detail=_answered())
    assert (outstanding_count(db), len(selected_entries(db))) == (1, 1)
    db.execute("UPDATE threads SET history_epoch=1 WHERE id='thread-1'")
    assert (outstanding_count(db), selected_entries(db)) == (0, [])


# -- decisions and proposals ---------------------------------------------------


def _raw(**overrides) -> dict:
    raw = {
        "q1": "agent", "q2": "every_turn", "duplicate_of": None,
        "text": "Run the smallest affected tests before pushing.",
        "skill_name": None, "skill_description": None, "reference_file": None,
        "rationale": "applies to this lane every turn",
    }
    raw.update(overrides)
    return raw


def _decision(**overrides):
    from core.placement_decide import validate_decision

    return validate_decision(_raw(**overrides))


def _place_for(tmp_path, *, agent: bool = True, reference: bool = False):
    from core.placement_decide import ThreadPlace

    tray = tmp_path / ".threads" / "t1"
    tray.mkdir(parents=True, exist_ok=True)
    ref = None
    if reference:
        ref = tmp_path / "shared" / "lane"
        ref.mkdir(parents=True, exist_ok=True)
        (ref / "NOTES.md").write_text("# Notes\n")
    return ThreadPlace("t1", "Lane", "p1", agent, tray, ref)


def test_validate_decision_refuses_answers_outside_the_table() -> None:
    from core.placement_decide import InvalidDecision

    with pytest.raises(InvalidDecision):
        _decision(q1="galaxy")
    with pytest.raises(InvalidDecision):
        _decision(text="  ")
    assert _decision(text="a\n  b").text == "a b"


def test_case_metadata_is_optional_and_refused_before_it_is_stored() -> None:
    from core import placement_answer
    from core.placement_decide import InvalidDecision

    assert _decision().case_metadata == {}
    case = {
        "what_happened": "A placement case was lost.",
        "right_call": "Keep it with the lesson.",
        "does_not_apply": "A lesson with no case.",
    }
    decision = _decision(case=case, cause="rule_gap", target_file=" context/rule.md ", new_target_path=None)
    assert decision.case_metadata == {"target_file": "context/rule.md", "cause": "rule_gap", "case": case}
    assert placement_answer.load({"placement": placement_answer._stored(decision)})[0] == decision

    actions = {
        "required_actions": [{"tool": "read_file", "params": {}}],
        "forbidden_actions": [],
        "decisive_action": {"tool": "write_file", "params": {}},
    }
    for invalid, message in (
        ({"cause": "bad_luck"}, "cause must be one of wrong_rule, no_foundation, rule_gap"),
        ({"new_evidence": "unsupported"}, "new_evidence must be one of target_changed, case_differs"),
        ({"case": {**case, "correction_subject": "continuity-entry:1"}}, "case may name only"),
        ({"case": {**case, "actions": actions}}, "decisive_action must be one declared"),
        ({"target_file": 3}, "target_file must be a string or null"),
        ({"target_file": "context/rule.md", "new_target_path": "context/new.md"},
         "target_file and new_target_path do not go together"),
    ):
        with pytest.raises(InvalidDecision, match=message):
            _decision(**invalid)


def test_destination_mapping_never_leaves_the_tray_or_reference(tmp_path) -> None:
    from core.placement_decide import InvalidDecision, map_destination

    place = _place_for(tmp_path, reference=True)
    context = map_destination(place, _decision())
    assert context.path == place.tray / "context" / "RESPONSIBILITY.md"
    plain = map_destination(_place_for(tmp_path, agent=False), _decision())
    assert plain.path == place.tray / "context" / "LESSONS.md"
    skill = map_destination(place, _decision(q2="task_start", skill_name="push-checks"))
    assert skill.path == place.tray / "skills" / "push-checks" / "SKILL.md"
    with pytest.raises(InvalidDecision):
        map_destination(place, _decision(q2="task_start", skill_name="../../evil"))
    reference = map_destination(place, _decision(q2="lookup", reference_file="NOTES.md"))
    assert reference.kind == "reference"
    escape = map_destination(place, _decision(q2="lookup", reference_file="../x.md"))
    assert (escape.kind, escape.reason) == ("stays", "no-agent-reference")
    assert map_destination(place, _decision(q1="project")).kind == "proposal"
    assert map_destination(place, _decision(q1="thread")).kind == "stays"


@pytest.mark.parametrize("placeholder", ["none", "null", " None "])
def test_a_null_placeholder_is_no_skill_name(tmp_path, placeholder) -> None:
    """A model's stand-in for JSON null is refused like null, never used as a name."""
    from core.placement_decide import InvalidDecision, map_destination

    place = _place_for(tmp_path)
    assert _decision(skill_name=placeholder).skill_name is None
    with pytest.raises(InvalidDecision, match="skill_name must be a lowercase-hyphenated name"):
        map_destination(place, _decision(q2="task_start", skill_name=placeholder))
    assert not (place.tray / "skills").exists()


def test_a_skill_filed_under_a_null_placeholder_is_not_offered_as_a_destination(tmp_path) -> None:
    """The model is never shown a skill name it would be refused for choosing."""
    from core.placement_decide import destination_texts

    place = _place_for(tmp_path)
    for name in ("none", "null", "pr-checks"):
        (place.tray / "skills" / name).mkdir(parents=True)
        (place.tray / "skills" / name / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Use when checking a PR.\n---\n\n# {name}\n"
        )
    assert [skill["name"] for skill in destination_texts(place)["skills"]] == ["pr-checks"]


def _fill_destinations(place, *, characters: int, skills: int, references: int):
    from core.placement_decide import context_file

    context = context_file(place)
    context.parent.mkdir(parents=True, exist_ok=True)
    context.write_text("x" * characters)
    for index in range(skills):
        folder = place.tray / "skills" / f"skill-{index:02}"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: {folder.name}\ndescription: Use it.\n---\n")
    place.reference_dir.mkdir(parents=True, exist_ok=True)
    for old in place.reference_dir.glob("*.md"):
        old.unlink()
    for index in range(references):
        (place.reference_dir / f"note-{index:02}.md").write_text("# Note\n")


def test_a_review_says_when_a_destination_is_cut(tmp_path) -> None:
    """A lesson the preview left out must not be written again as new."""
    from dataclasses import replace

    from core.placement_decide import destination_texts

    place = replace(_place_for(tmp_path), reference_dir=tmp_path / "reference")
    _fill_destinations(place, characters=12_001, skills=21, references=41)
    texts = destination_texts(place)
    assert (len(texts["bootloader"]), len(texts["skills"]), len(texts["reference_files"])) == (12_000, 20, 40)
    assert "first 12000 of 12001 characters" in texts["bootloader_cut"]
    assert "first 20 of 21 skills" in texts["skills_cut"]
    assert "first 40 of 41 reference files" in texts["reference_files_cut"]
    assert all("Before you add anything new" in texts[f"{part}_cut"] for part in ("bootloader", "skills"))


def test_a_review_that_shows_everything_marks_no_cut(tmp_path) -> None:
    from dataclasses import replace

    from core.placement_decide import destination_texts

    place = replace(_place_for(tmp_path), reference_dir=tmp_path / "reference")
    _fill_destinations(place, characters=12_000, skills=20, references=40)
    assert not [key for key in destination_texts(place) if key.endswith("_cut")]


def test_a_placement_reason_is_kept_whole() -> None:
    reason = "because " * 60 + "the last words matter"
    assert _decision(rationale=reason).rationale == reason


def test_append_lesson_counts_lessons_in_its_own_section() -> None:
    from core.placement_decide import append_lesson

    text = "# R\n\n## Lessons\n- a\n- b\n\n## Other\n- c\n"
    updated, count = append_lesson(text, "new", "2026-09-24")
    assert count == 3
    assert "- b\n- 2026-09-24: new\n\n## Other" in updated
    fresh, one = append_lesson(None, "first", "2026-09-24")
    assert one == 1 and fresh.startswith("# Lessons\n")


def test_p3_refuses_verbatim_runs_and_the_users_name() -> None:
    from core.placement_proposal import p3_violation

    source = "Robin said always run the smallest affected tests before pushing"
    assert p3_violation("run the smallest affected tests before pushing now", source, [])
    assert p3_violation("Ask Robin first", "unrelated", ["Robin"])
    assert not p3_violation("Verify narrowly before a push.", source, ["Robin"])


def test_p3_refuses_short_verbatim_candidates() -> None:
    from core.placement_proposal import p3_violation

    source = "Review tests before publishing proposed rules"
    assert p3_violation("Review tests", source, [])


def test_file_issue_is_idempotent_and_prefixes_workspace(monkeypatch) -> None:
    from core import placement_proposal

    calls = []

    def fake_gh(args, *, input_text=None, timeout=30.0):
        if args[:2] == ["repo", "view"]:
            return subprocess.CompletedProcess(args, 0, "PRIVATE\n", "")
        calls.append((args, input_text))
        if args[:2] == ["issue", "list"]:
            filed = any(call[:2] == ["issue", "create"] for call, _ in calls)
            body = placement_proposal.issue_marker("t1", 4, 9) if filed else ""
            payload = [{"url": "https://x/1", "body": body}] if body else []
            return subprocess.CompletedProcess(args, 0, json.dumps(payload), "")
        return subprocess.CompletedProcess(args, 0, "https://x/2\n", "")

    monkeypatch.setattr("connections.github_run.run_gh", fake_gh)
    kwargs = dict(repo="o/r", label="lane:conductor", thread_id="t1", entry_id=4,
                  revision=9, q1="everywhere", q2="task_start",
                  rule="Rule.", rationale="Why.")
    created = placement_proposal.file_issue(**kwargs)
    assert (created.outcome, created.url) == ("proposed", "https://x/2")
    create, sent = calls[-1]
    title = create[create.index("--title") + 1]
    assert title.startswith("[workspace] ")
    assert placement_proposal.issue_marker("t1", 4, 9) in sent
    again = placement_proposal.file_issue(**kwargs)
    assert (again.reason, again.url) == ("proposed-existing", "https://x/1")


# -- guidance commits ----------------------------------------------------------


def _repo(tmp_path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"],
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    (repo / "keep.md").write_text("keep\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"], check=True)
    return repo


def _change_after_the_first_read(monkeypatch, path: Path, replacement: bytes) -> None:
    """Make another writer change ``path`` on disk right after the first time anything reads it.

    A placement's expectation must be bound to the read its new text was built from, and which read that
    is depends on the caller, so the first ``read_text`` or ``read_bytes`` of the file trips the change.
    """
    real_bytes, real_text, once = Path.read_bytes, Path.read_text, {"done": False}

    def changed() -> None:
        if once["done"]:
            return
        once["done"] = True
        path.write_bytes(replacement)

    def read_bytes(self: Path) -> bytes:
        data = real_bytes(self)
        if self == path:
            changed()
        return data

    def read_text(self: Path, *args, **kwargs) -> str:
        text = real_text(self, *args, **kwargs)
        if self == path:
            changed()
        return text

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(Path, "read_text", read_text)


def _log(repo: Path) -> list[str]:
    return subprocess.run(
        ["git", "-C", str(repo), "log", "--format=%s"], capture_output=True,
        text=True, check=True,
    ).stdout.split("\n")[:-1]


def _placement_save(workspace: Path, target: Path, text: str, expected: str | None):
    from infra.guidance_git import digest, save_with_history
    from infra.guidance_targets import HistoryTarget

    return save_with_history(
        {target: text.encode()}, workspace=workspace, target=HistoryTarget("placement"),
        expected={target: digest(expected)}, atomic=True, author="Lane <t@a>",
        message="placement: written\n\nPlacement: t/1@2\n",
    )


def test_placement_save_commits_its_path_after_recording_outside_edits(tmp_path) -> None:
    repo = _repo(tmp_path)
    (repo / "keep.md").write_text("someone else's edit\n")
    target = repo / "context" / "LESSONS.md"
    result = _placement_save(repo, target, "# Lessons\n- x\n", None)
    assert result.outcome == "written"
    changed = subprocess.run(
        ["git", "-C", str(repo), "show", "--name-only", "--format=", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    assert changed == ["context/LESSONS.md"]
    assert (repo / "keep.md").read_text() == "someone else's edit\n"

    moved = _placement_save(repo, target, "other", "stale")
    assert (moved.outcome, moved.reason) == ("stale", "deferred-destination-changed")
    assert target.read_text() == "# Lessons\n- x\n"
    # An outside edit on the destination is recorded first, never folded in.
    target.write_text("# Lessons\n- x\n- outside\n")
    after = _placement_save(repo, target, "# Lessons\n- x\n- outside\n- y\n", target.read_text())
    assert after.outcome == "written"
    assert _log(repo) == [
        "placement: written", "guidance sweep: context/LESSONS.md", "placement: written", "base",
    ]
    swept = subprocess.run(
        ["git", "-C", str(repo), "show", "HEAD~1:context/LESSONS.md"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert swept == "# Lessons\n- x\n- outside\n"


def test_placement_save_inside_an_enclosing_repository_writes_nothing(tmp_path) -> None:
    workspace = _repo(tmp_path) / "inner"
    workspace.mkdir()
    target = workspace / "context" / "x.md"
    result = _placement_save(workspace, target, "x", None)
    assert result.outcome == "history-off"
    assert not target.exists()


# -- the worker ----------------------------------------------------------------


@pytest.fixture
def worker_env(tmp_path, monkeypatch, use_database):
    from core import placement_worker
    from infra.placement_marks import set_mark

    workspace = _repo(tmp_path)
    path = tmp_path / "worker.db"
    db = _db(str(path))
    _seed_thread(db)
    db.execute("UPDATE threads SET title='Lane', agent_enabled=1 WHERE id='thread-1'")
    db.commit()
    use_database(path)
    monkeypatch.setattr("infra.config.WORKSPACE", workspace)
    tray = workspace / ".threads" / "thread-1"
    monkeypatch.setattr(
        placement_worker, "_thread_place",
        lambda thread_id: _place_for_worker(thread_id, tray),
    )
    monkeypatch.setattr(
        "core.context_source_paths.append_context_source_change",
        lambda *a, **k: None,
    )

    def select(
        body: dict,
        field: str = "decisions",
        *,
        placement: dict | None = None,
        room: dict | None = None,
    ) -> int:
        """Mark an entry selected with the fork's answer, as an install does."""
        entry = _add(db, field, body)
        revision = _mark(db, entry)["revision"]
        detail = json.dumps({
            "checkpoint": "checkpoint:cp-1",
            "answer": {"placement": placement or _raw(), "room": room},
        })
        set_mark(db, thread_id="thread-1", history_epoch=0, entry_id=entry,
                 state="selected", revision=revision, detail=detail)
        db.commit()
        return entry

    return placement_worker, db, workspace, tray, select, monkeypatch


def _place_for_worker(thread_id: str, tray: Path):
    from core.placement_decide import ThreadPlace

    return ThreadPlace(thread_id, "Lane", None, True, tray, None)


async def _drain(worker) -> None:
    worker.poke()
    await worker.wait_idle()


async def test_worker_writes_commits_and_retires_the_entry(worker_env) -> None:
    worker, db, workspace, tray, select, monkeypatch = worker_env
    entry = select({**_lesson("small commits"), "rationale": "r"})

    await _drain(worker)

    responsibility = tray / "context" / "RESPONSIBILITY.md"
    assert "Run the smallest affected tests" in responsibility.read_text()
    assert _log(workspace)[0] == "placement: written .threads/thread-1/context/RESPONSIBILITY.md"
    marked = _mark(db, entry)
    assert (marked["state"], marked["placement_state"]) == ("retired", "written")
    assert "RESPONSIBILITY.md" in marked["placement_detail"]


async def test_a_slow_history_lookup_never_costs_a_lesson_its_place(worker_env) -> None:
    """Placing a lesson reads no Git history, so a long history or a busy machine cannot stop it."""
    from infra import guidance_git

    worker, db, _, tray, select, monkeypatch = worker_env
    real = guidance_git._git_bytes

    def slow_log(repo, *args, **kwargs):
        if args[0] == "log":
            raise guidance_git.GitFault("git log: timed out after 30 seconds")
        return real(repo, *args, **kwargs)

    monkeypatch.setattr(guidance_git, "_git_bytes", slow_log)
    entry = select({**_lesson("small commits"), "rationale": "r"})

    await _drain(worker)

    assert "Run the smallest affected tests" in (tray / "context" / "RESPONSIBILITY.md").read_text()
    marked = _mark(db, entry)
    assert (marked["state"], marked["placement_state"]) == ("retired", "written")


def _fail_once_landed(monkeypatch, where: str) -> list[str]:
    """Break the first save after its commit: while it reports the save, or while it settles the entry."""
    from core import placement_outcomes
    from infra import guidance_git

    failed: list[str] = []
    module, name = {"report": (guidance_git, "after_save"), "settle": (placement_outcomes, "settle")}[where]
    real = getattr(module, name)

    def fails_once(*args, **kwargs):
        if not failed:
            failed.append(where)
            raise RuntimeError("the database stayed busy")
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, fails_once)
    return failed


@pytest.mark.parametrize("where", ["report", "settle"])
@pytest.mark.parametrize("placement", [
    {},
    {"q2": "task_start", "skill_name": "small-tests", "skill_description": "Use before a push."},
])
async def test_a_save_that_landed_but_never_settled_is_not_written_twice(worker_env, placement, where) -> None:
    """It keeps its selection, so no later answer can reword it, and the file shows it landed."""
    worker, db, workspace, tray, select, monkeypatch = worker_env
    failed = _fail_once_landed(monkeypatch, where)
    answer = _raw(**placement)
    entry = select({**_lesson("small commits"), "rationale": "r"}, placement=answer)
    await _drain(worker)
    assert failed and _mark(db, entry)["placement_state"] == "selected"
    landed = _log(workspace)

    await _drain(worker)

    marked = _mark(db, entry)
    assert (marked["state"], marked["placement_state"]) == ("retired", "already")
    assert _log(workspace) == landed
    written = [path for path in tray.rglob("*.md") if answer["text"] in path.read_text()]
    assert [path.read_text().count(answer["text"]) for path in written] == [1]


@pytest.mark.parametrize("item", ["- 2026-01-01: Keep commits small.", "  * Keep commits small."])
async def test_a_landed_fold_is_not_followed_by_a_second_copy(worker_env, item) -> None:
    """A fold leaves the lesson inside a longer line, and its room can leave space for another copy."""
    from core.placement_decide import CONTEXT_WORDS

    worker, db, workspace, tray, select, monkeypatch = worker_env
    context = tray / "context"
    context.mkdir(parents=True)
    path = context / "RESPONSIBILITY.md"
    filler = " ".join(["word"] * (CONTEXT_WORDS - 20))
    base = f"# R\n\n## Notes\nThe filler goes away.\n{filler} The filler goes away.\n\n## Lessons\n{item}\n"
    path.write_text(base)
    answer = _raw()
    fold = f"Keep commits small. {answer['text']}"
    room = {"base": base, "operations": [
        {"op": "fold", "start": 8, "end": None, "text": fold},
        {"op": "remove", "start": 5, "end": None, "basis": "superseded-by", "quote": "The filler goes away."},
    ]}
    failed = _fail_once_landed(monkeypatch, "settle")
    entry = select({**_lesson("small commits"), "rationale": "r"}, placement=answer, room=room)
    await _drain(worker)
    assert failed and fold in path.read_text() and filler not in path.read_text()
    landed = _log(workspace)

    await _drain(worker)

    assert _mark(db, entry)["placement_state"] == "already"
    assert _log(workspace) == landed and path.read_text().count(answer["text"]) == 1


async def test_a_save_that_fails_before_it_lands_is_offered_again(worker_env) -> None:
    """Only a lesson that is in its file keeps the selection; any other failure frees it."""
    worker, db, _, tray, select, monkeypatch = worker_env

    def broken(*args, **kwargs):
        raise RuntimeError("no commit was made")

    monkeypatch.setattr("infra.guidance_git._save", broken)
    entry = select({**_lesson("small commits"), "rationale": "r"})

    await _drain(worker)

    assert not (tray / "context" / "RESPONSIBILITY.md").exists()
    marked = _mark(db, entry)
    assert (marked["state"], marked["placement_state"]) == ("active", None)


async def test_a_longer_line_that_contains_the_lesson_does_not_stand_for_it(worker_env) -> None:
    """Only the lesson's own line counts: a line that says the opposite can contain its words."""
    worker, db, _, tray, select, _ = worker_env
    context = tray / "context"
    context.mkdir(parents=True)
    opposite = "- 2026-01-01: Never settle for: Run the smallest affected tests before pushing."
    (context / "RESPONSIBILITY.md").write_text(f"# R\n\n## Lessons\n{opposite}\n")
    entry = select({**_lesson("small commits"), "rationale": "r"})

    await _drain(worker)

    text = (context / "RESPONSIBILITY.md").read_text()
    assert opposite in text and text.count("Run the smallest affected tests before pushing.") == 2
    assert _mark(db, entry)["placement_state"] == "written"


async def test_worker_refuses_an_entry_with_no_source(worker_env) -> None:
    worker, db, _, _, select, _ = worker_env
    entry = select({**_lesson("no source", refs=[]), "rationale": "r"})

    await _drain(worker)

    marked = _mark(db, entry)
    assert (marked["state"], marked["placement_state"]) == ("active", "refused")


async def test_worker_records_an_outside_edit_before_placing_on_it(worker_env) -> None:
    worker, db, workspace, tray, select, _ = worker_env
    context = tray / "context"
    context.mkdir(parents=True)
    (context / "RESPONSIBILITY.md").write_text("# R\nuncommitted\n")
    entry = select({**_lesson("small commits"), "rationale": "r"})

    await _drain(worker)

    marked = _mark(db, entry)
    assert (marked["state"], marked["placement_state"]) == ("retired", "written")
    assert (context / "RESPONSIBILITY.md").read_text().startswith("# R\nuncommitted\n")
    assert _log(workspace)[1].startswith("guidance sweep: .threads/thread-1/context/RESPONSIBILITY.md")


async def test_only_a_transient_deferral_keeps_the_selection(worker_env) -> None:
    from core.placement_outcomes import defer

    _, db, _, _, select, _ = worker_env
    held, stuck = (
        select({**_lesson(text), "rationale": "r"}) for text in ("held", "stuck")
    )
    for entry_id, reason in ((held, "deferred-index-locked"),
                             (stuck, "deferred-github-unavailable")):
        defer({"thread_id": "thread-1", "history_epoch": 0, "entry_id": entry_id,
               "revision": _mark(db, entry_id)["revision"]}, reason)

    assert _mark(db, held)["placement_state"] == "selected"
    assert (_mark(db, stuck)["state"], _mark(db, stuck)["placement_state"]) == (
        "active", None,
    )


async def test_worker_error_ends_the_selection(worker_env) -> None:
    worker, db, _, _, select, monkeypatch = worker_env
    entry = select({**_lesson("breaks the worker"), "rationale": "r"})

    def broken(thread_id):
        raise RuntimeError("boom")

    monkeypatch.setattr(worker, "_thread_place", broken)

    await _drain(worker)

    assert (_mark(db, entry)["state"], _mark(db, entry)["placement_state"]) == (
        "active", None,
    )


async def test_worker_leaves_over_cap_lessons_unmarked(worker_env) -> None:
    worker, db, workspace, tray, select, _ = worker_env
    context = tray / "context"
    context.mkdir(parents=True)
    (context / "RESPONSIBILITY.md").write_text(
        "# R\n\n## Lessons\n" + "".join(f"- lesson {n}\n" for n in range(5))
    )
    subprocess.run(["git", "-C", str(workspace), "add", "."], check=True)
    subprocess.run(["git", "-C", str(workspace), "commit", "-qm", "seed"], check=True)
    entry = select({**_lesson("small commits"), "rationale": "r"})

    await _drain(worker)

    marked = _mark(db, entry)
    assert (marked["state"], marked["placement_state"]) == ("active", None)
    assert _log(workspace)[0] == "seed"


async def test_worker_settles_an_empty_room_as_logged_no_room(worker_env) -> None:
    worker, db, workspace, tray, select, monkeypatch = worker_env
    full = "# R\n\n## Lessons\n" + "".join(f"- lesson {n}\n" for n in range(5))
    context = tray / "context"
    context.mkdir(parents=True)
    (context / "RESPONSIBILITY.md").write_text(full)
    subprocess.run(["git", "-C", str(workspace), "add", "."], check=True)
    subprocess.run(["git", "-C", str(workspace), "commit", "-qm", "seed"], check=True)
    entry = select(
        {**_lesson("small commits"), "rationale": "r"},
        room={"base": full, "operations": []},
    )
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "core.placement_outcomes.log_outcome",
        lambda **kwargs: seen.append((kwargs["outcome"], kwargs["reason"])),
    )

    await _drain(worker)

    assert seen == [("unplaced", "no-room")]
    assert _log(workspace)[0] == "seed"
    assert (context / "RESPONSIBILITY.md").read_text() == full


async def test_worker_keeps_thread_lessons_in_continuity(worker_env) -> None:
    worker, db, _, _, select, _ = worker_env
    entry = select({**_lesson("only here"), "rationale": "r"}, placement=_raw(q1="thread"))

    await _drain(worker)

    marked = _mark(db, entry)
    assert (marked["state"], marked["placement_state"]) == ("active", "stays")


async def test_worker_with_an_invalid_answer_leaves_it_for_the_next_checkpoint(
    worker_env,
) -> None:
    worker, db, _, _, select, monkeypatch = worker_env
    entry = select(
        {**_lesson("no answer"), "rationale": "r"},
        placement={"q1": "galaxy"},
    )
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "core.placement_outcomes.log_outcome",
        lambda **kwargs: seen.append((kwargs["outcome"], kwargs["reason"])),
    )

    await _drain(worker)

    assert seen == [("unplaced", "invalid-output")]
    assert (_mark(db, entry)["state"], _mark(db, entry)["placement_state"]) == (
        "active", None,
    )

@pytest.mark.parametrize("rationale", [
    "alex wants this every turn",
    "Alex's lane needs this every turn",
])
def test_commit_message_screens_the_thread_owners_name(
    tmp_path, use_database, rationale,
) -> None:
    from core.placement_outcomes import _message

    db = _db(str(tmp_path / "msg.db"))
    _seed_thread(db)
    db.execute("UPDATE threads SET user_id='Alex' WHERE id='thread-1'")
    db.commit()
    use_database(tmp_path / "msg.db")
    entry = {"thread_id": "thread-1", "entry_id": 1, "revision": 1,
             "body": _lesson("small commits")}

    message = _message(entry, _decision(rationale=rationale), "a/b.md", "Placement: t/1@1")

    assert "Reason: agent lesson needed every turn\n" in message
    assert "lex" not in message


def test_commit_message_keeps_a_clean_rationale(tmp_path, use_database) -> None:
    from core.placement_outcomes import _message

    db = _db(str(tmp_path / "msg.db"))
    _seed_thread(db)
    db.commit()
    use_database(tmp_path / "msg.db")
    entry = {"thread_id": "thread-1", "entry_id": 1, "revision": 1,
             "body": _lesson("small commits")}

    message = _message(entry, _decision(), "a/b.md", "Placement: t/1@1")

    assert "Reason: applies to this lane every turn\n" in message
