"""The one-time pass that moves an instruction file off an owner the owner rule does not allow.

Each test makes the row the way the bug made it: the commenting thread's own registration of a
file the registry had never seen. Real registry, real owner rule, a fresh workspace per test.
"""
from __future__ import annotations

from datetime import datetime, timezone

from infra.database import get_db
from registry import service as registry_service
from registry.instruction_owners import classify, is_allowed_owner, recorded_owner
from registry.instruction_owner_corrections import apply_corrections, corrections
from registry.ownership import rehome_artifact
from tests.event_routing_helpers import mk_session
from tests.test_comment_first_registration import _project, workspace  # noqa: F401 - setup helper and fixture


def _with_db(fn):
    db = get_db()
    try:
        return fn(db)
    finally:
        db.close()


def _bug_row(path, thread_id="commenter"):
    """Record ``path`` to ``thread_id`` the way the bug did: the commenting thread's own registration."""
    _with_db(lambda db: (registry_service.register_write_strict(thread_id, str(path), db=db), db.commit()))


def _hand_down(path, *, new_owner, authority, reason):
    """Move a file's ownership the way a system hand-down or the person's own choice records it."""
    def move(db):
        identity = registry_service.find_file_identity(str(path), db=db)
        rehome_artifact(
            integration=str(identity["integration"]), type=str(identity["type"]),
            external_id=str(identity["external_id"]), new_owner_thread_id=new_owner,
            actor_thread_id=None, authority=authority, reason=reason, source_path=str(path),
            show_to_new_owner=False, db=db,
        )
        db.commit()
    return _with_db(move)


def _owner_thread_deleted(path, thread_id):
    """Drop a file's owner row the way deleting its owner's thread does: no release is recorded."""
    def drop(db):
        identity = registry_service.find_file_identity(str(path), db=db)
        db.execute("DELETE FROM artifact_registrations WHERE artifact_id=? AND parent_thread_id=?",
                   (str(identity["id"]), thread_id))
        db.commit()
    return _with_db(drop)


def _last_rehome(path):
    return _with_db(lambda db: tuple(_last_rehome_row(db, path) or ()))


def _last_rehome_row(db, path):
    return db.execute(
        """SELECT old_owner_thread_id, new_owner_thread_id FROM artifact_registration_events
            WHERE event_type='ownership_rehomed'
              AND artifact_id=(SELECT id FROM artifact_identities WHERE path=?)
            ORDER BY rowid DESC LIMIT 1""", (str(path),)).fetchone()


# --- what moves --------------------------------------------------------------------------------


def test_a_file_recorded_to_a_commenter_goes_to_its_projects_lead(workspace):
    _project(workspace, "led", conductor="led-conductor")
    mk_session("commenter", project_id="led")
    path = workspace / "projects" / "led" / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")
    _bug_row(path)

    assert _with_db(lambda db: apply_corrections(workspace, db=db)) == {"led-conductor": 1}
    assert _with_db(lambda db: recorded_owner(path, db=db)) == "led-conductor"
    assert _last_rehome(path) == ("commenter", "led-conductor")


def test_a_standards_file_recorded_to_a_commenter_ends_up_allowed(workspace):
    _project(workspace, "led", conductor="led-conductor")
    mk_session("commenter", project_id="led")
    path = workspace / "projects" / "led" / "shared" / "standards" / "ship.md"
    path.parent.mkdir(parents=True)
    path.write_text("# ship\n")
    _bug_row(path)

    _with_db(lambda db: apply_corrections(workspace, db=db))

    def judged(db):
        file = classify(path, workspace=workspace, db=db)
        owner = recorded_owner(path, db=db)
        return owner, is_allowed_owner(owner, file, db=db)
    assert _with_db(judged) == ("led-conductor", True)


def test_a_hand_down_after_the_comment_still_goes_to_its_leads_agent(workspace):
    # The commenting worker's thread ended and the system handed the file on: still the bug's row.
    _project(workspace, "led", conductor="led-conductor")
    for name in ("commenter", "other-agent"):
        mk_session(name, project_id="led")
    path = workspace / "projects" / "led" / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")
    _bug_row(path)
    _hand_down(path, new_owner="other-agent", authority="thread_lifecycle", reason="thread_ended:archived")

    assert _with_db(lambda db: apply_corrections(workspace, db=db)) == {"led-conductor": 1}
    assert _with_db(lambda db: recorded_owner(path, db=db)) == "led-conductor"


# --- what does not move -------------------------------------------------------------------------


def test_a_file_the_person_owns_is_left_alone(workspace):
    _project(workspace, "led", conductor="led-conductor")
    path = workspace / "projects" / "led" / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")
    _bug_row(path, thread_id="ui")

    assert _with_db(lambda db: corrections(workspace, db=db)) == []
    assert _with_db(lambda db: apply_corrections(workspace, db=db)) == {}
    assert _with_db(lambda db: recorded_owner(path, db=db)) == "ui"


def test_a_file_its_lead_owns_is_left_alone(workspace):
    _project(workspace, "led", conductor="led-conductor")
    path = workspace / "projects" / "led" / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")
    _bug_row(path, thread_id="led-conductor")

    assert _with_db(lambda db: apply_corrections(workspace, db=db)) == {}
    assert _with_db(lambda db: recorded_owner(path, db=db)) == "led-conductor"


def test_an_ordinary_document_owned_by_an_agent_is_left_alone(workspace):
    _project(workspace, "led", conductor="led-conductor")
    mk_session("commenter", project_id="led")
    path = workspace / "projects" / "led" / "shared" / "NOTES.md"
    path.parent.mkdir(parents=True)
    path.write_text("# notes\n")
    _bug_row(path)

    assert _with_db(lambda db: apply_corrections(workspace, db=db)) == {}
    assert _with_db(lambda db: recorded_owner(path, db=db)) == "commenter"


def test_a_workspace_file_with_no_lead_is_left_alone(workspace):
    mk_session("commenter")
    path = workspace / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")
    _bug_row(path)

    assert _with_db(lambda db: apply_corrections(workspace, db=db)) == {}
    assert _with_db(lambda db: recorded_owner(path, db=db)) == "commenter"


def test_a_file_in_a_missing_agents_folder_is_left_alone(workspace):
    # Its folder names an agent with no thread row: moving the file there would record a missing
    # thread as owner, and the document would open for no one.
    mk_session("commenter")
    path = workspace / ".threads" / "gone-thread" / "context" / "NOTE.md"
    path.parent.mkdir(parents=True)
    path.write_text("# Note\n")
    _bug_row(path)

    assert _with_db(lambda db: corrections(workspace, db=db)) == []
    assert _with_db(lambda db: apply_corrections(workspace, db=db)) == {}
    assert _with_db(lambda db: recorded_owner(path, db=db)) == "commenter"


def test_a_file_a_person_gave_to_an_agent_is_left_alone(workspace):
    _project(workspace, "led", conductor="led-conductor")
    mk_session("commenter", project_id="led")
    mk_session("other-agent", project_id="led")
    path = workspace / "projects" / "led" / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")
    _bug_row(path)
    _hand_down(path, new_owner="other-agent", authority="signed-in-person",
               reason="changed by the signed-in person")

    assert _with_db(lambda db: apply_corrections(workspace, db=db)) == {}
    assert _with_db(lambda db: recorded_owner(path, db=db)) == "other-agent"


def test_an_ownership_older_than_since_is_left_alone(workspace):
    _project(workspace, "led", conductor="led-conductor")
    mk_session("commenter", project_id="led")
    path = workspace / "projects" / "led" / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")
    _bug_row(path)
    later = datetime.now(timezone.utc).isoformat()

    assert _with_db(lambda db: corrections(workspace, db=db, since=later)) == []
    assert len(_with_db(lambda db: corrections(workspace, db=db))) == 1


def test_an_older_ownership_stays_left_alone_after_later_registrations(workspace):
    # The owner writing its file again, and another agent registering it, each add a 'registered'
    # event that names the kept owner at the current time. Neither is when the ownership began.
    _project(workspace, "led", conductor="led-conductor")
    for name in ("commenter", "other-agent"):
        mk_session(name, project_id="led")
    path = workspace / "projects" / "led" / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")
    _bug_row(path)
    later = datetime.now(timezone.utc).isoformat()
    _bug_row(path)
    _bug_row(path, thread_id="other-agent")

    assert _with_db(lambda db: recorded_owner(path, db=db)) == "commenter"
    assert _with_db(lambda db: corrections(workspace, db=db, since=later)) == []


def test_a_file_a_person_gave_to_an_agent_stays_left_alone_after_later_registrations(workspace):
    _project(workspace, "led", conductor="led-conductor")
    for name in ("commenter", "other-agent"):
        mk_session(name, project_id="led")
    path = workspace / "projects" / "led" / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")
    _bug_row(path)
    _hand_down(path, new_owner="other-agent", authority="signed-in-person",
               reason="changed by the signed-in person")
    _bug_row(path, thread_id="other-agent")
    _bug_row(path)

    assert _with_db(lambda db: apply_corrections(workspace, db=db)) == {}
    assert _with_db(lambda db: recorded_owner(path, db=db)) == "other-agent"


def test_a_hand_over_that_was_not_a_thread_ending_is_left_alone(workspace):
    # Only a thread's end is known to carry the bug's row on; any other change of owner is someone's act.
    _project(workspace, "led", conductor="led-conductor")
    for name in ("commenter", "other-agent"):
        mk_session(name, project_id="led")
    path = workspace / "projects" / "led" / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")
    _bug_row(path)
    _hand_down(path, new_owner="other-agent", authority="current-owner-handoff", reason="handed over")

    assert _with_db(lambda db: apply_corrections(workspace, db=db)) == {}
    assert _with_db(lambda db: recorded_owner(path, db=db)) == "other-agent"


def test_a_claim_after_an_earlier_owners_thread_was_deleted_is_judged_from_that_claim(workspace):
    # An owner from before the floor is gone with its thread; the commenter's claim after it is the bug's row.
    _project(workspace, "led", conductor="led-conductor")
    for name in ("commenter", "other-agent"):
        mk_session(name, project_id="led")
    path = workspace / "projects" / "led" / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")
    _bug_row(path, thread_id="other-agent")
    _owner_thread_deleted(path, "other-agent")
    later = datetime.now(timezone.utc).isoformat()
    _bug_row(path)

    assert _with_db(lambda db: recorded_owner(path, db=db)) == "commenter"
    assert [item.new_owner for item in _with_db(lambda db: corrections(workspace, db=db, since=later))] == [
        "led-conductor"]


def test_running_the_pass_twice_moves_nothing_the_second_time(workspace):
    _project(workspace, "led", conductor="led-conductor")
    mk_session("commenter", project_id="led")
    path = workspace / "projects" / "led" / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")
    _bug_row(path)

    assert _with_db(lambda db: apply_corrections(workspace, db=db)) == {"led-conductor": 1}
    assert _with_db(lambda db: apply_corrections(workspace, db=db)) == {}
    assert _with_db(lambda db: recorded_owner(path, db=db)) == "led-conductor"


def test_the_startup_pass_runs_once_per_install(workspace):
    import logging

    from registry.instruction_owner_corrections import run_startup_backfill

    _project(workspace, "led", conductor="led-conductor")
    mk_session("commenter", project_id="led")
    path = workspace / "projects" / "led" / "context" / "WHO-DECIDES.md"
    path.write_text("# Who decides\n")
    _bug_row(path)
    log = logging.getLogger("instruction-owner-corrections-test")

    run_startup_backfill(workspace, log)
    assert _with_db(lambda db: recorded_owner(path, db=db)) == "led-conductor"

    # Once the marker is written the pass does not run again, so a row made later stays as it is.
    _hand_down(path, new_owner="commenter", authority="thread_lifecycle", reason="thread_ended:archived")
    run_startup_backfill(workspace, log)
    assert _with_db(lambda db: recorded_owner(path, db=db)) == "commenter"
