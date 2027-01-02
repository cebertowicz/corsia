"""Publish ordered live-write evidence off the lane, with one application commit."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Set
from dataclasses import replace
import logging

from doceditor import comments, comment_anchoring, comment_snapshots, health_records, snapshot_reanchor, typed_places
from doceditor.feedback_edit_discard import discard_new_edit_item
from doceditor.live_publication_record import OwedPublication, Publication
from doceditor.live_store import LiveStore, StoreRefused
from doceditor.live_failure_budget import FailureBudget
from doceditor.live_text import clone
from infra.database import get_db, write_transaction
from registry import service, write_preparation
from registry.identity_metadata import parse_metadata
from registry.registration_origin import RegistrationOrigin
from registry.shared_document_events import (
    prepare_owner_report,
    record_post_write_events,
    report_owner_write,
)

log = logging.getLogger(__name__)
_STAMP = "live_publication"
PUBLICATION_ATTEMPTS = 3


def _unplaced_sources(db, artifact_id: str, before: str, after: str, publication: Publication,
                      state: bytes | None) -> tuple[dict[str, tuple], set[str], dict[str, dict], set[str]]:
    """Capture anchor state and find sources whose text does not survive publication.

    Also the typed places to keep for those, and the comments whose typed place is over because their own words are
    placed again (``doceditor.typed_places``).
    """
    rows = [dict(row) for row in db.execute(
        'SELECT * FROM doc_comments WHERE artifact_id=? AND parent_id IS NULL AND review=0', (artifact_id,))]
    places = typed_places.read(db, artifact_id)
    versions = comment_snapshots.read_many(db, (row['snapshot_id'] for row in [*rows, *places.values()]
                                                if row.get('snapshot_id') is not None))
    versions[-1] = before
    candidates = []
    expected = {row['id']: (row.get('snapshot_id'), *(row.get(field) for field in snapshot_reanchor._ANCHOR_FIELDS))
                for row in rows}
    for row in rows:
        if row['parent_id'] or row['review'] or not row['anchor_text']:
            continue
        if row.get('snapshot_id') is None:
            if comment_snapshots.invalid_reason(before, row['from_off'], row['to_off'], row['anchor_text']) is not None:
                continue
            candidate = {**row, 'snapshot_id': -1}
        else:
            if comment_snapshots.invalid_reason(versions[row['snapshot_id']], row['from_off'], row['to_off'], row['anchor_text']) is not None:
                continue
            candidate = dict(row)
        candidates.append(candidate)
    stored = {row['id']: dict(row) for row in candidates}
    snapshot_reanchor.resolve_versioned(candidates, after, versions=versions)
    unplaced = {row['id'] for row in candidates if row.get('orphaned')}
    typed = typed_places.after_save(publication, state, [stored[identifier] for identifier in unplaced], places,
                                    before, after, versions)
    return expected, unplaced, typed, (stored.keys() & places.keys()) - unplaced


#: The columns of the root read ``register_publication`` holds for its eligibility check, after the id.
_ROOT_COLUMNS = ("snapshot_id", *snapshot_reanchor._ANCHOR_FIELDS)


def roots_that_moved(current_rows: dict, applied: list[dict]) -> set[str]:
    """The roots whose offsets a publication changed.

    ``current_rows`` is the root read ``register_publication`` already holds, shaped by ``_ROOT_COLUMNS``
    in this module, so this costs no further read. An update can also ride along because only its quote
    changed, so a root left where it was is no evidence that it kept its words at a new place and is not
    returned.
    """
    start, end = _ROOT_COLUMNS.index("from_off"), _ROOT_COLUMNS.index("to_off")
    return {row["id"] for row in applied
            if (current_rows[row["id"]][start], current_rows[row["id"]][end])
            != (row.get("from_off"), row.get("to_off"))}


def publish_one(store: LiveStore, row: OwedPublication, *, db=None,
                stopped: Callable[[], bool] = lambda: False) -> None:
    """Commit registration, exact owner events and stamp before deleting evidence."""
    if stopped():
        return
    connection = db if db is not None else get_db()
    try:
        after = str(clone(row.mirror_state)["text"])
        register_publication(row.publication, after, row.result_hash,
                             stamp={"store_id": store.store_id, "seq": row.seq}, db=connection,
                             state=row.mirror_state)
        if not stopped():
            store.delete_publication(row.seq)
    finally:
        if db is None:
            connection.close()


def _roots_not_moved_since(db, artifact_id: str, publication: Publication) -> dict[str, tuple]:
    """The document's own comments this save may still place, each with its stored place.

    A comment moved after the save took its places keeps the place the move gave it, and the next save places it.
    Called under the registration's write lock, so no move can land between this read and the writes.
    """
    shown = publication.moves or {}
    return {row[0]: tuple(row[2:]) for row in db.execute(
        f"SELECT id, anchor_moves, {', '.join(_ROOT_COLUMNS)} FROM doc_comments "
        'WHERE artifact_id=? AND parent_id IS NULL AND review=0', (artifact_id,),
    ) if row[1] <= shown.get(row[0], 0)}


def _reanchor_outcomes(current_rows: dict, applied: list[dict], gone: list[tuple],
                       typed: Set[str], lost_place: set[str]) -> list[tuple]:
    """What this save did to each root's words, for the health record.

    A root whose offsets changed kept its words at a new place; one left where it was is no evidence either
    way. A root whose words are ``gone`` is text gone, not kept. A root in ``lost_place``, which the re-anchor
    pass could not place at all, is also text gone: the pairing check left it alone, so it is recorded here from
    the version it already holds. One sitting on the words ``typed`` over its own kept its place.
    """
    placed = roots_that_moved(current_rows, applied) - {row[0] for row in gone}
    return [*gone,
            *((identifier, current_rows[identifier][0], "text_gone", "unplaced") for identifier in sorted(lost_place)),
            *((identifier, current_rows[identifier][0], "kept", None) for identifier in sorted(placed | typed))]


def register_publication(publication: Publication, text: str, result_hash: str, *,
                         stamp: dict | None, db, state: bytes | None = None) -> None:
    """Register ``text`` as written under ``publication``'s actor and decision.

    ``state`` is the document state ``text`` came from, when the store still has it.

    A person's write to a document that has an approval records a new approved version in the same
    transaction. Its copies are made first; an approval that arrives or leaves in between is retried once.
    """
    from plans import public as plans_public

    for attempt in range(2):
        prepared = plans_public.prepare_save_approval(
            publication.target_path(), text.encode("utf-8"), db=db,
        ) if publication.direct_user else None
        recorded = [False]
        try:
            _register_publication(publication, text, result_hash, stamp=stamp, db=db, state=state,
                                  approval_copy=prepared, recorded=recorded, retry=attempt > 0)
        except plans_public.ApprovalChangedDuringSave:
            if prepared is not None:
                prepared.discard()
            if attempt:
                raise
            continue
        except BaseException:
            if prepared is not None:
                prepared.discard()
            raise
        if prepared is not None and not recorded[0]:
            prepared.discard()
        return


def _register_publication(publication: Publication, text: str, result_hash: str, *, stamp: dict | None,
                          db, state: bytes | None, approval_copy, recorded: list[bool], retry: bool) -> None:
    """One registration attempt of ``register_publication``.

    With a store stamp, a row this store already published is skipped. With
    none (a damaged store's one save), the registration always runs.
    """
    path = publication.target_path()
    shared = publication.shared_target()
    owner = (shared.actor_principal if shared else None) or publication.actor
    prepared = write_preparation.prepare_file_write(str(path), owner, db=db)
    if prepared is None:
        raise ValueError("Live publication target is outside registrable roots")
    # The disk may already hold a newer write. Hash and event bytes come
    # from this row, never from the current disk or artifact metadata.
    prepared = replace(prepared, local_sha256=result_hash)
    before = str(clone(publication.prior_mirror)["text"]).encode("utf-8")
    after = text.encode("utf-8")
    artifact = service.find_file_identity(prepared.identity, db=db)
    expected, unplaced, typed, own_again = _unplaced_sources(
        db, artifact['id'], before.decode('utf-8'), text, publication, state) if artifact else ({}, set(), {}, set())
    positions, orphaned = comment_anchoring.prepare_positions(
        artifact["id"], text, db, ranges=publication.ranges) if artifact else ([], set())
    authority = publication.authority()
    payload = prepare_owner_report(authority, artifact, path=path, before=before, after=after, db=db,
                                   classification=shared.classification if shared else None)
    origin = RegistrationOrigin(**publication.origin) if publication.origin else None
    with write_transaction(db, scope="publish_live_document"):
        current = service.find_file_identity(prepared.identity, db=db)
        prior = (parse_metadata(current["metadata"]) if current else {}).get(_STAMP, {})
        published = stamp is not None and prior.get("store_id") == stamp["store_id"] \
            and prior.get("seq", 0) >= stamp["seq"]
        if not published:
            artifact = service.register_write_strict(
                owner, prepared, publication.description, origin=origin, db=db,
                actor_thread_id=publication.actor,
                metadata={"last_written_sha256": result_hash, **({_STAMP: stamp} if stamp else {})},
            )
            if publication.direct_user:
                from plans import public as plans_public
                recorded[0] = plans_public.record_saved_version(
                    db, artifact["id"], approval_copy, publication.accepted, retry=retry)
            current_rows = _roots_not_moved_since(db, artifact['id'], publication)
            eligible = {identifier for identifier, state in expected.items() if current_rows.get(identifier) == state}
            preserved = unplaced & eligible
            comment_snapshots.adopt_legacy(db, artifact["id"], before.decode("utf-8"), eligible=eligible)
            applied = [p for p in positions if p['id'] in eligible - preserved]
            if applied:
                comments.update_positions(artifact["id"], applied, db=db)
            # A quote can stop matching while its comment keeps its place. Only a comment with no place left has
            # lost its words.
            gone = [row for row in comment_snapshots.pair_published_positions(
                db, artifact["id"], text, preserve=preserved, eligible=eligible) if row[0] in orphaned]
            typed = {identifier: place for identifier, place in typed.items() if identifier in eligible}
            typed_places.save(db, typed, text)
            typed_places.drop(db, own_again & eligible)
            health_records.reanchored(db, artifact["id"], "live_edit", _reanchor_outcomes(
                current_rows, applied, gone, typed.keys(), preserved - typed.keys()))
            if shared:
                record_post_write_events(shared, artifact, before=before, after=after,
                                         actor_thread_id=publication.actor, db=db, prepared=payload)
            else:
                report_owner_write(authority, artifact, path=path, before=before, after=after,
                                   thread_id=publication.actor, db=db, prepared=payload)
            if publication.suggestion_accept:
                discard_new_edit_item(db, artifact["id"], text)
    notification = service.find_file_identity(prepared.identity, db=db)
    if notification is not None:
        service.notify_changed(notification)


class DocumentPublisher:
    """One background owner drains rows in order; failure retains them for retry."""

    def __init__(self, store: LiveStore):
        self.store = store
        self.task: asyncio.Task | None = None
        self.retry: asyncio.TimerHandle | None = None
        self.delay = 1.0
        self.closed = False
        self.stop_cause: StoreRefused | None = None
        self.requested = False
        self.drained = False
        self.blocked = lambda kind, message, provenance: None
        self.on_drained: Callable[[], None] = lambda: None
        self.budget = FailureBudget(store, "publication_failed", PUBLICATION_ATTEMPTS,
                                    lambda kind, message, provenance: self.blocked(kind, message, provenance))
        # Set and replaced whenever a row drains or the budget blocks; writes waiting
        # for a drain wake on it instead of polling.
        self.changed = asyncio.Event()

    def _signal(self) -> None:
        self.changed.set()
        self.changed = asyncio.Event()

    def require_running(self) -> None:
        """A permanent stop cannot present its retained debt as a healthy drain."""
        if not self.closed:
            return
        if self.stop_cause is not None:
            raise self.stop_cause
        from doceditor.document_save import DocumentSaveError
        raise DocumentSaveError("publication_failed", "Live updates couldn't be shared for this document.")

    async def retry_blocked(self) -> None:
        """Only an explicit Retry resets the durable failure budget."""
        self.require_running()
        await self.budget.clear()
        self.delay = 1.0
        self.notify()

    def notify(self) -> None:
        """Schedule publication without extending an operation or its Stop join."""
        if self.closed:
            return
        self.requested = True
        self.drained = False
        if self.retry:
            self.retry.cancel()
            self.retry = None
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._drain())
            # The lifetime owner may retire a stopped idle publisher only after join.
            self.task.add_done_callback(lambda task: self.on_drained())

    async def _drain(self) -> None:
        try:
            while not self.closed:
                self.requested = False
                if await self.budget.blocked_reason():
                    return
                row = await asyncio.to_thread(self.store.next_publication)
                if row is None:
                    if self.requested:
                        continue
                    self.delay = 1.0
                    self.drained = True
                    self.on_drained()
                    return
                if self.closed:
                    return
                await asyncio.to_thread(publish_one, self.store, row, stopped=lambda: self.closed)
                if self.closed:
                    return
                self._signal()
                await self.budget.clear()
        except Exception as error:
            log.warning("Live document publication remains owed", exc_info=True)
            if self.closed:
                return
            from doceditor.live_admission import falls_back_to_plain, store_refusal
            if isinstance(error, StoreRefused) and falls_back_to_plain(store_refusal(error).kind):
                # Even readable meta must stay untouched once any store page is damaged.
                self.stop(error)
                return
            reason = await self.budget.record(error)
            if reason:
                self._signal()
            elif not self.closed:
                self.retry = asyncio.get_running_loop().call_later(self.delay, self.notify)
                self.delay *= 2

    def stop(self, cause: StoreRefused | None = None) -> None:
        """Stop new publication immediately; an in-flight registration still needs joining."""
        if cause is not None and self.stop_cause is None:
            self.stop_cause = cause
        self.closed = True
        if self.retry:
            self.retry.cancel()
            self.retry = None
        self._signal()

    async def close(self) -> None:
        """Stop the retry timer and finish any transaction already started."""
        self.stop()
        if self.task:
            await asyncio.shield(self.task)
