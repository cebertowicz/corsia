"""Schema 91 adds nullable author-declared plan-node size."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from tests.plan_writer_authorizer import raw_plan_seed
from tests.v041_database import fresh_database, upgraded_v041


@pytest.mark.parametrize("build", [fresh_database, upgraded_v041])
def test_a_task_size_is_optional_and_checked(build):
    insert = (
        "INSERT INTO plan_nodes (id,plan_id,order_key,kind,title,acceptance_criteria,commitment_id,created_at,updated_at,size) "
        "VALUES (?,'p',0,'task','T','Done',?,'t','t',?)"
    )
    with closing(build()) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        with raw_plan_seed(db):
            db.execute("INSERT INTO plans (id,owner_kind,owner_id,created_at,updated_at) VALUES ('p','thread','o','t','t')")
            db.execute(insert, ("sized", "sized", "XL"))
            db.execute(insert, ("unsized", "unsized", None))
        with pytest.raises(sqlite3.IntegrityError, match="size"):
            with raw_plan_seed(db):
                db.execute(insert, ("invalid", "invalid", "huge"))
