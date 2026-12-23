"""The guidance sweep searches without the lock and records under it (issue #4020).

Slowness is injected (a ``git status`` that sleeps) in small temporary repositories; nothing here
measures a machine under real load.
"""

from __future__ import annotations

import fcntl
import os
import re
import shutil
import threading
import time
from pathlib import Path

import pytest

from tests.test_guidance_history import SKILL_BODY, _git, _history, _save, _skill, history_scope


def _log_text(workspace: Path) -> str:
    return _git(["log", "--all", "--format=%H%n%an%n%ae%n%B%n---"], cwd=workspace)


def _recorded_savers(workspace: Path, count: int) -> list[int]:
    """The saver indices whose ``Reason: saver-N`` is in history."""
    text = _log_text(workspace)
    return [index for index in range(count) if f"Reason: saver-{index}\n" in text or f"Reason: saver-{index}" in text]


# --- 1. A slow search must not hold the lock against the next save ------------


def test_with_status_made_slow_a_second_save_gets_the_lock_at_once(history_scope, monkeypatch):
    from infra import guidance_git
    from infra import product_events

    workspace, _ = history_scope
    waiting = threading.Event()
    lock_waits: list[tuple[str, float]] = []
    real_emit = product_events.emit_product_event

    def emit(name, action, *, properties=None, **kwargs):
        if name == "guidance_history":
            lock_waits.append((str((properties or {}).get("scope")), float((properties or {}).get("lock_wait_ms", -1))))
        return real_emit(name, action, properties=properties, **kwargs)

    monkeypatch.setattr(product_events, "emit_product_event", emit)
    real_bytes = guidance_git._git_bytes

    def slow_status(repo, *args, **kwargs):
        if args and args[0] == "status":
            waiting.set()
            time.sleep(1.0)
        return real_bytes(repo, *args, **kwargs)

    monkeypatch.setattr(guidance_git, "_git_bytes", slow_status)
    first = threading.Thread(target=lambda: _save(workspace, _skill(workspace, "one"), SKILL_BODY, reason="first reason"))
    first.start()
    assert waiting.wait(15), "the first save never reached a git status"
    second = _save(workspace, _history(workspace, "demo"), "second save\n", reason="second reason")
    first.join(30)

    assert second.outcome == "written", second
    recorded = _log_text(workspace)
    assert "Reason: first reason" in recorded and "Reason: second reason" in recorded
    # The second save's own record took the lock while the first save's search was still sleeping.
    assert lock_waits and max(wait for _scope, wait in lock_waits) < 500, lock_waits


def test_the_search_does_not_block_another_save_through_gits_own_lock(history_scope, monkeypatch):
    """Fails with git's optional locks on: the sweep's search then takes ``.git/index.lock`` and holds
    it through the walk — a save landing beside it meets that lock, and a lock file can fail or
    delay its sync (whether the shared stale-lock rule clears it first varies with lsof). With the
    search outside git's optional locks no lock file exists during the walk, and the save beside a
    paused walk is written with no reason and no fault line."""
    from infra import guidance_git

    workspace, _ = history_scope
    fifo = workspace / "skills" / "new" / ".gitignore"
    fifo.parent.mkdir(parents=True)
    os.mkfifo(fifo)  # no writer: any git that opens it for reading blocks in the open itself
    (fifo.parent / "SKILL.md").write_text("# New skill\n")
    real_bytes = guidance_git._git_bytes
    searching = threading.Event()
    synced = threading.Event()

    def signal_git(repo, *args, **kwargs):
        if args:
            if args[0] == "status" and not searching.is_set():
                searching.set()
            elif (
                searching.is_set() and args[0] == "update-index"
                and not (kwargs.get("env") or {}).get("GIT_INDEX_FILE")
            ):
                synced.set()  # a save's real-index sync, the one index.lock decides
        return real_bytes(repo, *args, **kwargs)

    monkeypatch.setattr(guidance_git, "_git_bytes", signal_git)
    real_lock_fault = guidance_git.index_lock_fault

    def signal_lock_fault(git_fn, repo, git_dir=None):
        if searching.is_set():
            synced.set()  # the sync's first move: the ownership check itself
        return real_lock_fault(git_fn, repo, git_dir)

    monkeypatch.setattr(guidance_git, "index_lock_fault", signal_lock_fault)
    results: dict[str, object] = {}

    def save_first():
        results["first"] = _save(workspace, _skill(workspace, "one"), SKILL_BODY, reason="first")

    def save_second():
        results["second"] = _save(workspace, _history(workspace, "demo"), "second save\n")

    first = threading.Thread(target=save_first, daemon=True)
    first.start()
    assert searching.wait(15), "the first save never reached a git status"
    # The first sweep's walk is now paused in the FIFO's open. Watch for git's own lock during the
    # pause: with git's optional locks on, the paused walk holds index.lock for the whole pause;
    # with them off it never appears. The watch window is the deterministic half of this test.
    lock_during_pause = False
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if (workspace / ".git" / "index.lock").exists():
            lock_during_pause = True
            break
        time.sleep(0.05)
    second = threading.Thread(target=save_second, daemon=True)
    second.start()
    try:
        # Wait for the second save's own index sync — the one index.lock decides — then release.
        # Opening a writer lets the paused open finish; unlink before closing the writer so the
        # in-flight readers see EOF while no later open can block on a writer-less FIFO (an open
        # of a FIFO with no writer blocks, and after the unlink a missing path fails at once).
        # A plain file takes the path for the walks that come after.
        assert synced.wait(15), "the second save never reached its index sync"
    finally:
        writer = os.open(fifo, os.O_RDWR)  # completes the paused open(s)
        fifo.unlink()
        os.close(writer)  # in-flight readers see EOF
        fifo.write_text("")
        first.join(30)
        second.join(30)

    assert not lock_during_pause, "the sweep's search held git's index.lock through its walk"
    result = results.get("second")
    assert result is not None and result.outcome == "written", result
    assert result.reason == "", result
    assert "Report this" not in (result.line or ""), result.line


# --- 2. A save landing between the search and the recording keeps its author ---


def test_a_save_that_lands_between_the_search_and_the_recording_keeps_its_author(history_scope, monkeypatch):
    from infra import guidance_git
    from infra.guidance_git import save_with_history
    from infra.guidance_targets import guidance_target

    workspace, _ = history_scope
    monkeypatch.setattr(guidance_git, "_LOCK_WAIT_SECONDS", 2.0)
    skill = _skill(workspace, "late")
    skill.parent.mkdir(parents=True)
    base = SKILL_BODY.replace("# Demo skill", "# Base late")
    stray = SKILL_BODY.replace("# Demo skill", "# Stray edit")
    landed_body = SKILL_BODY.replace("# Demo skill", "# Landed save")
    skill.write_text(base)
    _git(["add", "--", str(skill.relative_to(workspace))], cwd=workspace)
    _git(["-c", "user.email=t@t", "-c", "user.name=T", "commit", "-qm", "track late"], cwd=workspace)
    skill.write_text(stray)  # an outside edit of a tracked file: dirty, and in the search
    real_changed = guidance_git._changed
    landed = {"done": False}

    def land_between(repo, specs, **kwargs):
        result = real_changed(repo, specs, **kwargs)
        if not landed["done"] and any("skills" in str(spec) for spec in specs):
            landed["done"] = True
            # The save that lands between the search and the recording brings its own content.
            between = save_with_history(
                {skill: landed_body.encode()}, workspace=workspace, target=guidance_target(skill, workspace),
                author="Lander <land@agents.corsia.local>", reason="landed between",
            )
            assert between.outcome == "written", between
        return result

    monkeypatch.setattr(guidance_git, "_changed", land_between)
    outer = _save(workspace, _history(workspace, "demo"), "outer save\n", reason="outer reason")

    assert outer.outcome == "written", outer
    assert "Swept" not in (outer.line or ""), outer.line
    text = _log_text(workspace)
    assert "Reason: landed between" in text
    # The landed save keeps its author: the only version of its bytes is the one it made itself.
    authors = _git(
        ["log", "--all", "--format=%an", "-S", "# Landed save"], cwd=workspace,
    ).splitlines()
    assert authors == ["Lander"], authors
    assert skill.read_text() == landed_body


# --- Shared facts give the same answer as the per-path reads -------------------


@pytest.mark.parametrize("relative", [
    "skills/demo/SKILL.md",
    "skills/demo/corsia.yaml",
    "skills/demo/evals/cases.json",
    "projects/alpha/skills/demo/SKILL.md",
    ".threads/t1/skills/demo/SKILL.md",
    "projects/alpha/.threads/t2/skills/demo/evals/a.json",
    "context/demo.md",
    "context/shell.md",
    "context/private.md",
    "skills/demo/NOTES.md",
    "skills/demo/scripts/corsia.yaml",
    "README.md",
    "shared/planning/plan.md",
])
def test_facts_give_the_same_answer_as_the_per_path_reads(history_scope, relative):
    from core.guidance_paths import classify_guidance_path
    from core.workspace_facts import workspace_facts
    from infra.database import get_db

    workspace, _ = history_scope
    db = get_db()
    try:
        facts = workspace_facts(workspace, db)
        path = workspace / relative
        assert classify_guidance_path(path, workspace=workspace, db=db) == \
               classify_guidance_path(path, workspace=workspace, db=db, facts=facts), relative
    finally:
        db.close()


# --- 3. Parity: the narrowed search still sweeps every kind -------------------


def test_an_outside_edit_a_new_skill_a_changed_one_and_a_deleted_file_are_all_swept(history_scope):
    from infra.guidance_git import startup_sweep

    workspace, _ = history_scope
    # An outside edit to a recorded skill file.
    _save(workspace, _skill(workspace, "edit"), SKILL_BODY, reason="base edit")
    _skill(workspace, "edit").write_text(SKILL_BODY + "\nOutside tweak.\n")
    # A new skill, never saved through history.
    _skill(workspace, "fresh").parent.mkdir(parents=True)
    _skill(workspace, "fresh").write_text(SKILL_BODY + "\nFresh skill body.\n")
    # A changed one: a recorded evals file edited on disk.
    cases = _skill(workspace, "tweak").parent / "evals" / "cases.json"
    cases.parent.mkdir(parents=True)
    cases.write_text('{"v": 1}\n')
    _git(["add", "--", str(cases.relative_to(workspace))], cwd=workspace)
    _git(["-c", "user.email=t@t", "-c", "user.name=T", "commit", "-qm", "track evals"], cwd=workspace)
    cases.write_text('{"v": 2, "tweak": true}\n')
    # A whole tracked skills folder of a project scope, deleted: no literal path exists for it
    # any more, so only the changed-and-deleted search can see the deletion.
    gone = workspace / "projects" / "alpha" / "skills" / "gone"
    gone.mkdir(parents=True)
    (gone / "SKILL.md").write_text(SKILL_BODY)
    _save(workspace, gone / "SKILL.md", SKILL_BODY, reason="base gone")
    shutil.rmtree(workspace / "projects" / "alpha" / "skills")

    startup_sweep(workspace)

    assert _git(["status", "--porcelain"], cwd=workspace) == "", "some dirty path was not swept"
    text = _git(["log", "--all", "-p", "--format=%H"], cwd=workspace)
    for marker in ("Outside tweak.", "Fresh skill body.", '"v": 2'):
        assert marker in text, marker
    assert "projects/alpha/skills/gone/SKILL.md" in _git(
        ["log", "--all", "--name-only", "--format=%H"], cwd=workspace
    )


# --- 4. 500 failing candidates: settings read once, search without the lock ---


def test_five_hundred_failing_candidates_read_the_settings_row_once_and_search_without_the_lock(
    history_scope, monkeypatch,
):
    from core import workspace_context_sources
    from infra import guidance_git
    from infra.guidance_git import save_with_history
    from infra.guidance_targets import guidance_target

    workspace, _ = history_scope
    # The target lookup classifies one path before the sweep runs; the counter starts after it,
    # so the count is the sweep's own reads of the settings row.
    target = guidance_target(_history(workspace, "demo"), workspace)
    reads = {"count": 0}
    real_setting = workspace_context_sources._setting_value

    def counting_setting(**kwargs):
        reads["count"] += 1
        return real_setting(**kwargs)

    monkeypatch.setattr(workspace_context_sources, "_setting_value", counting_setting)
    probes: list[bool] = []
    real_bytes = guidance_git._git_bytes

    def probe_lock(repo, *args, **kwargs):
        if args and args[0] == "status":
            handle = os.open(guidance_git.git_dir(repo) / guidance_git._LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                probes.append(True)
                fcntl.flock(handle, fcntl.LOCK_UN)
            except BlockingIOError:
                probes.append(False)
            finally:
                os.close(handle)
        return real_bytes(repo, *args, **kwargs)

    monkeypatch.setattr(guidance_git, "_git_bytes", probe_lock)
    # 500 tracked ``context/*.md`` files, deleted on disk: the glob shapes and the folder both
    # show them, and each fails the check (the directory scan lists only files that exist), so
    # every one is a candidate whose classification reads the settings row.
    context = workspace / "context"
    context.mkdir(exist_ok=True)
    for index in range(500):
        (context / f"noise-{index:03d}.md").write_text(f"# noise {index}\n")
    _git(["add", "--", "context"], cwd=workspace)
    _git(["-c", "user.email=t@t", "-c", "user.name=T", "commit", "-qm", "track noise"], cwd=workspace)
    for index in range(500):
        (context / f"noise-{index:03d}.md").unlink()

    trigger = save_with_history(
        {workspace / "context" / "demo.md": b"trigger\n"}, workspace=workspace, target=target,
        author="Tester <t@agents.corsia.local>", reason="trigger",
    )

    assert trigger.outcome == "written", trigger
    assert reads["count"] == 1, f"the settings row was read {reads['count']} times"
    assert probes and all(probes), f"the search held the guidance lock: {probes}"


def test_a_busy_lock_during_the_sweeps_recording_waits_quietly(history_scope, monkeypatch):
    """Fails when a busy lock is treated as a fault: the sweep then answers a fault line. A busy
    lock is not a fault: the files wait for the next save."""
    import core.guidance_paths as paths_module
    from infra import guidance_git
    from loguru import logger

    workspace, _ = history_scope
    monkeypatch.setattr(guidance_git, "_LOCK_WAIT_SECONDS", 0.2)
    skill = _skill(workspace, "wait")
    skill.parent.mkdir(parents=True)
    _save(workspace, skill, SKILL_BODY, reason="base wait")
    skill.write_text(SKILL_BODY + "\nOutside edit.\n")  # dirty guidance for the sweep to find
    holder: dict[str, int | None] = {"fd": None}
    armed = {"v": False}
    real_bytes = guidance_git._git_bytes
    real_classify = paths_module.classify_guidance_path

    def arm_at_search(repo, *args, **kwargs):
        if args and args[0] == "status":
            armed["v"] = True
        return real_bytes(repo, *args, **kwargs)

    def grab_then_classify(path, **kwargs):
        # The save's own target lookup runs before any status; the grab arms with the search and
        # holds the guidance lock until the sweep tries its own acquire.
        if armed["v"] and holder["fd"] is None:
            fd = os.open(guidance_git.git_dir(workspace) / guidance_git._LOCK_NAME, os.O_RDWR | os.O_CREAT)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            holder["fd"] = fd
        return real_classify(path, **kwargs)

    monkeypatch.setattr(guidance_git, "_git_bytes", arm_at_search)
    monkeypatch.setattr(paths_module, "classify_guidance_path", grab_then_classify)
    records: list = []
    sink = logger.add(records.append, level="WARNING")
    summaries: list[str] = []
    info_sink = logger.add(lambda message: summaries.append(message.record["message"]), level="INFO")
    try:
        result = _save(workspace, _history(workspace, "demo"), "trigger\n", reason="trigger")
    finally:
        logger.remove(sink)
        logger.remove(info_sink)
        if holder["fd"] is not None:
            fcntl.flock(holder["fd"], fcntl.LOCK_UN)
            os.close(holder["fd"])

    assert result.outcome == "written", result
    assert holder["fd"] is not None, "the sweep never classified a candidate"
    waits = [int(found[1]) for line in summaries if (found := re.search(r"(\d+) ms waiting for the lock", line))]
    assert waits and max(waits) >= 200, summaries  # the give-up still reports how long it waited
    assert "1 more changed guidance candidates wait for the next save." in (result.line or ""), result.line
    assert "Guidance sweep failed" not in (result.line or ""), result.line
    assert not any("guidance sweep failed" in str(record) for record in records), records


# --- 5. Ten saves at once with a slow status ----------------------------------


def test_ten_saves_at_once_with_a_slow_status_all_record_with_author_and_reason(history_scope, monkeypatch):
    from infra import guidance_git

    workspace, _ = history_scope
    count = 10
    real_bytes = guidance_git._git_bytes

    def slow_search(repo, *args, **kwargs):
        if args and args[0] == "status" and "--untracked-files=all" in args:
            time.sleep(4.0)
        return real_bytes(repo, *args, **kwargs)

    monkeypatch.setattr(guidance_git, "_git_bytes", slow_search)
    results: list = [None] * count
    errors: list = []

    def run(index: int) -> None:
        try:
            results[index] = _save(
                workspace, workspace / "skills" / f"saver{index}" / "SKILL.md",
                SKILL_BODY, reason=f"saver-{index}",
            )
        except Exception as exc:  # a test-side failure must not hide the counts
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(index,)) for index in range(count)]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)
    elapsed = time.monotonic() - started

    outcomes = [result.outcome if result else "missing" for result in results]
    recorded = _recorded_savers(workspace, count)
    give_ups = outcomes.count("deferred")
    failed = outcomes.count("failed")
    print(
        f"injected slow status: recorded {len(recorded)}/{count} with author and reason, "
        f"lock give-ups {give_ups}, failed commits {failed}, outcomes {outcomes}, wall {elapsed:.1f}s"
    )
    assert not errors, errors
    assert outcomes == ["written"] * count, outcomes
    assert recorded == list(range(count)), recorded
    assert give_ups == 0 and failed == 0
    assert all(result.reason != "index-unsynced" for result in results), results
    assert all("Report this" not in (result.line or "") for result in results), results


# --- 6. The two probes behind the wording (item 4) ----------------------------


LOST_BODY = SKILL_BODY.replace("# Demo skill", "# Lost skill")


def _fail_first_commit(guidance_git, monkeypatch) -> dict:
    state = {"fail": True}
    real_commit = guidance_git._commit

    def failing(repo, files, message, author, **kwargs):
        if state["fail"]:
            raise guidance_git.GitFault("injected commit fault")
        return real_commit(repo, files, message, author, **kwargs)

    monkeypatch.setattr(guidance_git, "_commit", failing)
    return state


def test_a_re_save_restores_the_reason_only_when_the_bytes_change(history_scope, monkeypatch):
    """(a) before any sweep recorded the file — the probe the wording rests on.

    Re-saving the *same* bytes does not restore the reason: history first keeps the on-disk bytes
    as an unrecorded outside version, and the author's own commit then finds nothing to change.
    Re-saving with *changed* content and the reason does record the author and reason.
    """
    from infra import guidance_git

    workspace, _ = history_scope
    skill = _skill(workspace, "lost")
    skill.parent.mkdir(parents=True)
    state = _fail_first_commit(guidance_git, monkeypatch)

    failed = _save(workspace, skill, LOST_BODY, reason="the reason")
    assert failed.outcome == "failed", failed
    assert skill.read_text() == LOST_BODY

    state["fail"] = False
    same = _save(workspace, skill, LOST_BODY, reason="the reason")
    assert same.outcome == "unchanged", same
    assert "the reason" not in _log_text(workspace), "same bytes cannot restore the reason"
    assert "Reason: unrecorded" in _log_text(workspace)

    changed = _save(workspace, skill, LOST_BODY.replace("Body text.", "Body two."), reason="the real reason")
    assert changed.outcome == "written", changed
    commits = _git(["log", "--all", "--format=%an|%s"], cwd=workspace).splitlines()
    assert any("Tester|guidance save" in line for line in commits), commits
    assert "Reason: the real reason" in _git(["log", "--all", "--format=%B"], cwd=workspace)


def test_a_re_save_after_a_sweep_recorded_it_cannot_restore_the_reason(history_scope, monkeypatch):
    """(b) after: the sweep's unrecorded version stands, and the re-save commits nothing."""
    from infra import guidance_git

    workspace, _ = history_scope
    skill = _skill(workspace, "lost")
    skill.parent.mkdir(parents=True)
    state = _fail_first_commit(guidance_git, monkeypatch)

    failed = _save(workspace, skill, LOST_BODY, reason="the reason")
    assert failed.outcome == "failed", failed
    state["fail"] = False
    # Another save runs: its sweep records the unrecorded bytes by no one's name.
    swept = _save(workspace, _history(workspace, "demo"), "swept past\n", reason="sweeper")
    assert swept.outcome == "written", swept
    assert "unrecorded" in _log_text(workspace)

    again = _save(workspace, skill, LOST_BODY, reason="the late reason")
    assert again.outcome == "unchanged", again
    assert "the late reason" not in _log_text(workspace), "the wording must not promise this restore"

# --- What the search returns, records and reports -----------------------------


def test_a_skills_other_new_files_are_never_checked_one_by_one(history_scope, monkeypatch):
    """Untracked references and a symlinked skill are not guidance: the search leaves them out, so they
    cost no per-path check on this save or any later one."""
    import core.guidance_paths as guidance_paths

    workspace, _ = history_scope
    references = workspace / "skills" / "bulky" / "references"
    references.mkdir(parents=True)
    for index in range(40):
        (references / f"note-{index}.md").write_text("reference\n")
    (references.parent / "SKILL.md").write_text(SKILL_BODY)
    elsewhere = workspace / "library" / "linked"
    elsewhere.mkdir(parents=True)
    (elsewhere / "SKILL.md").write_text(SKILL_BODY)
    (workspace / "skills" / "linked").symlink_to(elsewhere)
    bracketed = workspace / "projects" / "a [draft]" / "skills" / "kept"
    bracketed.mkdir(parents=True)
    (bracketed / "SKILL.md").write_text(SKILL_BODY)
    checked: list[str] = []
    real = guidance_paths.classify_guidance_path

    def count(path, **kwargs):
        if "facts" in kwargs:  # the sweep's own calls
            checked.append(Path(path).relative_to(workspace.resolve()).as_posix())
        return real(path, **kwargs)

    monkeypatch.setattr(guidance_paths, "classify_guidance_path", count)
    _save(workspace, _history(workspace, "demo"), "a save\n", reason="a save")

    assert checked == ["projects/a [draft]/skills/kept/SKILL.md", "skills/bulky/SKILL.md"]


@pytest.mark.parametrize("folder", ["north\\south", "north\\south [draft]", "ends in one\\"])
def test_a_new_skill_under_a_folder_named_with_a_backslash_is_recorded(history_scope, folder):
    """Git reads a backslash in a pattern as an escape, so the search has to double it to find the folder."""
    workspace, _ = history_scope
    outside = workspace / "projects" / folder / "skills" / "kept" / "SKILL.md"
    outside.parent.mkdir(parents=True)
    outside.write_text(SKILL_BODY)
    _save(workspace, _history(workspace, "demo"), "a save\n", reason="a save")

    rel = outside.relative_to(workspace).as_posix()
    assert _git(["log", "--format=%H", "--", f":(literal){rel}"], cwd=workspace).strip()


def test_a_file_that_stops_being_text_while_the_sweep_waits_is_not_recorded(history_scope, monkeypatch):
    from infra import guidance_git

    workspace, _ = history_scope
    outside = _skill(workspace, "outside")
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text(SKILL_BODY)
    real_acquire, calls = guidance_git._acquire, []

    def swap_then_acquire(repo, *args):
        calls.append(repo)
        if len(calls) == 2:  # the sweep's own acquire, after its search
            outside.write_bytes(b"\0" * 4096)
        return real_acquire(repo, *args)

    monkeypatch.setattr(guidance_git, "_acquire", swap_then_acquire)
    saved = _save(workspace, _history(workspace, "demo"), "a save\n", reason="a save")

    assert saved.outcome == "written" and len(calls) == 2
    assert not _git(["log", "--all", "--format=%H", "--", "skills/outside/SKILL.md"], cwd=workspace).strip()


def test_a_save_kept_only_when_recorded_says_nothing_was_kept_and_a_retry_records_its_reason(history_scope, monkeypatch):
    from infra import guidance_git

    workspace, _ = history_scope
    skill = _skill(workspace, "whole")
    _save(workspace, skill, SKILL_BODY, reason="first")
    state = _fail_first_commit(guidance_git, monkeypatch)
    changed = SKILL_BODY + "\nSecond.\n"

    failed = _save(workspace, skill, changed, reason="second reason", atomic=True)
    assert failed.outcome == "failed" and skill.read_text() == SKILL_BODY
    assert "Nothing from this save was kept" in failed.line and "on disk" not in failed.line

    state["fail"] = False
    retried = _save(workspace, skill, changed, reason="second reason", atomic=True)
    assert retried.outcome == "written" and "Reason: second reason" in _log_text(workspace)
