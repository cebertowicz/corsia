"""Forward-only schema migrations, applied once at startup.

Before this module existed, a schema change made the next deploy refuse to
start until an operator ran a converter by hand against a stopped instance.
That is the failure this removes: an existing database at an older schema is
migrated forward in-process, so a deploy is a deploy.

Four properties are load-bearing, and each exists because of a specific way
this can destroy a production database.

**The transaction is explicit.** Python's ``sqlite3`` does not open one for
DDL, so ``with conn:`` around ``ALTER``/``CREATE``/``DROP`` wraps nothing and
each statement autocommits. A failure part-way through a ladder would leave a
half-converted database with no recovery path. The canonical
``write_transaction`` owns a single ``BEGIN IMMEDIATE`` spanning every step,
so a failure, including a failed commit, rolls the whole thing back.

**The version is re-read inside that transaction.** Deciding to migrate
outside it is a check-then-act race: two backends starting together would both
read the old version and both apply the ladder. ``BEGIN IMMEDIATE`` takes the
write lock, so the loser blocks, then re-reads and finds nothing to do.

**The backup is bound to the open connection**, not to a re-resolved path.
Backing up a different file than the one being changed is indistinguishable
from having no backup at all, and only becomes visible when it is needed.

**A step writes the schema text it was written with.** A step never imports a
live definition of a table, trigger or index; it carries its own frozen copy,
byte-identical to the fresh-schema text of its day. SQLite stores statement
text verbatim, so a difference stays in the database; the full-install tests
normalize whitespace and ``IF NOT EXISTS`` and compare tables by their
columns, so they do not catch a text-only difference. A later change to a
shared trigger or index definition ships with a new step that rebuilds it
from that step's own frozen copy. Otherwise the ladder diverges two ways: a
database that ran the step before the definition changed keeps the old
shape, which no fresh install has (#4147); and a database that runs the step
afterwards gets today's shape early, ahead of the later steps written to
produce it. Several steps written before this rule still use a live
definition: schema text constants (``*_SCHEMA_SQL``, ``*_INDEX_SQL`` and
similar) or a function that creates the objects (such as
``infra.db_fts._init_comment_fts``), imported from the ``*_schema``
modules, ``infra.db_fts`` and others. Before one of those
definitions changes, every step that uses it gets its own frozen copy.

Doctrine: category 5 — a new mechanism, which the first four cannot serve.

Deletion (1) does not apply: schema evolution is a real recurring need, not
an accident to remove. Making the bad state unrepresentable (2) does not
either — "database written by an older build" is a fact about time, not a
state that better modelling can forbid. Using the existing owner correctly
(3) is *necessary* and this does it, hooking into ``initialize_schema`` so
startup keeps one owner, but it is not *sufficient*: that owner had no
migration capability to use. Collapsing several mechanisms into one (4) would
be a nicer story than the true one — the scripts in
``scripts/migrations/`` already ran, are dormant, and performed one-shot data
conversions for schema changes that are long since applied. This module does
not do their work and does not remove them.

What it does replace is the *practice* they represent: writing a bespoke
converter per schema change, documenting it, and having an operator run it by
hand against a stopped instance before the deploy will start. That is a
recurring cost paid per change, and a recurring opportunity to forget a step
during a deploy.

The ledger. Added, on the internal side: this module and its tests. Bought
down, on the operator's side: a manual step in every schema-touching deploy,
and the class of incident where that step is missed or half-completed. The
transaction discipline above is got right once here, rather than re-derived
per script — the existing scripts each re-implement it with the ``with conn:``
shape that does not roll back DDL, which is the subject of #1518.

The registered steps now make each supported deploy advance existing databases
automatically through the same guarded transaction.

Falsification: if pre-release schema changes stop happening, or if the ladder
grows long enough that squashing it before release becomes its own project,
this mechanism is not paying for itself and should be reconsidered rather than
extended.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import infra.startup_progress as startup_progress
from infra.db_hold_spans import span
from infra.sqlite_clone import (
    CloneUnsupported,
    bytes_freed_by_deleting,
    can_clone_beside,
    clone_database,
    delete_backup,
    next_to_delete,
)
from infra.database import write_transaction
from infra.migration_166_to_167_uniform_signin import migrate_166_to_167
from infra.migration_167_to_168_measure_keys import migrate_167_to_168
from infra.migration_168_to_169_checkpoint_adopted_tokens import migrate_168_to_169
from infra.migration_169_to_170_trial_crossover import migrate_169_to_170
from infra.migration_170_to_171_worker_profile import migrate_170_to_171
from infra.migration_171_to_172_message_drafts import migrate_171_to_172
from infra.migration_172_to_173_workflow_ref_index import migrate_172_to_173
from infra.migration_173_to_174_held_replies import migrate_173_to_174
from infra.migration_174_to_175_reviewer_gate_pending import migrate_174_to_175
from infra.migration_175_to_176_drop_plan_quotes import migrate_175_to_176
from infra.migration_176_to_177_unread_comments import migrate_176_to_177
from infra.migration_177_to_178_clock_utc import migrate_177_to_178
from infra.migration_178_to_179_comment_recipients import migrate_178_to_179
from infra.migration_179_to_180_comment_replies_index import migrate_179_to_180
from infra.migration_180_to_181_comment_writer_line import migrate_180_to_181
from infra.migration_181_to_182_comment_tagged_user import migrate_181_to_182
from infra.migration_182_to_183_local_only_cut import migrate_182_to_183
from infra.migration_183_to_184_comment_acks import migrate_183_to_184
from infra.migration_184_to_185_plan_later import migrate_184_to_185
from infra.migration_185_to_186_scoped_history_indexes import migrate_185_to_186
from infra.migration_186_to_187_chat_visible_content import migrate_186_to_187
from infra.migration_187_to_188_email_draft_lookup import migrate_187_to_188
from infra.migration_188_to_189_measurement_event_indexes import migrate_188_to_189
from infra.migration_189_to_190_comment_only_inputs import migrate_189_to_190
from infra.migration_190_to_191_drop_reviewer_gate_tables import migrate_190_to_191
from infra.migration_191_to_192_chat_drawn import migrate_191_to_192
from infra.migration_192_to_193_workspace_rules import migrate_192_to_193
from infra.migration_193_to_194_llm_usage_turn_index import migrate_193_to_194
from infra.migration_194_to_195_update_replacements import migrate_194_to_195
from infra.migration_195_to_196_later_review_arm import migrate_195_to_196
from infra.migration_196_to_197_closing_text_answers import migrate_196_to_197
from infra.migration_197_to_198_browser_chip_domain import migrate_197_to_198
from infra.migration_198_to_199_restart_dead_letter_codes import migrate_198_to_199
from infra.migration_199_to_200_comments_off_retired_identities import migrate_199_to_200
from infra.migration_200_to_201_update_notice_at import migrate_200_to_201
from infra.migration_201_to_202_node_usage_groups import migrate_201_to_202
from infra.migration_202_to_203_feedback_recipients import migrate_202_to_203
from infra.migration_203_to_204_comment_search import migrate_203_to_204
from infra.migration_204_to_205_saved_logins import migrate_204_to_205
from infra.migration_205_to_206_activity_ranking import migrate_205_to_206
from infra.migration_206_to_207_suggestion_history import migrate_206_to_207
from infra.migration_207_to_208_comment_source_snapshots import migrate_207_to_208
from infra.migration_208_to_209_saved_login_fill_audit import migrate_208_to_209
from infra.migration_209_to_210_later_reviewed_at import migrate_209_to_210
from infra.migration_210_to_211_queue_read_indexes import migrate_210_to_211
from infra.migration_211_to_212_activity_draft_ack import migrate_211_to_212
from infra.migration_212_to_213_saved_item_fill_audit import migrate_212_to_213
from infra.migration_213_to_214_script_item_audit import migrate_213_to_214
from infra.migration_214_to_215_host_command_items import migrate_214_to_215
from infra.migration_215_to_216_artifact_external_index import migrate_215_to_216
from infra.migration_216_to_217_credential_scopes import migrate_216_to_217
from infra.migration_217_to_218_step_standards_receipts import migrate_217_to_218
from infra.migration_218_to_219_step_script_runs import migrate_218_to_219
from infra.migration_219_to_220_file_keep import migrate_219_to_220
from infra.migration_220_to_221_draft_discarded_by import migrate_220_to_221
from infra.migration_221_to_222_thread_title_usage_index import migrate_221_to_222
from infra.migration_222_to_223_page_claims import migrate_222_to_223
from infra.migration_223_to_224_fork_usage_index import migrate_223_to_224
from infra.migration_224_to_225_declared_indexes import migrate_224_to_225
from infra.migration_225_to_226_plan_revision_trigger import migrate_225_to_226
from infra.migration_226_to_227_usage_node_covering import migrate_226_to_227
from infra.migration_227_to_228_registration_origin_index import migrate_227_to_228
from infra.migration_229_to_230_thread_names import migrate_229_to_230
from infra.migration_230_to_231_cache_write_split import migrate_230_to_231
from infra.migration_231_to_232_parked_event_index import migrate_231_to_232
from infra.migration_232_to_233_stored_thread_names import migrate_232_to_233
from infra.migration_233_to_234_correction_points import migrate_233_to_234
from infra.migration_234_to_235_one_hour_writes import migrate_234_to_235
from infra.migration_235_to_236_checkpoint_sizes import migrate_235_to_236
from infra.migration_236_to_237_waiting_lessons_index import migrate_236_to_237
from infra.migration_237_to_238_comment_typed_places import migrate_237_to_238
from infra.migration_238_to_239_user_message_times import migrate_238_to_239
from infra.migration_239_to_240_comment_anchor_moves import migrate_239_to_240
from infra.migration_240_to_241_activity_reviews import migrate_240_to_241
from infra.migration_241_to_242_artifact_approvals import migrate_241_to_242
from infra.migration_ask_places import FROM_VERSION as ASK_PLACES_FROM_VERSION
from infra.migration_ask_places import migrate_ask_places

log = logging.getLogger(__name__)

#: How long the backup's reader connection waits for the database. It only ever
#: reads committed state alongside the migration's own write lock, so this is a
#: guard against an unrelated writer, not part of the migration's own timing.
_BACKUP_TIMEOUT_SECONDS = 30.0

#: Pages the pre-migration backup copies per step, 64 MiB at the default page
#: size: a fraction of a second each, so its progress stays current.
_BACKUP_STEP_PAGES = 16_384

#: How much free space the pre-migration backup requires, as a multiple of the
#: database size. The copy is byte-for-byte, so 1.0 is the floor; the margin
#: covers the WAL and the migration's own temporary tables.
_BACKUP_MIN_FREE_RATIO = 1.25

#: Free space the host must still have *after* the backup is written.
#:
#: This is what actually bounds a crash-restart loop. The write lock makes one
#: starter the backup winner within a single boot, and nothing bounds copies
#: across boots: under a supervisor that restarts on crash, every retry is a
#: fresh uncontested winner, and the timestamped filename means the
#: refuse-to-overwrite guard below never fires. Nine 4.27 GB copies in four
#: minutes once took a host from 41 GiB free to 3.4 GiB, which would have taken
#: down the host, the second instance and the CI runners with it.
#:
#: A reserve rather than a copy limit, deliberately. Counting existing backups
#: looks cheaper but is unsound: a failed migration rolls back and the previous
#: build resumes serving, so the database keeps changing and an older backup
#: for the same source version no longer represents the state a new attempt
#: would be protecting. Refusing on that count can therefore refuse a copy that
#: is genuinely needed, and leave startup blocked until someone deletes files.
#: Reserving space assumes nothing about what any existing backup contains: the
#: loop halts with the host still usable, and the operator can clear the
#: condition by freeing space anywhere rather than by picking a file to delete.
_BACKUP_FREE_FLOOR_BYTES = int(
    os.getenv("CORSIA_BACKUP_FREE_FLOOR_BYTES", str(10 * 1024**3))
)

#: How many pre-migration backups of a database survive a successful migration.
#:
#: Nothing else ever removes them, and each is a full copy: left alone they
#: accumulate until the room check above refuses the next copy and startup
#: fails on space our own stale backups hold. At least one is always kept (the
#: backup just taken), so a value below 1 is read as 1.
_PRE_MIGRATION_BACKUPS_KEEP = max(
    1, int(os.getenv("CORSIA_PRE_MIGRATION_BACKUPS_KEEP", "2"))
)

#: Temporary diagnosis for #3978, log only: from here a backup deletion logs at WARNING, the level
#: the diagnostic log keeps. One second is well below the 60 seconds of startup silence that
#: fails an update, so a step that adds to one shows. Delete this and the WARNING level, with the "database
#: opened" line in ``app_startup_init``, once an update of a large database has shown the fix works.
_BACKUP_DELETION_SLOW_SECONDS = 1.0

#: How long a losing starter waits for the migration's write lock.
#:
#: The ordinary connection busy timeout is tuned for ordinary queries — five
#: seconds in production — but the migration holds its lock for a full backup
#: plus every step, which the deploy runbook records as minutes on a database
#: this size. Left at the ordinary value, a second backend starting during a
#: real migration dies with `database is locked` instead of waiting and then
#: standing down. Waiting is the correct behaviour: the loser re-reads the
#: migrated version and returns without doing anything.
_MIGRATION_LOCK_WAIT_MS = 30 * 60 * 1000

#: One migration step. ``apply`` runs inside the caller's open transaction and
#: must never commit, roll back, or open one of its own.
MigrationStep = Callable[[sqlite3.Connection], None]


from infra.migration_plan import MigrationError, plan_steps


class BackupRoomError(MigrationError):
    """The backup reserve cannot fit, carrying the exact byte counts."""

    def __init__(self, message: str, needed_bytes: int, free_bytes: int):
        super().__init__(message)
        self.needed_bytes = needed_bytes
        self.free_bytes = free_bytes


@dataclass(frozen=True)
class MigrationResult:
    """What a migration attempt did, for the caller to log or surface."""

    migrated: bool
    from_version: int
    to_version: int
    backup_path: Path | None


#: The ladder, keyed by the version each step upgrades *from*. A step is
#: registered here only when its schema change has landed in ``infra.schema``;
#: the two are asserted equivalent by the migration tests, so a converted
#: database and a freshly created one cannot drift apart.
#:
#: The lowest step is the oldest data this build upgrades. Older data is
#: refused before any lock, backup or write (``infra.migration_plan``), so
#: removing the leading steps raises that floor.
MIGRATIONS: dict[int, MigrationStep] = {}

ADDITIVE_STEPS: frozenset[int] = frozenset({208, 209, 210, 211, 212, 213, 214, 215, 216, 217, 218, 224, 225, 226, 227, 229, 230, 231, 233, 234, 235, 236, 237, 238, 239, 240, 241})
"""From-versions proven to only create tables or indexes, add nullable columns
without references, or create or replace triggers, and never branch on data.

A trigger writes no row when it is created or dropped; one may only refuse a later
change (214 refuses a change to ``host_access_leases.saved_items``) or write on a
later change (225 replaces the plan revision trigger), so it cannot add a
foreign-key violation either.

An index rename writes no row either: 229 drops ``idx_llm_usage_session`` and creates
``idx_llm_usage_thread`` over the same columns, and renames the thread indexes on
``messages``, ``active_turns`` and ``artifact_reconcile_receipts`` the same way, so
nothing it touches can gain a foreign-key violation. 233 drops two unique indexes on
``outcome_events`` and adds one on ``context_change_journal``, with no row written.

234 appends ``cache_creation_1h_tokens INTEGER NOT NULL DEFAULT 0`` to two usage
summaries and creates a partial index on ``llm_usage.created_at`` for recorded
splits. Neither change rewrites existing rows or adds a foreign key. The summary
refresh fills any recorded 1-hour counts.

235 creates the empty table ``checkpoint_sizes`` and its index, and reads nothing.

236 creates a partial index on ``continuity_entries`` and writes no row.

237 creates the empty table ``doc_comment_typed_places`` and its index, and reads nothing.

238 creates a partial index on ``messages`` and writes no row.

239 adds one column with a constant default to ``doc_comments``, which rewrites no row.

240 adds nullable columns to ``activity_rank_nudges`` and writes no row.

241 creates the empty table ``artifact_approvals`` and its indexes, and reads nothing.

A table a step creates may declare a foreign key into an existing one: it is
created empty, and the additive path checks foreign keys for newly created
tables only, so it cannot add a violation.

The additive-step authorizer proof checks each marked step. An unmarked step
always takes the full foreign-key validation path. Every step from 208 up is in
this set or in ``FULL_CHECK_STEPS`` (``tests/test_additive_migration_proof.py``),
which the guard test there enforces, so a new step's author has to choose.
"""


MIGRATIONS[166] = migrate_166_to_167
MIGRATIONS[167] = migrate_167_to_168
MIGRATIONS[168] = migrate_168_to_169
MIGRATIONS[169] = migrate_169_to_170
MIGRATIONS[170] = migrate_170_to_171
MIGRATIONS[171] = migrate_171_to_172
MIGRATIONS[172] = migrate_172_to_173
MIGRATIONS[173] = migrate_173_to_174
MIGRATIONS[174] = migrate_174_to_175
MIGRATIONS[175] = migrate_175_to_176
MIGRATIONS[176] = migrate_176_to_177
MIGRATIONS[177] = migrate_177_to_178
MIGRATIONS[178] = migrate_178_to_179
MIGRATIONS[179] = migrate_179_to_180
MIGRATIONS[180] = migrate_180_to_181
MIGRATIONS[181] = migrate_181_to_182
MIGRATIONS[182] = migrate_182_to_183
MIGRATIONS[183] = migrate_183_to_184
MIGRATIONS[184] = migrate_184_to_185
MIGRATIONS[185] = migrate_185_to_186
MIGRATIONS[186] = migrate_186_to_187
MIGRATIONS[187] = migrate_187_to_188
MIGRATIONS[188] = migrate_188_to_189
MIGRATIONS[189] = migrate_189_to_190
MIGRATIONS[190] = migrate_190_to_191
MIGRATIONS[191] = migrate_191_to_192
MIGRATIONS[192] = migrate_192_to_193
MIGRATIONS[193] = migrate_193_to_194
MIGRATIONS[194] = migrate_194_to_195
MIGRATIONS[195] = migrate_195_to_196
MIGRATIONS[196] = migrate_196_to_197
MIGRATIONS[197] = migrate_197_to_198
MIGRATIONS[198] = migrate_198_to_199
MIGRATIONS[199] = migrate_199_to_200
MIGRATIONS[200] = migrate_200_to_201
MIGRATIONS[201] = migrate_201_to_202
MIGRATIONS[202] = migrate_202_to_203
MIGRATIONS[203] = migrate_203_to_204
MIGRATIONS[204] = migrate_204_to_205
MIGRATIONS[205] = migrate_205_to_206
MIGRATIONS[206] = migrate_206_to_207
MIGRATIONS[207] = migrate_207_to_208
MIGRATIONS[208] = migrate_208_to_209
MIGRATIONS[209] = migrate_209_to_210
MIGRATIONS[210] = migrate_210_to_211
MIGRATIONS[211] = migrate_211_to_212
MIGRATIONS[212] = migrate_212_to_213
MIGRATIONS[213] = migrate_213_to_214
MIGRATIONS[214] = migrate_214_to_215
MIGRATIONS[215] = migrate_215_to_216
MIGRATIONS[216] = migrate_216_to_217
MIGRATIONS[217] = migrate_217_to_218
MIGRATIONS[218] = migrate_218_to_219
MIGRATIONS[219] = migrate_219_to_220
MIGRATIONS[220] = migrate_220_to_221
MIGRATIONS[221] = migrate_221_to_222
MIGRATIONS[222] = migrate_222_to_223
MIGRATIONS[223] = migrate_223_to_224
MIGRATIONS[224] = migrate_224_to_225
MIGRATIONS[225] = migrate_225_to_226
MIGRATIONS[226] = migrate_226_to_227
MIGRATIONS[227] = migrate_227_to_228
# Its number lives only in its module; a step registered under it first must not be replaced silently.
if ASK_PLACES_FROM_VERSION in MIGRATIONS:
    raise RuntimeError(f"two migration steps from version {ASK_PLACES_FROM_VERSION}: renumber one")
MIGRATIONS[ASK_PLACES_FROM_VERSION] = migrate_ask_places
MIGRATIONS[229] = migrate_229_to_230
MIGRATIONS[230] = migrate_230_to_231
MIGRATIONS[231] = migrate_231_to_232
MIGRATIONS[232] = migrate_232_to_233
MIGRATIONS[233] = migrate_233_to_234
MIGRATIONS[234] = migrate_234_to_235
MIGRATIONS[235] = migrate_235_to_236
MIGRATIONS[236] = migrate_236_to_237
MIGRATIONS[237] = migrate_237_to_238
MIGRATIONS[238] = migrate_238_to_239
MIGRATIONS[239] = migrate_239_to_240
MIGRATIONS[240] = migrate_240_to_241
MIGRATIONS[241] = migrate_241_to_242


def _connection_database_path(conn: sqlite3.Connection) -> Path | None:
    """Return the file this connection actually has open, or None if memory.

    Resolved from the connection rather than from configuration: the database
    that gets backed up must be the one being migrated, and a path resolved a
    second way can differ from the one already open.
    """
    for _, name, filename in conn.execute("PRAGMA database_list"):
        if name == "main":
            return Path(filename) if filename else None
    return None


def _database_bytes(source: Path) -> int:
    """Total bytes the backup must reproduce, including any WAL not yet merged."""
    total = source.stat().st_size
    wal = source.with_name(source.name + "-wal")
    if wal.exists():
        total += wal.stat().st_size
    return total


def _clone_room(source: Path) -> int:
    """Free space a cloned backup needs: the WAL's pages, which it folds in, plus the reserve."""
    return _database_bytes(source) - source.stat().st_size + _BACKUP_FREE_FLOOR_BYTES


def _backup_room_state(source: Path) -> tuple[int, int, list[Path]]:
    """What a page copy requires, what is free, and the backups its room check may prune."""
    needed = _database_bytes(source)
    required = int(needed * _BACKUP_MIN_FREE_RATIO) + _BACKUP_FREE_FLOOR_BYTES
    return required, shutil.disk_usage(source.parent).free, pre_migration_backups(source)[:-1]


def backup_room(source: Path) -> tuple[int, int]:
    """Free space a page copy needs and what the disk has; no backup is touched.

    Superseded backups the migration will prune come off the need, not onto the
    free figure: a refusal shows both numbers, and the second must be the one
    the person's own computer reports. Each is credited only with the bytes its
    deletion would really free; on a file system that clones, a backup can share
    the database's blocks and free almost nothing.

    Taking over an existing install reads this too, and must not be given a clone's smaller
    need: restoring its snapshot after a failure can fall back to a full copy of the database, and
    deleting a database that a clone shares blocks with frees almost no room for it.
    """
    required, free, stale = _backup_room_state(source)
    return required - sum(bytes_freed_by_deleting(path) for path in stale), free


def _backup_room_error(
    source: Path, from_version: int, required: int, free: int, *, clone: bool = False,
) -> BackupRoomError:
    """Describe a shared preflight or migration refusal with operator recovery steps."""
    needed = _database_bytes(source)
    # Either figure can be far below the database's own size, so the sentence says why.
    basis = (
        "The backup would share the database's disk blocks, so it needs little room of its own"
        if clone else "Older backups the migration would delete are already taken off that figure"
    )
    return BackupRoomError(
        f"not enough free space for the pre-migration backup of schema "
        f"v{from_version}: {free / 1e9:.2f} GB free, {required / 1e9:.2f} GB "
        f"required to back up a {needed / 1e9:.2f} GB database and keep a "
        f"{_BACKUP_FREE_FLOOR_BYTES / 1e9:.2f} GB reserve. {basis}. Free space on the "
        f"disk that holds {source.parent}, then start again; the database is "
        f"unchanged.",
        required,
        free,
    )


def require_backup_room(source: Path, from_version: int) -> None:
    """Refuse when neither backup the migration can take fits: a page copy or a clone.

    A clone needs far less, so it is asked about only when a copy does not fit,
    and a refusal then names the clone's smaller need. What deleting older backups
    would free is read last, only when neither fits as the disk stands: macOS can
    take minutes to answer it for a large cloned backup, and an update waits on
    this check. The WAL can shrink during that read, so the clone's need is measured
    again after it; the free space is not. A pass is not leave to copy pages:
    ``_ensure_backup_room`` checks the copy's own room.
    """
    required, free, _ = _backup_room_state(source)
    if free >= required:
        return
    clones = can_clone_beside(source)
    if clones and free >= _clone_room(source):
        return
    required, free = backup_room(source)
    if free >= required:
        return
    if clones:
        required = _clone_room(source)
        if free >= required:
            return
    raise _backup_room_error(source, from_version, required, free, clone=clones)


def pre_migration_backups(source: Path) -> list[Path]:
    """This database's pre-migration backups, oldest first.

    Matches only ``<db name>.pre-migration-v<digits>-<UTC stamp>.bak`` beside
    the database, so the live file, its ``-wal``/``-shm``, other databases'
    backups, ``.archive-*`` files and the ``backups/`` directory never match.
    Ordered by the stamp in the name, not mtime, which a restore or copy
    rewrites.
    """
    pattern = re.compile(
        re.escape(source.name) + r"\.pre-migration-v(\d+)-(\d{8}T\d{6}Z)\.bak"
    )
    found: list[tuple[str, int, Path]] = []
    for path in source.parent.iterdir():
        match = pattern.fullmatch(path.name)
        if match and path.is_file():
            found.append((match.group(2), int(match.group(1)), path))
    return [path for _, _, path in sorted(found)]


def _deletion_level(took: float) -> int:
    """WARNING for a slow deletion.

    The diagnostic log keeps standard-library records only from WARNING up.
    """
    return logging.WARNING if took >= _BACKUP_DELETION_SLOW_SECONDS else logging.INFO


def _delete_backups(victims: list[Path], reason: str) -> None:
    """Delete backups, logging one line with the count, bytes reclaimed and time taken."""
    removed = 0
    reclaimed = 0
    started = time.monotonic()
    for path in victims:
        try:
            size = path.stat().st_size
            delete_backup(path)
        except OSError as error:
            log.warning("Could not remove pre-migration backup %s: %s", path, error)
            continue
        removed += 1
        reclaimed += size
    if removed:
        took = time.monotonic() - started
        log.log(
            _deletion_level(took),
            "Pruned %d pre-migration backup(s), reclaimed %d bytes in %.1fs (%s)",
            removed, reclaimed, took, reason,
        )


def _prune_backups(source: Path, keep_path: Path | None) -> None:
    """After a verified migration, keep the newest N backups and drop the rest."""
    backups = pre_migration_backups(source)
    survivors = backups[-_PRE_MIGRATION_BACKUPS_KEEP:]
    victims = [path for path in backups if path not in survivors and path != keep_path]
    _delete_backups(victims, "retention after migration")


def _ensure_backup_room(source: Path, from_version: int) -> None:
    """Prune superseded backups, never the newest, before copying pages.

    One goes at a time, chosen from what is still short, so none goes that is not
    needed to make the room; once the rest together cannot make it, none goes and
    the migration refuses. The reserve is required after the copy: a
    crash-restart attempt is a fresh, uncontested lock winner, so nothing else
    limits how many copies it can write. If pruning cannot make room, refusing
    startup is safer than migrating without a backup.
    """
    while True:
        required, free, stale = _backup_room_state(source)
        if free >= required:
            return
        frees = {path: bytes_freed_by_deleting(path) for path in stale}
        if free + sum(frees.values()) < required:
            raise _backup_room_error(source, from_version, required - sum(frees.values()), free)
        path = next_to_delete(frees, required - free)
        started = time.monotonic()
        delete_backup(path)
        took = time.monotonic() - started
        log.log(_deletion_level(took),
                "Pruned pre-migration backup %s, reclaimed %d bytes in %.1fs (making room for the backup)",
                path.name, frees[path], took)


def _write_backup(conn: sqlite3.Connection, from_version: int) -> Path | None:
    """Copy the database beside itself, called only by the migration's winner.

    Runs while the caller holds the write lock, which is what makes it safe:
    exactly one starter reaches here, so two of them cannot race on the backup
    filename or overwrite each other's copy with a *post*-migration snapshot —
    a backup that exists, looks valid, and is useless.

    The copy is read through a second connection rather than the caller's.
    SQLite's backup API deadlocks against an open write transaction on the same
    connection, and a separate reader cannot see the caller's uncommitted
    changes, so it captures exactly the pre-migration state.

    A clone or WAL fold that the file system or SQLite refuses is logged and falls
    back to the page copy. A clone that does not hold the locked state stops the
    migration: it means the clone's consistency reasoning is wrong.
    Returns the backup path, or None for an in-memory database with no file.
    """
    source = _connection_database_path(conn)
    if source is None:
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = source.with_name(f"{source.name}.pre-migration-v{from_version}-{stamp}.bak")
    if target.exists():
        raise MigrationError(f"backup path already exists, refusing to overwrite: {target}")
    # A copy-on-write clone takes milliseconds where the page copy below takes about a minute on a
    # 25 GB database, all of it inside this write hold before the app can start. It writes at most
    # the WAL's pages, so it needs that plus the reserve, not room for a full copy; and it runs
    # before the copy's room check, which would delete older full copies for room a clone never needs.
    if shutil.disk_usage(source.parent).free >= _clone_room(source):
        try:
            clone_database(source, target, expected_user_version=from_version)
        except CloneUnsupported as unsupported:
            log.info("Pre-migration backup copies pages: %s", unsupported)
        except (OSError, sqlite3.Error):
            log.warning("Pre-migration backup clone failed for %s; copying pages", source, exc_info=True)
        else:
            startup_progress.backup_step(0, 0, 1)
            return target
    else:
        require_backup_room(source, from_version)  # names the clone's smaller need when it refuses
    _ensure_backup_room(source, from_version)
    # The copy holds whatever the database holds, credentials included before
    # the key-store migrations move them, so only the owner may read it.
    os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    reader = sqlite3.connect(source, timeout=_BACKUP_TIMEOUT_SECONDS)
    try:
        backup = sqlite3.connect(target)
        try:
            # Stepwise so the copy publishes its progress. Each step takes and
            # drops its own read lock, which would restart the copy if another
            # connection committed in between; none can, because the caller
            # holds the write lock, so the result is the same single snapshot.
            reader.backup(
                backup, pages=_BACKUP_STEP_PAGES, progress=startup_progress.backup_step,
            )
        finally:
            backup.close()
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    finally:
        reader.close()
    return target


def _plan(from_version: int, to_version: int) -> list[int]:
    """Return the ordered from-versions to apply, or raise if unreachable."""
    return plan_steps(from_version, to_version, MIGRATIONS)


TableEntry = tuple[str, str | None, int]


def _table_entries(conn: sqlite3.Connection) -> set[TableEntry]:
    """Return each table's name, definition and root page.

    ``rootpage`` is part of the entry so the usual rebuild (create new, copy,
    drop, rename) counts as changed even when the DDL is byte-identical. A table
    dropped and then recreated under its own name can get its old root page
    back, and then it does not count.
    """
    return {
        (row[0], row[1], row[2])
        for row in conn.execute(
            "SELECT name, sql, rootpage FROM sqlite_schema WHERE type='table'"
        )
    }


def _changed_tables(before: set[TableEntry], after: set[TableEntry]) -> list[str]:
    """Find the tables a migration created, rebuilt or altered.

    Removed entries do not need validation because they no longer describe a
    live table.
    """
    return sorted({name for name, _sql, _rootpage in after - before})


ForeignKeyViolation = tuple[str, int | None, str, int]


def _foreign_key_violations(conn: sqlite3.Connection) -> Counter[ForeignKeyViolation]:
    """Every row whose foreign key points at a missing parent row, counted.

    Counted, not a set: a WITHOUT ROWID table reports rowid NULL, so two
    orphans in it share one key and only the count tells a new one apart.
    """
    return Counter(
        (row[0], row[1], row[2], row[3])
        for row in conn.execute("PRAGMA foreign_key_check")
    )


def _open_backup(backup_path: Path) -> sqlite3.Connection:
    """Open the pre-migration backup to read what was already there."""
    # Both backup writers close a self-contained snapshot before returning it.
    # Immutable avoids creating WAL/SHM files beside that snapshot on read.
    uri = backup_path.resolve().as_uri() + "?mode=ro&immutable=1"
    backup = sqlite3.connect(uri, uri=True)
    startup_progress.watch(backup)
    return backup


def _backup_foreign_key_violations(
    backup_path: Path, tables: set[str],
) -> Counter[ForeignKeyViolation]:
    """Read old violations only for tables with violations after migration."""
    backup = _open_backup(backup_path)
    try:
        old_tables = {
            row[0] for row in backup.execute("SELECT name FROM sqlite_schema WHERE type='table'")
        }
        violations: Counter[ForeignKeyViolation] = Counter()
        for table in sorted(tables & old_tables):
            quoted_table = table.replace('"', '""')
            violations.update(
                (row[0], row[1], row[2], row[3])
                for row in backup.execute(f'PRAGMA foreign_key_check("{quoted_table}")')
            )
        return violations
    finally:
        backup.close()


#: ``PRAGMA integrity_check`` stops after this many messages, so an answer this long may be cut short.
_INTEGRITY_MESSAGE_CAP = 100


def _integrity_messages(conn: sqlite3.Connection, table: str) -> list[str]:
    """Everything ``integrity_check`` says about one table; ``["ok"]`` when it is sound."""
    quoted_table = table.replace('"', '""')
    return [row[0] for row in conn.execute(f'PRAGMA integrity_check("{quoted_table}")')]


def _partial_index_surplus_messages(conn: sqlite3.Connection, table: str) -> set[str]:
    """The exact message SQLite gives for surplus entries, for each partial index of ``table``.

    An ordinary index gets the same sentence, so only the index's own definition
    tells the two apart.
    """
    quoted_table = table.replace('"', '""')
    return {
        f"wrong # of entries in index {name}"
        for _seq, name, _unique, _origin, partial in conn.execute(f'PRAGMA index_list("{quoted_table}")')
        if partial
    }


def _only_old_partial_index_surplus(
    conn: sqlite3.Connection, table: str, messages: list[str], backup_path: Path | None,
) -> bool:
    """Whether ``messages`` name only surplus partial-index entries the backup already had.

    SQLite reports these from 3.55.0 on; earlier versions answered ``ok`` and
    updates went on over them. The message carries no count, so entries added to
    an index that already had some are not seen.
    """
    if backup_path is None or len(messages) >= _INTEGRITY_MESSAGE_CAP:
        return False
    found = set(messages)
    if not found <= _partial_index_surplus_messages(conn, table):
        return False
    backup = _open_backup(backup_path)
    try:
        # A table or index the backup lacks has no message here, so it fails.
        if not found <= _partial_index_surplus_messages(backup, table):
            return False
        old_messages = _integrity_messages(backup, table)
    finally:
        backup.close()
    return len(old_messages) < _INTEGRITY_MESSAGE_CAP and found <= set(old_messages)


@span("validate")
def _validate(
    conn: sqlite3.Connection,
    changed_tables: list[str],
    violations_before: Counter[ForeignKeyViolation] | None,
    backup_path: Path | None,
    additive_new_tables: list[str] | None,
) -> None:
    """Check the migrated database inside the transaction, before commit.

    Foreign keys: only violations the migration introduced fail it. An orphan
    row that was already there before the first step is not this migration's
    doing, and failing on it would roll back every later update with no way
    forward. Declared additive steps cannot change existing rows or foreign-key
    definitions, so only newly created tables need an FK check. Every other
    file-backed migration checks the whole database, including data-only deletes,
    then compares violating tables against the backup. In-memory databases have
    no backup, so use their pre-step full check. Renames or renumbering can make
    an old orphan look new, which fails safe.

    Page structure and row-to-index agreement are checked only for tables the
    migration created, rebuilt or altered. Data-only steps rely on SQLite
    maintaining their indexes, and index-only steps on SQLite building the index
    from the table's rows in this transaction. Checking the whole table for one
    new index reads every row against every index: minutes on a table of
    millions of rows, enough to pass the startup ceiling and roll the update back.

    One kind of old damage does not fail that check: surplus entries in a partial
    index, which SQLite only reports from 3.55.0 on. The backup's copy of the
    table is checked too, a second pass of the same cost, but only once the
    migrated table has failed with nothing except that message.

    No whole-database ``quick_check``: its b-tree walk is one VM operation, so
    on a 25 GB database it ran 61 s without a progress callback, past the
    desktop's 60 s startup stall, while checking pages no step touched.
    """
    if additive_new_tables is None:
        violations_after = _foreign_key_violations(conn)
        if violations_before is None:
            violations_before = (
                _backup_foreign_key_violations(backup_path, {row[0] for row in violations_after})
                if violations_after and backup_path is not None else Counter()
            )
    else:
        violations_after = Counter()
        for table in additive_new_tables:
            quoted_table = table.replace('"', '""')
            violations_after.update(
                (row[0], row[1], row[2], row[3])
                for row in conn.execute(f'PRAGMA foreign_key_check("{quoted_table}")')
            )
        violations_before = Counter()
    # Counter subtraction keeps only keys whose count rose.
    broken = sorted((violations_after - violations_before).elements(), key=repr)
    if broken:
        raise MigrationError(f"foreign_key_check failed after migration: {broken[:5]}")
    if violations_before:
        log.warning(
            "Migration kept %d foreign key violations that predate it, e.g. %s",
            violations_before.total(), sorted(violations_before, key=repr)[:5],
        )
    for table in changed_tables:
        messages = _integrity_messages(conn, table)
        if messages == ["ok"]:
            continue
        if not _only_old_partial_index_surplus(conn, table, messages, backup_path):
            raise MigrationError(
                f"integrity_check({table}) failed after migration: {'; '.join(messages[:5])}"
            )
        log.warning(
            "Migration kept surplus entries that predate it in %d partial index(es) of %s"
            " (how many entries is not known), e.g. %s",
            len(messages), table, messages[:5],
        )


def migrate_to_current(conn: sqlite3.Connection, target_version: int) -> MigrationResult:
    """Migrate an existing database forward to ``target_version``.

    Returns without touching the database when it is already current. Raises
    ``MigrationError`` — leaving the database unchanged — when the ladder
    cannot reach the target, when the database is newer than this build, or
    when post-migration validation fails. A needed migration requires a clean
    startup connection: changing foreign-key enforcement inside an existing
    transaction is ineffective, and committing that owner's work is forbidden.
    """
    current = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if current == target_version:
        return MigrationResult(False, current, target_version, None)

    # Refuse before any effect when the ladder cannot reach the target, so an
    # unreachable version never gets as far as taking the write lock.
    _plan(current, target_version)
    if conn.in_transaction:
        raise MigrationError("migration requires a clean startup connection")

    backup_path: Path | None = None
    foreign_keys_were_on = bool(
        conn.execute("PRAGMA foreign_keys").fetchone()[0]
    )
    previous_busy_timeout = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
    # Wait out a concurrent migration rather than dying on the ordinary
    # query-sized busy timeout. Restored in the finally below.
    conn.execute(f"PRAGMA busy_timeout={_MIGRATION_LOCK_WAIT_MS}")
    # Table rebuilds re-point foreign keys, and this pragma is a no-op inside a
    # transaction, so it has to be set here. `foreign_key_check` inside the
    # transaction is what proves the result sound.
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        with write_transaction(conn, scope="migrate_schema"):
            try:
                # Re-read under the write lock: a concurrent starter may have
                # migrated while this one waited for the lock.
                locked_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
                if locked_version == target_version:
                    log.info("Schema already migrated to %d by another start", target_version)
                    return MigrationResult(False, locked_version, target_version, None)

                # The lock makes this the only backup within one boot. It cannot
                # bound copies across boots: a crash-restart loop is a fresh
                # uncontested winner every time, which is why `_ensure_backup_room`
                # reserves space the copy may not consume.
                startup_progress.mark(
                    "backing_up", from_version=locked_version, to_version=target_version,
                )
                backup_path = _write_backup(conn, locked_version)
                log.info(
                    "Migrating schema %d -> %d (backup: %s)",
                    locked_version, target_version, backup_path,
                )
                from plans.public import sanctioned_plan_write  # lazy: plans imports infra

                steps = _plan(locked_version, target_version)
                startup_progress.mark("migrating", done=0, total=len(steps))
                # Long statements and loops of short ones both reach the
                # handler, so a step that is still working keeps publishing.
                # Pooled connections already carry it; this covers a connection
                # opened before startup began publishing.
                startup_progress.watch(conn)
                before_tables = _table_entries(conn)
                violations_before = _foreign_key_violations(conn) if backup_path is None else None
                for done, version in enumerate(steps, start=1):
                    with sanctioned_plan_write(), span(f"step_{version}"):
                        MIGRATIONS[version](conn)
                    startup_progress.mark("migrating", done=done, total=len(steps))
                conn.execute(f"PRAGMA user_version={target_version}")
                startup_progress.mark("validating")
                after_tables = _table_entries(conn)
                additive_new_tables = None
                if backup_path is not None and all(version in ADDITIVE_STEPS for version in steps):
                    old_names = {name for name, _sql, _rootpage in before_tables}
                    additive_new_tables = sorted(
                        name for name, _sql, _rootpage in after_tables if name not in old_names
                    )
                _validate(
                    conn,
                    _changed_tables(before_tables, after_tables),
                    violations_before,
                    backup_path,
                    additive_new_tables,
                )
            except BaseException as error:
                # Only claim a backup that exists. The failure can now come from
                # the room check *before* any copy is made, and an in-memory
                # database never has one -- naming a path of `None` hands an
                # operator false recovery state at exactly the wrong moment.
                recovery = (
                    f" A pre-migration backup is at {backup_path}."
                    if backup_path is not None
                    else " No pre-migration backup was written."
                )
                raise MigrationError(
                    f"migration {current} -> {target_version} rolled back, database"
                    f" unchanged: {error}.{recovery}"
                ) from error
    finally:
        conn.execute(f"PRAGMA busy_timeout={previous_busy_timeout}")
        if foreign_keys_were_on:
            conn.execute("PRAGMA foreign_keys=ON")

    log.info("Schema migrated %d -> %d", current, target_version)
    source = _connection_database_path(conn)
    if backup_path is not None and source is not None:
        try:
            _prune_backups(source, backup_path)
        except OSError as error:
            log.warning("Pre-migration backup pruning failed: %s", error)
    return MigrationResult(True, current, target_version, backup_path)
