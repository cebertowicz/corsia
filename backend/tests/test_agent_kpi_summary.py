"""``summary=true`` on the agent KPI read: each KPI's current and last complete period, small enough to read."""
from __future__ import annotations

import json

import pytest

from infra.database import get_db
from tests.test_agent_kpi_api import client, definition, fact, item, read, stored  # noqa: F401 - fixture
from tests.test_measurement_api import _seed_thread
from tools.corsia_api import MAX_RESPONSE_BYTES, ApiCallError, _scope, call_application

PERIOD_FIELDS = ("period", "value", "n", "unknown", "status", "reason", "partial")


async def _call(app, query):
    scope, payload = _scope("GET", "/api/measurement/agent-kpis", query, None)
    return await call_application(app, scope, payload, "steve", "owner")


@pytest.mark.asyncio
@pytest.mark.parametrize("grain", ["days", "weeks"])
async def test_the_short_form_fits_where_the_whole_answer_is_refused(client, grain):  # noqa: F811
    from main import app

    _, path = client
    db = get_db()
    definition(db, path, "event", "demo.done", {"attributes": {}})
    for index in range(33):
        definition(db, path, "kpi", f"made_up_measure_{index:02}",
                   {"formula": "count", "num": {"event": "demo.done"}, "min_n": 1})
    for version in range(60):
        fact(db, "demo.done", 1 + version % 20, {"n": version, "workflow_version": f"{version:040x}"})
    db.commit()
    db.close()
    query = {"project": "p", "agent": "owner", "timezone": "UTC", "grain": grain}

    with pytest.raises(ApiCallError, match="Response exceeds the native tool size limit"):
        await _call(app, query)
    result = await _call(app, {**query, "summary": True})

    assert result["status"] == 200
    assert len(result["data"]["kpis"]) == 33
    size = len(json.dumps(result["data"], separators=(",", ":")).encode())
    print(f"short form, {grain}: {size} bytes")
    assert size < MAX_RESPONSE_BYTES


def _seed_formulas(path):
    db = get_db()
    definition(db, path, "event", "demo.done", {"attributes": {}})
    definition(db, path, "event", "demo.stock", {"attributes": {}})
    done = {"event": "demo.done"}
    for name, spec in {
        "items": {"formula": "count", "num": done},
        "late": {"formula": "ratio", "num": {**done, "where": {"kind": "late"}}, "den": done},
        "middle": {"formula": "percentile", "num": {**done, "attr": "n", "p": 50}},
        "held": {"formula": "level", "num": {"event": "demo.stock", "sum": "amount", "per": ["shelf"]}},
        "first_seen_keys": {"formula": "count", "num": {**done, "first": ["key"]}},
        "unfit": {"formula": "nonsense", "num": done},
    }.items():
        definition(db, path, "kpi", name, {"min_n": 1, **spec})
    # Key "old" is first seen before either period read, so its later rows must not count again.
    for index, (day, key, kind) in enumerate(((2, "old", "late"), (13, "old", "ok"), (14, "b", "late"),
                                              (19, "old", "ok"), (19, "c", "late"), (20, "d", "ok"))):
        fact(db, "demo.done", day, {"n": index, "key": key, "kind": kind})
    # Shelf "back" was last counted before either period read.
    for day, shelf, amount in ((2, "back", 40), (14, "front", 2), (20, "front", 3)):
        stored(db, "demo.stock", f"demo.stock:{day}:{shelf}", f"2026-01-{day:02d}T12:00:00+00:00",
               {"shelf": shelf, "amount": amount})
    db.commit()
    db.close()


@pytest.mark.parametrize("grain", ["days", "weeks"])
def test_every_short_figure_is_the_whole_answers_figure(client, grain):  # noqa: F811
    http, path = client
    _seed_formulas(path)
    whole, short = read(http, grain=grain), read(http, grain=grain, summary="true")

    assert short["scope"] == whole["scope"]
    assert [row["name"] for row in short["kpis"]] == [row["name"] for row in whole["kpis"]]
    for row, full in zip(short["kpis"], whole["kpis"], strict=True):
        assert set(row) == {"name", "definition_version", "workflow", "current", "last_complete"}
        assert (row["definition_version"], row["workflow"]) == (full["definition_version"], full["workflow"])
        for key, index in (("current", -1), ("last_complete", -2)):
            expected = full["periods"][index]
            assert row[key] == {field: expected[field] for field in PERIOD_FIELDS if field in expected}
    # A shelf seen only before the periods read is unknown, never forgotten.
    assert (item(short, "held")["current"]["value"], item(short, "held")["current"]["unknown"]) == (3, 1)
    # Only the keys first seen in the current period count: "d" by day; "c" and "d" by week.
    assert item(short, "first_seen_keys")["current"]["value"] == (1 if grain == "days" else 2)
    assert item(short, "unfit")["current"]["reason"]


@pytest.mark.parametrize("grain", ["days", "weeks"])
def test_the_answer_without_summary_is_unchanged(client, grain):  # noqa: F811
    http, path = client
    _seed_formulas(path)
    whole = read(http, grain=grain)

    assert read(http, grain=grain, summary="false") == whole
    for row in whole["kpis"]:
        assert set(row) == {"name", "definition_version", "spec", "workflow", "versions", "periods"}
        assert len(row["periods"]) > 2


def test_an_agent_with_no_project_answers_at_all_projects(client):  # noqa: F811
    http, path = client
    db = get_db()
    _seed_thread(db, "loose", agent=True)
    definition(db, path, "event", "demo.done", {"attributes": {}}, owner="loose")
    definition(db, path, "kpi", "items", {"formula": "count", "num": {"event": "demo.done"}, "min_n": 1},
               owner="loose")
    fact(db, "demo.done", 13, {}, agent="loose", project=None)
    db.commit()
    db.close()

    result = read(http, project="all", agent="loose", summary="true")

    assert item(result, "items")["last_complete"]["value"] == 1
