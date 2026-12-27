"""Schema v17 gives a queued input the continuation condition it was collected for.

A plan wake is appended while its source still describes work that can move, and
the condition proving that was checked once and thrown away. v17 stores it on
the input itself, so the Turn that would claim the wake can judge it again. The
column sits outside the payload FIFO admission compares for duplicate identity,
so a redelivery of the same input is still the same input.
"""

from __future__ import annotations

import json
import sqlite3

import pytest
from tests.v041_database import fresh_database, upgraded_v041

_QUEUED = (
    "INSERT INTO messages "
    "(id,thread_id,role,content,created_at,delivery_state,input_order,"
    " delivery_intent,target_execution_epoch,target_model) "
    "VALUES (?,'owner','system','wake','t','queued',?,'apply_now',0,'m')"
)


def test_fresh_schema_is_current_version() -> None:
    from infra.schema import SCHEMA_VERSION

    assert SCHEMA_VERSION == 237


@pytest.mark.parametrize("build", [fresh_database, upgraded_v041])
def test_the_column_holds_a_condition_object_and_refuses_anything_else(build) -> None:
    db = build()
    try:
        db.execute("INSERT INTO threads (id,user_id,created_at,updated_at) VALUES ('owner','user-1','t','t')")
        db.execute(_QUEUED, ("input-2", 2))
        db.execute(
            "UPDATE messages SET continuation_condition=? WHERE id='input-2'",
            (json.dumps({"kind": "t0_liveness", "subject_id": "wake-1"}),),
        )

        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "UPDATE messages SET continuation_condition='[]' WHERE id='input-2'",
            )
    finally:
        db.close()
