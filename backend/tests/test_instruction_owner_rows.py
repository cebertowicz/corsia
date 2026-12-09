"""The one-time cleanup of the file-list rows the first instruction-owner default added."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

from infra.database import get_db
from registry import ownership
from registry import service as registry_service
from registry.bootload import sync_bootload_documents
from registry.instruction_owner_rows import default_owner_rows, run_startup_backfill
from registry.instruction_owners import assign_missing_owners, classify, default_owner, is_allowed_owner, recorded_owner
from registry.registration_origin import RegistrationOrigin
from tests.event_routing_helpers import mk_session
from tests.test_instruction_owners import _lead, _project, workspace  # noqa: F401


def _db(fn):
    db = get_db()
    try:
        out = fn(db)
        db.commit()
        return out
    finally:
        db.close()


def _write(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# x\n")
    return path


def _first_pass(root: Path, paths) -> set[tuple[str, str]]:
    """What the first default-owner code did for an ownerless file: register it, which shows it."""
    made = set()
    for path in paths:
        def one(db, path=path):
            file = classify(path, workspace=root, db=db)
            if file is None or recorded_owner(path, db=db) is not None:
                return None
            owner = default_owner(file, db=db)
            if owner is None:
                return None
            return (str(registry_service.register_write_strict(owner, str(path), db=db)["id"]), owner)
        if got := _db(one):
            made.add(got)
    return made


def _released(path: Path, thread: str, description: str | None = None) -> None:
    def run(db):
        row = registry_service.register_write_strict(thread, str(path), description, db=db)
        db.commit()
        ownership.release_artifact(
            integration=row["integration"], type=row["type"], external_id=row["external_id"],
            actor_thread_id=None, authority="test", reason="test", source_path="test:release", db=db)
    _db(run)


def _lists(owners) -> dict[str, set[str]]:
    from registry.view import _artifacts_for_thread

    return _db(lambda db: {owner: {row["id"] for row in _artifacts_for_thread(db, owner)} for owner in owners})


def _registrations() -> dict[tuple[str, str], tuple]:
    return _db(lambda db: {
        (row["artifact_id"], row["parent_thread_id"]): tuple(row)
        for row in db.execute("SELECT * FROM artifact_registrations").fetchall()})


class _Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, message: str, *args) -> None:
        self.lines.append(message.format(*args))


def test_cleanup_takes_out_only_the_first_pass_rows_and_owners_still_read(workspace, monkeypatch):  # noqa: F811
    root = workspace
    lead = _lead()
    _project(root, "solo", conductor=None)
    _project(root, "led", conductor="led-conductor")
    a, b = mk_session("agent-a"), mk_session("agent-b")

    early = _write(root / "context" / "EARLY.md")  # owned before the first pass shipped
    _db(lambda db: registry_service.register_write_strict(lead, str(early), db=db))
    time.sleep(0.01)
    monkeypatch.setattr("registry.instruction_owner_rows.FIRST_POSSIBLE", datetime.now(timezone.utc).isoformat())
    time.sleep(0.01)

    legacy = _write(root / "context" / "LEGACY.md")
    own = _write(root / ".threads" / a / "context" / "RESPONSIBILITY.md")
    std = _write(root / ".threads" / a / "shared" / "standards" / "review-work.md")
    person = _write(root / "context" / "PERSON.md")
    _db(lambda db: registry_service.register_write_strict("ui", str(person), db=db))
    written = _write(root / ".threads" / b / "context" / "WRITTEN.md")
    _db(lambda db: registry_service.register_write_strict(
        b, str(written), origin=RegistrationOrigin(b, "turn-1", "test"), db=db))
    released = _write(root / "context" / "RELEASED.md")
    _released(released, b)
    described = _write(root / "context" / "DESCRIBED.md")
    _released(described, b, "a described file")
    scratch = _write(root / ".threads" / lead / "scratch" / "note.md")
    _db(lambda db: registry_service.register_write_strict(lead, str(scratch), db=db))
    later = _write(root / ".threads" / a / "context" / "LATER.md")

    candidates = [early, legacy, own, std, person, written, released, described, later,
                  root / "projects/solo/context/PROJECT.md", root / "projects/led/context/PROJECT.md"]
    made = _first_pass(root, candidates)
    # b4cd838eb re-registers a released file at every start (a plain write leaves it unowned).
    assert _first_pass(root, candidates) <= made
    # Bootload after the pass: on led it adds its own row beside the conductor's; on a new
    # conductor-less project it registers first, so the pass leaves that file alone.
    assert _db(lambda db: sync_bootload_documents("led", root / "projects/led", ["context/PROJECT.md"], db=db)) is None
    _project(root, "fresh", conductor=None)
    assert _db(lambda db: sync_bootload_documents("fresh", root / "projects/fresh", ["context/PROJECT.md"], db=db)) is None
    assert _first_pass(root, [root / "projects/fresh/context/PROJECT.md"]) == set()
    # An agent works on one of the pass's files afterwards: that row is its own now.
    _db(lambda db: registry_service.register_write_strict(
        a, str(later), origin=RegistrationOrigin(a, "turn-2", "test"), db=db))
    later_id = _db(lambda db: str(registry_service.find_file_identity(str(later), db=db)["id"]))
    expected = made - {(later_id, a)}
    assert len(made) == 8 and len(expected) == 7

    assert {(r.artifact_id, r.thread_id) for r in _db(lambda db: default_owner_rows(root, db=db))} == expected

    owners = (lead, "led-conductor", a, b, "ui", "project:led", "project:solo", "project:fresh")
    files = candidates + [root / "projects/fresh/context/PROJECT.md"]
    owned_before = {path: _db(lambda db, path=path: recorded_owner(path, db=db)) for path in files}
    lists_before, rows_before = _lists(owners), _registrations()
    for artifact_id, owner in expected:
        assert artifact_id in lists_before[owner]
    log = _Log()
    run_startup_backfill(root, log)

    # (a) the pass's rows leave the lists; nothing else in any list moves
    lists_after = _lists(owners)
    for owner in owners:
        assert lists_after[owner] == lists_before[owner] - {aid for aid, o in expected if o == owner}
    # (b) no other row changes
    rows_after = _registrations()
    assert {k: v for k, v in rows_after.items() if k not in expected} == {
        k: v for k, v in rows_before.items() if k not in expected}
    # Startup then runs the fixed owner pass: it hands the released files over without showing
    # them, and no list changes.
    _db(lambda db: assign_missing_owners(root, db=db))
    assert _lists(owners) == lists_after
    # (c) every file has an allowed owner: the one it had, or for a released file its default
    for path in files:
        owner = _db(lambda db, path=path: recorded_owner(path, db=db))
        assert owner is not None and owner == (owned_before[path] or lead)
        file = _db(lambda db, path=path: classify(path, workspace=root, db=db))
        assert file is None or _db(lambda db, owner=owner, file=file: is_allowed_owner(owner, file, db=db))

    assert log.lines == ["instruction owner rows retired: 7 (lists: 4)"]
    run_startup_backfill(root, log)  # once per instance
    assert log.lines == ["instruction owner rows retired: 7 (lists: 4)"]
    assert _lists(owners) == lists_after
