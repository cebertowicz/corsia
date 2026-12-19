"""The Workflows table: each row reads what its opened workflow reads, pages in the section's order, and prices
only the window's runs on the page asked for.

The seed and the pinned clock are ``tests.test_measurement_workflows``'s, so a row is checked against the same
entry those tests check field by field.
"""
from __future__ import annotations

import pytest

from api.measurement_workflow_table import ROW_MEASURES
from core.measurement_scope import MeasurementScope
from tests.plan_writer_authorizer import raw_plan_seed
from tests.test_measurement_workflows import (  # noqa: F401  (fixtures)
    CLOSE, INVOICE, NOW, V3, db, end_run, measured_owners, read, rows_by_id, seed, step, table, usage,
)
from tests.test_workflow_verdict_read import LOCAL_MODEL, correction

REVIEW = "close-review"

_SCOPES = (
    MeasurementScope("all", None), MeasurementScope("alpha", None),
    MeasurementScope("alpha", "root"), MeasurementScope("alpha", "billing"),
)


@pytest.mark.parametrize("scope", _SCOPES, ids=lambda scope: f"{scope.project}-{scope.agent}")
def test_every_row_reads_what_its_opened_workflow_reads(db, scope) -> None:
    seed()
    rows = table(scope)
    opened = read(scope)
    assert rows["workflows"], "the seed has runs in every scope, so an empty table proves nothing"
    assert [row["ref"] for row in rows["workflows"]] == [entry["ref"] for entry in opened["workflows"]]
    assert rows["total"] == len(rows["workflows"]) and rows["next_offset"] is None
    for row, entry in zip(rows["workflows"], opened["workflows"]):
        assert row["name"] == entry["name"] and row["owner"] == entry["owner"]
        assert row["verdict"] == entry["verdict"]
        assert row["runs"] == len(entry["runs"])
        assert row["history_runs"] == len(entry["history"])
        assert row["versions"] == len(entry["versions"])
        assert row["version"] == {key: entry["versions"][-1][key] for key in ("id", "label", "started")}
        assert row["measures"] == {key: entry["measures"][key] for key in ROW_MEASURES}
        costs = [run["cost"] for run in entry["runs"]]
        assert row["cost_partial"] == (any(run["cost_without_local"] for run in entry["runs"]) or (
            None in costs and any(cost is not None for cost in costs)))


def test_a_run_priced_without_its_local_calls_marks_the_rows_cost_as_priced_calls_only(db) -> None:
    """A local call has no list price, so a mixed run's dollars cover its priced calls only. The row keeps
    those dollars and carries the same marker a row with an unpriced run carries."""
    from infra.database import get_db

    seed()
    before = {row["ref"]: row for row in table()["workflows"]}
    assert before[CLOSE]["cost_partial"] is False, "every close run is priced, so the marker must come from the local call"
    connection = get_db()
    try:
        usage(connection, "u-a-local", "a-gather", "2026-10-07T09:25:00Z", model=LOCAL_MODEL, manifest=None)
        connection.commit()
    finally:
        connection.close()
    after = {row["ref"]: row for row in table()["workflows"]}
    assert after[CLOSE]["cost_partial"] is True
    assert after[CLOSE]["measures"]["cost"] == before[CLOSE]["measures"]["cost"]  # the local call adds no dollars
    opened = rows_by_id(read())
    assert opened["close-v3-a"]["cost_without_local"] is True and opened["close-v3-a"]["cost"] is not None
    assert opened["close-v4-c"]["cost_without_local"] is False


def test_the_table_pages_in_the_section_order(db) -> None:
    seed()
    whole = table()
    assert [row["ref"] for row in whole["workflows"]] == [CLOSE, INVOICE]
    first = table(limit=1)
    assert (first["total"], first["offset"], first["next_offset"]) == (2, 0, 1)
    assert first["workflows"] == whole["workflows"][:1]
    second = table(offset=first["next_offset"], limit=1)
    assert (second["total"], second["offset"], second["next_offset"]) == (2, 1, None)
    assert second["workflows"] == whole["workflows"][1:]
    past = table(offset=5)
    assert past["workflows"] == [] and past["total"] == 2 and past["next_offset"] is None
    assert past["coverage"] == whole["coverage"]


def test_a_scope_with_no_runs_reports_the_page_it_was_asked_for(db) -> None:
    empty = table(offset=5, limit=3)
    assert (empty["workflows"], empty["total"], empty["offset"], empty["next_offset"]) == ([], 0, 5, None)


def test_only_the_window_runs_on_the_page_are_priced(db, monkeypatch) -> None:
    """Pricing walks each run's chains; the table prices nothing outside the window or the page."""
    from core import workflow_verdict_read

    seed()
    priced: list[set[str]] = []
    real = workflow_verdict_read.price_snapshot

    def spy(connection, snapshot, **among):
        priced.append({run.run_id for history in snapshot.workflows for run in history.runs})
        return real(connection, snapshot, **among)

    monkeypatch.setattr(workflow_verdict_read, "price_snapshot", spy)
    window_close = {run["run_id"] for run in read()["workflows"][0]["runs"]}
    history_close = {run["run_id"] for run in read()["workflows"][0]["history"]}
    assert window_close < history_close, "the seed has runs before the window, so equal sets prove nothing"
    priced.clear()
    table(limit=1)
    assert priced == [window_close]


def nest_a_run_of_another_workflow() -> None:
    """A run of a second workflow inside the clean version 3 close run, in the same plan, with its own priced
    call and a correction of its own: it is its own run, so neither may reach the close run's figures."""
    from infra.database import get_db

    db = get_db()
    try:
        with raw_plan_seed(db):
            db.execute("INSERT INTO plan_nodes (id,plan_id,parent_id,order_key,kind,title,acceptance_criteria,state,"
                       "size,workflow_ref,workflow_version,commitment_id,requirements_revision,revision,created_at,"
                       "updated_at) VALUES ('review-1','plan-root','close-v3-d',2,'phase','Run close-review',"
                       "'Run recorded','accepted','M',?,?,'review-1',1,1,'2026-10-16T09:35:00Z',"
                       "'2026-10-19T00:00:00Z')", (REVIEW, V3))
        step(db, "r-check", "plan-root", "review-1", "check", title="Check the close", workflow=REVIEW,
             created="2026-10-16T09:40:00Z", ended="2026-10-16T09:50:00Z")
        usage(db, "u-r-check", "r-check", "2026-10-16T09:45:00Z")
        end_run(db, "r-check", "accepted")
        correction(db, "msg-r", "r-check", at="2026-10-17T10:00:00Z")
        db.commit()
    finally:
        db.close()


def test_a_nested_run_of_another_workflow_never_reaches_the_run_around_it(db) -> None:
    """Each page and each opened workflow is priced and read as one part of the whole scope, so the run around a
    nested run reads what it read before the nested run existed, on every page size."""
    from dataclasses import replace

    from core.workflow_verdict_read import price_snapshot, read_snapshot
    from infra.database import get_db

    seed()
    before_rows = table(limit=1)["workflows"]
    before_run = rows_by_id(table(workflow=CLOSE))["close-v3-d"]
    nest_a_run_of_another_workflow()

    # The nested call would land on the close run if the page were priced alone, so the seed sees the mechanism.
    connection = get_db()
    try:
        alone = read_snapshot(connection, now=NOW, workflow_refs=[CLOSE])
        alone = replace(alone, workflows=tuple(replace(history, runs=tuple(
            run for run in history.runs if run.run_id == "close-v3-d")) for history in alone.workflows),
            plans={}, reached=frozenset())
        unbounded = next(run for history in price_snapshot(connection, alone).workflows for run in history.runs)
    finally:
        connection.close()
    assert unbounded.cost and unbounded.cost > before_run["cost"]

    for limit in (1, 2, 25):
        page = table(limit=limit)["workflows"]
        assert page[0] == before_rows[0], f"limit={limit}"
    after_run = rows_by_id(table(workflow=CLOSE))["close-v3-d"]
    for key in ("cost", "corrections", "caught"):
        assert after_run[key] == before_run[key], key
    nested = rows_by_id(table(workflow=REVIEW))["review-1"]
    assert nested["cost"] and nested["cost"] > 0 and nested["corrections"] == 1


def test_an_opened_workflow_the_scope_never_ran_is_empty(db) -> None:
    seed()
    assert table(MeasurementScope("alpha", "billing"), workflow=CLOSE)["workflows"] == []
    assert "coverage" not in table(workflow=CLOSE)
