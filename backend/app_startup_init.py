"""Synchronous initialization before backend services start."""

import time

from infra import key_store_values
from infra.database import init_db
from tools.private_runtime_files import sweep_at_startup as sweep_private_launch_files


def initialize_startup(logger) -> None:
    from app_startup_workspace import initialize_workspace
    from automation.worker_start_repair import repair_worker_start_dirs
    from connections.account_projection import repair_moved_projections
    from core.project_path_conversion import convert_legacy_project_paths
    from infra.config import LOGS_DIR, RUNTIME_DIR, STATE_LOGS_DIR, UPLOADS_DIR, WORKSPACE, WORKSPACE_SELECTION
    from infra import setup_progress
    from infra.ignored_environment import drop_ignored_environment, note_ignored_environment
    from infra.held_replies import recover_interrupted as recover_interrupted_held_replies
    from infra.moved_state_paths import heal_moved_state_paths
    from infra.startup_prerequisites import prepare_startup_prerequisites
    from plans.public import sweep_owed_status
    from registry.durable_writes import recover_write_intents
    from registry.relocate import recover_interrupted_relocations

    note_ignored_environment()
    prepare_startup_prerequisites()
    for directory in (UPLOADS_DIR, LOGS_DIR, STATE_LOGS_DIR, RUNTIME_DIR):
        directory.mkdir(parents=True, exist_ok=True)
    phase_started = time.monotonic()
    logger.info("startup phase: database initialization started")
    init_db()
    # Temporary diagnosis for #3978; delete with _BACKUP_DELETION_SLOW_SECONDS.
    logger.info("startup phase: database opened in {:.1f}s", time.monotonic() - phase_started)
    heal_moved_state_paths()
    repair_moved_projections()
    repair_worker_start_dirs()
    drop_ignored_environment()
    setup_progress.release_marker_at_startup(logger)
    key_store_values.sweep_at_startup()
    sweep_private_launch_files()
    convert_legacy_project_paths(WORKSPACE_SELECTION)
    _convert_short_form_pins(logger)
    _convert_stored_errors(logger)
    _tell_owners_of_disconnected_rules(logger)
    _open_analytics_store(logger)
    elapsed = time.monotonic() - phase_started
    logger.info("startup phase: database initialization complete in {:.1f}s", elapsed)
    recover_write_intents()
    recover_interrupted_relocations()
    recover_interrupted_held_replies()
    sweep_owed_status()
    _tell_agents_of_withdrawn_questions(logger)
    initialize_workspace(WORKSPACE, logger)
    _hand_priorities_to_person(WORKSPACE, logger)
    # Before the owner pass: handing a released file over counts as touching its row, so a row the
    # first default-owner code showed must be taken out before that hand-over or it stays shown.
    _retire_instruction_owner_rows(WORKSPACE, logger)
    _own_instruction_files(WORKSPACE, logger)
    _correct_instruction_owners(WORKSPACE, logger)


def _tell_agents_of_withdrawn_questions(logger) -> None:
    """Tell agents of questions lost to a send-back before #3966 was fixed; on error, retry at the next start."""
    from plans import public as plans

    try:
        plans.tell_agents_of_withdrawn_questions()
    except Exception:
        logger.exception("withdrawn question notice failed; it runs again at the next start")


def _correct_instruction_owners(workspace, logger) -> None:
    """Move the owners earlier comment builds recorded; on error, log it and retry next start."""
    from registry.instruction_owner_corrections import run_startup_backfill

    try:
        run_startup_backfill(workspace, logger)
    except Exception:
        logger.exception("instruction owner corrections failed; it runs again at the next start")


def _retire_instruction_owner_rows(workspace, logger) -> None:
    """Take out the file-list rows an earlier owner pass added; on error, log it and retry next start."""
    from registry.instruction_owner_rows import run_startup_backfill

    try:
        run_startup_backfill(workspace, logger)
    except Exception:
        logger.exception("instruction owner rows cleanup failed; it runs again at the next start")


def _own_instruction_files(workspace, logger) -> None:
    """Give each ownerless instruction or standards file its default owner; failures are logged, retried next start."""
    from infra.database import get_db
    from registry.instruction_owners import assign_missing_owners

    db = get_db()
    try:
        registered, failed = assign_missing_owners(workspace, db=db)
    except Exception:
        logger.exception("instruction file owner pass failed; it runs again at the next start")
        return
    finally:
        db.close()
    if registered or failed:
        logger.info("instruction file owners: {} registered, {} failed", registered, failed)


def _hand_priorities_to_person(workspace, logger) -> None:
    """Run the one-time priorities repair; on error, log it and retry at the next start."""
    from infra.database import write_transaction
    from registry.priorities_ownership import migrate_priorities_ownership

    try:
        with write_transaction(None, scope="priorities_person_ownership") as db:
            migrate_priorities_ownership(workspace, db=db)
    except Exception:
        logger.exception("priorities ownership repair failed; it runs again at the next start")


def _convert_short_form_pins(logger) -> None:
    """Rewrite pins saved in Git's short form (#1000); on error, log it and retry at the next start."""
    from infra.short_form_pin_conversion import convert_short_form_pins

    try:
        convert_short_form_pins()
    except Exception:
        logger.exception("short-form pin conversion failed; it runs again at the next start")


def _convert_stored_errors(logger) -> None:
    """Convert script errors stored before #4212 was fixed; on error, retry at the next start."""
    from automation.stored_error_conversion import convert_stored_errors

    try:
        convert_stored_errors()
    except Exception:
        logger.exception("stored error conversion failed; it runs again at the next start")


def _tell_owners_of_disconnected_rules(logger) -> None:
    """Tell agents of event rules disconnected before #3125 was fixed; on error, retry at the next start."""
    from automation.disconnected_rule_notice import tell_owners_of_disconnected_rules

    try:
        tell_owners_of_disconnected_rules()
    except Exception:
        logger.exception("disconnected event rule notice failed; it runs again at the next start")


def _open_analytics_store(logger) -> None:
    """Open the analytics store here, off the loop, so its thread-name conversion never runs on a request.

    The first open of a store written before the rename converts it, which takes seconds on a large
    store while holding the analytics lock. On error, log it; the first analytics write opens it.
    """
    from infra.product_events import analytics_disabled

    if analytics_disabled():
        return
    from infra import analytics_db

    try:
        with analytics_db.connection():
            pass
    except ImportError:
        return
    except Exception:
        logger.exception("analytics store open failed; the first analytics write opens it")


async def initialize_startup_off_loop(logger) -> None:
    """Run :func:`initialize_startup` on a worker thread, with nothing else started yet.

    Its steps are synchronous SQLite work: an outermost ``BEGIN IMMEDIATE`` on
    the event-loop thread waits out the busy timeout while every request
    freezes, which is what ``infra/db_loop_guard`` reports. Two things change
    by moving it, both intended:

    * ``infra/write_admission._wait_bound`` gives a contended write on a worker
      thread 30 s instead of the 5 s a loop-thread write may spend waiting.
    * ``infra.database.get_db`` is thread-local, so init now writes on the
      worker thread's own connection.

    It runs through ``run_off_db`` (the default executor, not the DB pool), so a
    cancelled lifespan joins the worker before unwinding and never reports
    startup failed while a migration is still writing.

    Nothing else does: none of the modules these steps live in imports asyncio,
    ``infra.app_loop`` still has no captured loop here (``lifespan`` captures it
    after this returns), and the sequence inside ``initialize_startup`` is
    untouched, so startup still finishes before anything else starts.
    """
    from infra.database_migrations import deferred_backup_deletion
    from infra.db_async import run_off_db

    with deferred_backup_deletion():
        await run_off_db(initialize_startup, logger)


def start_deferred_backup_deletion() -> None:
    """Now the server serves, delete the backups its start's upgrade superseded."""
    import asyncio
    import threading

    from infra.background_tasks import track_background_task
    from infra.database_migrations import delete_deferred_backups

    async def delete() -> None:
        stop = threading.Event()
        try:
            await asyncio.to_thread(delete_deferred_backups, stop)
        except asyncio.CancelledError:
            stop.set()  # cancelling does not end the thread; it returns after the step in hand
            raise

    track_background_task(asyncio.create_task(delete()))
