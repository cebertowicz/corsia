"""The boundary's worker-attachment operations: who reviews a step, and of what.

``attach_spawned_thread`` hands a review over and ``replace_spawned_thread`` stands a
new reviewer in its place, so both put the work in front of a reviewer. That is what
a step its settle script settles must not do without naming the version the script
checks (``review_settle_script.require_step_version``); the third way a review
restarts - the author's ``reject`` - holds the same rule in ``plans.rejection``,
where the revision is attached.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import plans.boundary_fields as fields
import plans.mutations as mutations
from prompts import plan_wakes as wakes

#: The operations that move a step's worker, and with it its review, to a thread.
WORKER_OPERATIONS = frozenset({"attach_spawned_thread", "replace_spawned_thread"})


def dispatch(operation: str, node_id: str, params: dict[str, Any], common: dict, db):
    """Attach or replace the worker, naming the version a script-settled review checks."""
    from plans import review_settle_script

    version = review_settle_script.require_step_version(
        db, node_id, fields.optional_text(params, "version"),
    )
    if operation == "attach_spawned_thread":
        return mutations.attach_spawned_thread(
            node_id, fields.text(params, "spawned_thread_id"), version=version,
            **fields.expected(params), **common,
        )
    return _replace_worker(node_id, params, common, version=version)


def _replace_worker(
    node_id: str, params: dict[str, Any], common: dict, *, version: str | None,
) -> dict:
    """Replace a step's worker; name the old worker's own workers left running."""
    result = mutations.replace_spawned_thread(
        node_id, fields.text(params, "spawned_thread_id"), version=version,
        **fields.expected(params), **common,
    )
    reply: dict = {"node": asdict(result.node)}
    if result.replaced is not None:
        reply["replaced_worker"] = result.replaced
        notice = wakes.REPLACE_OLD_WORKER.format(thread=result.replaced)
        if result.stranded:
            reply["stranded_workers"] = result.stranded
            notice += wakes.REPLACE_STRANDED.format(threads=", ".join(result.stranded))
        reply["notice"] = notice
    return reply
