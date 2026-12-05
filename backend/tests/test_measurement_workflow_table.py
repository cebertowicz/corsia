"""The Workflows table: each row reads what its opened workflow reads, pages in the section's order, and prices
only the window's runs on the page asked for.

The seed and the pinned clock are ``tests.test_measurement_workflows``'s, so a row is checked against the same
entry those tests check field by field.
"""
from __future__ import annotations

import pytest

from api.measurement_workflow_table import ROW_MEASURES
from core.measurement_scope import MeasurementScope
from tests.test_measurement_workflows import (  # noqa: F401  (fixtures)
    CLOSE, INVOICE, NOW, db, measured_owners, read, seed, table,
)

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
        assert row["cost_partial"] == (None in costs and any(cost is not None for cost in costs))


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


def test_only_the_window_runs_on_the_page_are_priced(db, monkeypatch) -> None:
    """Pricing walks each run's chains; the table prices nothing outside the window or the page."""
    from core import workflow_verdict_read

    seed()
    priced: list[set[str]] = []
    real = workflow_verdict_read.price_snapshot

    def spy(connection, snapshot):
        priced.append({run.run_id for history in snapshot.workflows for run in history.runs})
        return real(connection, snapshot)

    monkeypatch.setattr(workflow_verdict_read, "price_snapshot", spy)
    window_close = {run["run_id"] for run in read()["workflows"][0]["runs"]}
    history_close = {run["run_id"] for run in read()["workflows"][0]["history"]}
    assert window_close < history_close, "the seed has runs before the window, so equal sets prove nothing"
    priced.clear()
    table(limit=1)
    assert priced == [window_close]


def test_an_opened_workflow_the_scope_never_ran_is_empty(db) -> None:
    seed()
    assert table(MeasurementScope("alpha", "billing"), workflow=CLOSE)["workflows"] == []
    assert "coverage" not in table(workflow=CLOSE)
