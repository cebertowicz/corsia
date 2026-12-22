"""Whether a plan's usage gaps could still hide priced dollars, judged by the model.

A plan task's dollar figure says "at least" only when some of its dollars are
unknown. A call on a model with no API price (a local model) can never add
dollars, so its usage-recording failure -- and a settled Turn on such a model
that holds no measurement -- leaves the dollars exact. This module answers that
question for the two kinds of gap ``node_cost`` and ``commitment_cost``
publish, through the one pricing rule a priced read shares
(``core.measurement_pricing.is_unpriced``). Every read stays batched -- a
fixed handful of chunked ``IN (...)`` queries per projection -- and runs only
when the projection holds gaps to judge, never one query per node, event or
Turn.
"""

from __future__ import annotations

from collections.abc import Callable

from core.cost_identity import IdentityResolver, identity_columns, identity_join
from core.measurement_pricing import endpoint_listings, is_unpriced
from infra.packed_rows import fetch_all
from infra.turn_usage_receipts import _receipt_id

#: Ids per ``IN (...)`` query, the bound ``node_cost`` chunks its own lists on.
_ID_CHUNK = 400


class _Priceless:
    """The pricing rule over one connection's endpoint listings, read at most once."""

    def __init__(self, db) -> None:
        self._db = db
        self._listings = None

    def __call__(self, model: str) -> bool:
        if self._listings is None:
            self._listings = endpoint_listings(self._db)
        return is_unpriced(model, self._listings)


def node_failures(connection, rows_in: Callable, node_ids: list[str]) -> dict[str, tuple[int, int]]:
    """Each node's ``(all, priceable)`` usage-recording failure counts."""
    return _split(connection, rows_in(
        connection,
        """SELECT node_id AS owner,
                  json_extract(payload_json,'$.turn_id') AS turn_id,
                  json_extract(payload_json,'$.usage_key') AS usage_key
           FROM plan_node_events
           WHERE event='usage_recording_failed' AND node_id IN ({marks})""",
        node_ids,
    ))


def commitment_failures(db, marks: str, params: tuple) -> dict[str, tuple[int, int]]:
    """Each commitment's ``(all, priceable)`` usage-recording failure counts.

    Calls that began but could not be recorded: a defect, so no total is
    silently short, while the priceable count says which of them could still
    hide dollars.
    """
    return _split(db, fetch_all(
        db,
        f"""SELECT n.commitment_id AS owner,
                   json_extract(e.payload_json,'$.turn_id') AS turn_id,
                   json_extract(e.payload_json,'$.usage_key') AS usage_key
            FROM plan_node_events e JOIN plan_nodes n ON n.id=e.node_id
            WHERE e.event='usage_recording_failed'
              AND n.commitment_id IN ({marks})""",
        params,
    ))


def _split(db, rows) -> dict[str, tuple[int, int]]:
    """``{owner: (all, priceable)}`` over event rows naming their owner, Turn and call.

    A failure is left out of ``priceable`` only when its own ledger row -- the
    one its receipt id names -- carries a model with no API price. With no row,
    no Turn or call id in the payload, or a model the catalog cannot resolve,
    the failure may still hide dollars and counts. The failed call's model is
    never guessed from its Turn or thread: a checkpoint writer can run on a
    different model from its Turn.
    """
    counts: dict[str, list[int]] = {}
    keyed: list[tuple[str, str]] = []
    for row in rows:
        owner = str(row["owner"])
        pair = counts.setdefault(owner, [0, 0])
        pair[0] += 1
        turn_id, usage_key = row["turn_id"], row["usage_key"]
        if turn_id is None or usage_key is None:
            pair[1] += 1
        else:
            keyed.append((owner, _receipt_id(str(turn_id), str(usage_key))))
    if keyed:
        priceless = _Priceless(db)
        models = _ledger_models(db, {identity for _, identity in keyed})
        for owner, identity in keyed:
            model = models.get(identity)
            if model is None or not priceless(model):
                counts[owner][1] += 1
    return {owner: (pair[0], pair[1]) for owner, pair in counts.items()}


def _chunked_rows(db, sql: str, ids: list[str]) -> list:
    found: list = []
    for start in range(0, len(ids), _ID_CHUNK):
        chunk = ids[start:start + _ID_CHUNK]
        found.extend(fetch_all(
            db, sql.format(marks=",".join("?" for _ in chunk)), chunk,
        ))
    return found


def _ledger_models(db, identities: set[str]) -> dict[str, str]:
    """Each existing ledger row's resolved model, keyed by its row id."""
    models: dict[str, str] = {}
    resolve = IdentityResolver(db)
    for row in _chunked_rows(
        db,
        f"""SELECT u.id AS id,{identity_columns('u')} FROM llm_usage u
            {identity_join('u')} WHERE u.id IN ({{marks}})""",
        sorted(identities),
    ):
        models[str(row["id"])] = resolve(dict(row)).key
    return models


def unpriced_turns(db, turn_ids: set[str]) -> set[str]:
    """The named Turns' ids whose model can carry no API price.

    A settled Turn on such a model that holds no measurement leaves its
    commitment's dollars exact at zero: the Turn could never add priced
    dollars. Its tokens stay unknown whatever the model.
    """
    unpriced: set[str] = set()
    if not turn_ids:
        return unpriced
    priceless = _Priceless(db)
    resolve = IdentityResolver(db)
    for row in _chunked_rows(
        db,
        f"""SELECT t.id AS id,{identity_columns('t')} FROM active_turns t
            {identity_join('t')} WHERE t.id IN ({{marks}})""",
        sorted(turn_ids),
    ):
        if priceless(resolve(dict(row)).key):
            unpriced.add(str(row["id"]))
    return unpriced