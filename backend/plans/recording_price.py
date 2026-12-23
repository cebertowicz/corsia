"""Whether a plan's usage gaps could still hide priced dollars, judged by the model.

A plan task's dollar figure says "at least" only when some of its dollars are
unknown. A call on a model with no API price (a local model) can never add
dollars, so a gap in its measurement leaves the dollars exact. Three kinds of
gap ask: a usage-recording failure, a call whose receipt is not in the ledger
yet, and a settled Turn that holds no measurement. All are judged here through
the one pricing rule a priced read shares
(``core.measurement_pricing.is_unpriced``).

One ``GapPrices`` serves one projection, so each distinct model is looked up
once however many gaps, and kinds of gap, name it. Reads stay batched, and
none is made for a projection that holds no gap.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from core.cost_identity import IdentityResolver, identity_columns, identity_join
from core.measurement_pricing import endpoint_listings, is_unpriced
from infra.packed_rows import fetch_all
from infra.turn_usage_receipts import _receipt_id
from infra.turn_usage_remainder import CallModel


class GapPrices:
    """Judges one projection's gaps over one connection.

    ``rows_in`` is ``node_cost._rows_in``, the chunked ``IN (...)`` read both
    projections use.
    """

    def __init__(self, db, rows_in: Callable) -> None:
        self._db = db
        self._rows_in = rows_in
        self._resolve = IdentityResolver(db)
        self._listings: Mapping[str, str] | None = None

    def _is_unpriced(self, row: Mapping[str, Any]) -> bool:
        """Whether a row carrying ``identity_columns`` names a model with no API price."""
        if self._listings is None:
            self._listings = endpoint_listings(self._db)
        return is_unpriced(self._resolve(row).key, self._listings)

    def unpriced_models(self, models: Iterable[CallModel]) -> set[CallModel]:
        """Those of ``models`` that can carry no API price.

        Each is resolved as its ledger row will be: by the model the call names
        and the context manifest it ran under.
        """
        wanted = set(models)
        manifests = {
            str(row["id"]): dict(row) for row in self._rows_in(
                self._db,
                """SELECT id,harness AS manifest_harness,resolved_model AS manifest_model,
                          resolved_model_source AS manifest_source
                   FROM context_manifests WHERE id IN ({marks})""",
                sorted({call.manifest_id for call in wanted if call.manifest_id}),
            )
        }
        return {
            call for call in wanted
            if self._is_unpriced({**manifests.get(call.manifest_id or "", {}), "model": call.model})
        }

    def node_failures(self, node_ids: list[str]) -> dict[str, tuple[int, int]]:
        """Each node's ``(all, priceable)`` usage-recording failure counts."""
        return self._split(self._rows_in(
            self._db,
            """SELECT node_id AS owner,
                      json_extract(payload_json,'$.turn_id') AS turn_id,
                      json_extract(payload_json,'$.usage_key') AS usage_key
               FROM plan_node_events
               WHERE event='usage_recording_failed' AND node_id IN ({marks})""",
            node_ids,
        ))

    def commitment_failures(self, commitment_ids: list[str]) -> dict[str, tuple[int, int]]:
        """Each commitment's ``(all, priceable)`` usage-recording failure counts.

        Calls that began but could not be recorded: a defect, so no total is
        silently short, while the priceable count says which of them could
        still hide dollars. One statement, as ``commitment_cost`` reads each fact.
        """
        marks = ",".join("?" for _ in commitment_ids)
        return self._split(fetch_all(
            self._db,
            f"""SELECT n.commitment_id AS owner,
                      json_extract(e.payload_json,'$.turn_id') AS turn_id,
                      json_extract(e.payload_json,'$.usage_key') AS usage_key
               FROM plan_node_events e JOIN plan_nodes n ON n.id=e.node_id
               WHERE e.event='usage_recording_failed'
                 AND n.commitment_id IN ({marks})""",
            tuple(commitment_ids),
        ))

    def _split(self, rows) -> dict[str, tuple[int, int]]:
        """``{owner: (all, priceable)}`` over event rows naming their owner, Turn and call.

        A failure is left out of ``priceable`` only when its own ledger row --
        the one its receipt id names -- carries a model with no API price. With
        no row, no Turn or call id in the payload, or a model the catalog
        cannot resolve, the failure may still hide dollars and counts. The
        failed call's model is never guessed from its Turn or thread: a
        checkpoint writer can run on a different model from its Turn.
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
        unpriced = {
            str(row["id"]) for row in self._rows_in(
                self._db,
                f"""SELECT u.id AS id,{identity_columns('u')} FROM llm_usage u
                    {identity_join('u')} WHERE u.id IN ({{marks}})""",
                sorted({identity for _, identity in keyed}),
            ) if self._is_unpriced(dict(row))
        }
        for owner, identity in keyed:
            counts[owner][1] += identity not in unpriced
        return {owner: (pair[0], pair[1]) for owner, pair in counts.items()}
