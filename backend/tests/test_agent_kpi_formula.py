"""Formula and event selection behavior for declared KPIs."""
from datetime import datetime, timezone

import pytest

from core.agent_kpi_formula import evaluate
from core.agent_kpi_operands import Event, matches_where, select
from core.workflow_builtin_operands import Value


def event(name, day, **attrs):
    return Event(name, datetime(2026, 1, day, tzinfo=timezone.utc), attrs, attrs.get("subject"), attrs.get("version"), "Observed")


START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 2, 1, tzinfo=timezone.utc)


def test_latest_and_first_use_source_time_not_arrival_order():
    rows = [event("label", 5, key="a", v="new"), event("label", 2, key="a", v="old")]
    assert select({"event": "label", "latest": ["key"]}, rows)[0].attrs["v"] == "new"
    assert select({"event": "label", "first": ["key"]}, rows)[0].attrs["v"] == "old"


def test_latest_counts_a_relabelled_item_only_under_its_current_value():
    rows = [event("label", 2, key="a", cause="unknown"), event("label", 5, key="a", cause="missed-test"),
            event("label", 3, key="b", cause="unknown")]
    assert [row.attrs["key"] for row in select({"event": "label", "where": {"cause": "unknown"}, "latest": ["key"]}, rows)] == ["b"]
    assert [row.attrs["key"] for row in select({"event": "label", "where": {"cause": "missed-test"}, "latest": ["key"]}, rows)] == ["a"]


def test_first_reads_the_earliest_row_that_qualifies():
    rows = [event("comment", 2, key="a", reviewer="no"), event("comment", 5, key="a", reviewer="yes", v="review")]
    assert select({"event": "comment", "where": {"reviewer": "yes"}, "first": ["key"]}, rows)[0].attrs["v"] == "review"


@pytest.mark.parametrize("attrs,present", [({}, False), ({"id": None}, False), ({"id": ""}, False), ({"id": "a"}, True)])
def test_presence(attrs, present):
    row = event("a", 1, **attrs)
    assert matches_where(row, {"id": "present"}) is present
    assert matches_where(row, {"id": "absent"}) is not present


def test_anchor_moves_late_label_to_run_time_and_version():
    facts = [event("label", 20, run_id="a"), event("run", 3, run_id="a", version="hash")]
    rows = select({"event": "label", "match": [{"event": "run", "on": "run_id", "mode": "exists", "anchor": True}]}, facts)
    assert (rows[0].ts.day, rows[0].version) == (3, "hash")


def test_push_without_suite_does_not_match_exists():
    rows = [event("push", 1, head="a"), event("push", 2, head="b"), event("suite", 3, head="b")]
    operand = {"event": "push", "match": [{"event": "suite", "on": "head", "mode": "exists"}]}
    assert [r.attrs["head"] for r in select(operand, rows)] == ["b"]


@pytest.mark.parametrize('mode', ['exists', 'absent', 'exactly_one'])
def test_match_agrees_with_scan_including_anchor_and_missing_keys(mode):
    from dataclasses import replace
    facts = [event('label', 10, key='a'), event('label', 11, key='b'), event('label', 12),
             event('run', 1, key='a', version='old'), event('run', 3, key='a', version='new'),
             event('run', 2, key='b', version='only')]
    clause = {'event': 'run', 'on': 'key', 'mode': mode, 'anchor': True}
    expected = []
    for row in facts[:3]:
        value = row.attrs.get('key')
        matches = [r for r in facts if value is not None and r.name == 'run' and r.attrs.get('key') == value]
        if (mode == 'exists' and not matches) or (mode == 'absent' and matches) or (mode == 'exactly_one' and len(matches) != 1):
            continue
        if matches:
            anchor = max(matches, key=lambda r: r.ts)
            row = replace(row, ts=anchor.ts, version=anchor.version)
        expected.append(row)
    assert select({'event': 'label', 'match': [clause]}, facts) == expected


def test_coverage_sets_count_n_and_zero_requires_owner_activity():
    review = event("review", 1, run_id="a", _declared_by_owner=True)
    spec = {"formula": "count", "num": {"event": "escape"}, "min_n": 1,
            "coverage": {"of": {"event": "review"}, "by": "run_id"}}
    row = evaluate(spec, [review], START, END)
    assert (row["value"], row["n"], row["coverage"]) == (0, 1, {"n": 1, "k": 0})
    assert evaluate(spec, [], START, END)["status"] == "too few"


def test_unknown_sum_is_partial_and_never_zero_when_every_cost_is_missing():
    spec = {"formula": "ratio", "num": {"event": "review", "sum": "cost"},
            "den": {"event": "review"}, "min_n": 1}
    row = evaluate(spec, [event("review", 1)], START, END)
    assert row["value"] is None and row["unknown"] == 1 and row["partial"]


def test_ratio_preserves_unknowns_from_sum_and_builtin_denominator():
    from core.workflow_builtin_operands import Value

    spec = {"formula": "ratio", "num": {"event": "review", "sum": "cost"},
            "den": {"builtin": "fresh_tokens"}, "min_n": 1}
    row = evaluate(spec, [event("review", 1), event("review", 2, cost=4)], START, END,
                   builtins={"fresh_tokens": Value(2, 2, 1)})
    assert row["value"] == 2 and row["unknown"] == 2 and row["partial"]


@pytest.mark.parametrize("formula,extra,expected", [
    ("count", {}, 3),
    ("ratio", {"den": {"event": "a"}}, 1),
    ("rate_per_run", {}, 3),
    ("percentile", {"num": {"event": "a", "attr": "n", "p": 50}}, 2),
    ("share", {"num": {"event": "a", "attr": "kind", "values": ["yes"]}}, 2 / 3),
])
def test_formulas(formula, extra, expected):
    facts = [event("a", i, n=i, kind="yes" if i < 3 else "no") for i in (1, 2, 3)]
    spec = {"formula": formula, "num": {"event": "a"}, "min_n": 1, **extra}
    assert evaluate(spec, facts, START, END, builtins={"runs": Value(1, 1)})["value"] == expected


# --- formula `level`: the newest value per key, and an unknown that never reads as zero -------------

from datetime import date  # noqa: E402

from core.agent_kpi_formula import prepare  # noqa: E402
from core.agent_kpi_operands import RETRACTED, SUPPRESSED  # noqa: E402
from core.agent_kpi_read import ordered_latest_events  # noqa: E402

DOWNLOADS = {"formula": "level", "min_n": 1,
             "num": {"event": "downloads", "sum": "download_count", "per": ["asset_id"]}}
SNAPSHOT = {"formula": "level", "min_n": 1,
            "num": {"event": "snapshot", "latest": ["output_day"], "order": "revision",
                    "where": {"state": ["provisional", "closed"]}, "sum": "installed_total", "day": "output_day"}}
DAY = (date(2026, 1, 5), date(2026, 1, 6))  # one local day: the viewer-zone window a level+day read needs
WEEK = (date(2026, 1, 5), date(2026, 1, 7))


def at(day, hour=0, month=1):
    return datetime(2026, month, day, hour, tzinfo=timezone.utc)


def download_at(instant, asset, count, observation):
    return Event("downloads", instant, {"asset_id": asset, "download_count": count, "observation_id": observation},
                 None, None, "Observed")


def snapshot(day, revision, total=10, *, state="provisional", hour=0, month=1, **extra):
    attrs = {"output_day": f"2026-{month:02d}-{day:02d}", "revision": revision, "state": state,
             "installed_total": total, "active_1": total + 1, "active_7": total + 2, "active_30": total + 3, **extra}
    return Event("snapshot", at(day, hour, month), attrs, None, None, "Observed")


def retracted_snapshot(day, revision, *, month=1):
    """A canonically retracted row: its attributes are gone, only the dedupe pair (day, revision) survives."""
    return Event("snapshot", at(day, 23, month), {"output_day": f"2026-{month:02d}-{day:02d}", "revision": revision,
                                                  RETRACTED: True}, None, None, "Observed")


def read(spec, rows, *, start=5, end=6, days=DAY, tombstones=()):
    """One period through the consuming read, with the operand selected exactly as the API read selects it."""
    return evaluate(spec, rows, at(start), at(end), selected=prepare(spec, rows, tombstones), days=days)


# Release downloads: a cumulative level per asset, with no `latest` and so no retracted row in sight.

def test_level_release_reads_the_later_time_when_two_observations_arrive_reversed():
    rows = [download_at(at(6, 10), "a", 12, "obs-2"), download_at(at(5, 10), "a", 10, "obs-1")]
    assert read(DOWNLOADS, rows, start=5, end=7)["value"] == 12


def test_level_release_reads_a_downward_correction_as_the_new_total():
    rows = [download_at(at(5, 10), "a", 10, "obs-1"), download_at(at(6, 9), "a", 8, "obs-2")]
    assert read(DOWNLOADS, rows, start=5, end=7)["value"] == 8


def test_level_release_treats_equal_times_with_equal_counts_as_agreeing():
    rows = [download_at(at(5, 10), "a", 10, "obs-1"), download_at(at(5, 10), "a", 10, "obs-2")]
    row = read(DOWNLOADS, rows)
    assert (row["value"], row["unknown"], row["conflicted"], row["partial"]) == (10, 0, [], False)


def test_level_release_marks_the_asset_conflicting_at_equal_times_and_sums_the_others():
    rows = [download_at(at(5, 10), "a", 10, "obs-1"), download_at(at(5, 10), "a", 11, "obs-2"),
            download_at(at(5, 10), "b", 5, "obs-3")]
    row = read(DOWNLOADS, rows)
    assert (row["value"], row["unknown"], row["partial"], row["conflicted"]) == (5, 1, True, [["a"]])


def test_level_release_counts_an_asset_seen_yesterday_but_not_today_as_unknown_never_zero():
    rows = [download_at(at(4, 10), "a", 40, "obs-1"), download_at(at(5, 10), "b", 5, "obs-2")]
    row = read(DOWNLOADS, rows)
    assert (row["value"], row["unknown"], row["n"]) == (5, 1, 1)
    assert row["value"] != 0 and row["partial"]


def test_level_release_excludes_an_asset_observed_only_before_a_multi_day_period():
    """Amendment 1: across a week, a key last seen before it is unknown and outside the sum, not 0."""
    rows = [download_at(at(3, 10), "a", 40, "obs-1"), download_at(at(6, 10), "b", 7, "obs-2"),
            download_at(at(7, 10), "b", 9, "obs-3")]
    row = read(DOWNLOADS, rows, start=5, end=8, days=(date(2026, 1, 5), date(2026, 1, 8)))
    assert (row["value"], row["n"], row["unknown"], row["partial"]) == (9, 1, 1, True)
    assert row["value"] != 0 and row["as_of"] == at(7, 10).isoformat()


def test_level_release_with_every_asset_conflicted_has_no_value_and_never_reads_zero():
    rows = [download_at(at(5, 10), "a", 10, "obs-1"), download_at(at(5, 10), "a", 11, "obs-2"),
            download_at(at(5, 10), "b", 5, "obs-3"), download_at(at(5, 10), "b", 6, "obs-4")]
    row = read(DOWNLOADS, rows)
    assert row["value"] is None and row["unknown"] == 2 and sorted(row["conflicted"]) == [["a"], ["b"]]


def test_level_release_as_of_is_the_oldest_of_the_tops_used():
    rows = [download_at(at(6, 8), "a", 10, "obs-1"), download_at(at(5, 12), "b", 5, "obs-2")]
    assert read(DOWNLOADS, rows, start=5, end=7)["as_of"] == at(5, 12).isoformat()


def test_level_release_never_loads_a_retracted_observation_and_the_earlier_one_stands():
    """Amendment 2: this operand declares no latest + order, so a retracted row never reaches it."""
    assert ordered_latest_events(DOWNLOADS) == set()
    live = [download_at(at(5, 10), "a", 10, "obs-1")]
    gone = Event("downloads", at(5, 12), {"observation_id": "obs-2", RETRACTED: True}, None, None, "Observed")
    rows = select(DOWNLOADS["num"], live, (gone,))
    assert [row.attrs["observation_id"] for row in rows] == ["obs-1"]
    row = evaluate(DOWNLOADS, live, at(5), at(6), selected={"num": rows, "den": [], "coverage_of": [],
                     "coverage_labelled": []})
    assert (row["value"], row["as_of"]) == (10, at(5, 10).isoformat())


def test_level_release_with_a_where_on_asset_kind_sums_only_that_kind():
    """Amendment 2: a kind split is an ordinary where on the level operand."""
    spec = {"formula": "level", "min_n": 1,
            "num": {"event": "downloads", "sum": "download_count", "per": ["asset_id"],
                    "where": {"asset_kind": ["installer"]}}}
    rows = [Event("downloads", at(5, 10), {"asset_id": "i", "download_count": 10, "asset_kind": "installer"},
                   None, None, "Observed"),
            Event("downloads", at(5, 10), {"asset_id": "u", "download_count": 5, "asset_kind": "updater"},
                  None, None, "Observed")]
    assert read(spec, rows)["value"] == 10


# The daily snapshot: one level for the whole operand, picked by revision and placed by its own day.

def test_level_snapshot_picks_the_higher_revision_at_the_same_time():
    rows = [snapshot(5, 1, 10), snapshot(5, 2, 12)]
    assert read(SNAPSHOT, rows)["value"] == 12


def test_level_snapshot_a_withdrawn_revision_over_a_live_one_gives_no_value_and_no_return():
    rows = [snapshot(5, 2, 10), snapshot(5, 3, 99, state="withdrawn")]
    row = read(SNAPSHOT, rows)
    # n 1 and status ok: the day was observed, and its value is unknown rather than the period being empty.
    assert (row["value"], row["n"], row["unknown"], row["status"], row["partial"]) == (None, 1, 1, "ok", True)


def test_level_snapshot_a_retracted_top_revision_gives_no_value_and_the_lower_one_does_not_return():
    rows = [snapshot(5, 1, 10), snapshot(5, 2, 12)]
    row = read(SNAPSHOT, rows[:1], tombstones=[retracted_snapshot(5, 2)])
    assert (row["value"], row["n"], row["unknown"], row["status"]) == (None, 1, 1, "ok")


def test_level_snapshot_a_live_revision_above_a_withdrawal_brings_the_day_back():
    rows = [snapshot(5, 2, 10), snapshot(5, 3, 20, state="withdrawn"), snapshot(5, 4, 20, state="closed")]
    assert read(SNAPSHOT, rows)["value"] == 20


def test_level_snapshot_a_week_uses_only_the_later_day_and_every_figure_selects_it():
    rows = [snapshot(5, 1, 10), snapshot(6, 1, 12)]
    figures = {}
    for field in ("installed_total", "active_1", "active_7", "active_30"):
        spec = {"formula": "level", "min_n": 1, "num": {**SNAPSHOT["num"], "sum": field}}
        row = read(spec, rows, end=7, days=WEEK)
        figures[field] = (row["value"], row["as_of"])
    assert figures == {field: (total, at(6).isoformat()) for field, total in
                       zip(("installed_total", "active_1", "active_7", "active_30"), (12, 13, 14, 15))}


def test_level_snapshot_the_latest_day_withdrawn_gives_neither_the_older_revision_nor_the_older_day():
    rows = [snapshot(5, 1, 10), snapshot(6, 1, 12), snapshot(6, 2, 99, state="withdrawn")]
    row = read(SNAPSHOT, rows, end=7, days=WEEK)
    assert (row["value"], row["unknown"]) == (None, 1)


def test_level_snapshot_the_latest_day_retracted_gives_neither_the_older_revision_nor_the_older_day():
    rows = [snapshot(5, 1, 10), snapshot(6, 1, 12)]
    row = read(SNAPSHOT, rows, end=7, days=WEEK, tombstones=[retracted_snapshot(6, 2)])
    assert (row["value"], row["unknown"]) == (None, 1)


def test_level_snapshot_failed_evidence_reads_unknown_and_an_older_day_does_not_fill_in():
    """Amendment 2: `where` after `latest` can demand the evidence attribute, and 0 stays a real value."""
    spec = {"formula": "level", "min_n": 1,
            "num": {**SNAPSHOT["num"], "where": {"state": ["provisional", "closed"],
                                                 "installed_evidence": ["received"]}}}
    missing = [snapshot(5, 1, 40, installed_evidence="received"), snapshot(6, 1, 0, installed_evidence="none")]
    row = read(spec, missing, end=7, days=WEEK)
    assert (row["value"], row["n"], row["unknown"], row["partial"]) == (None, 1, 1, True)
    evidenced = [snapshot(5, 1, 40, installed_evidence="received"), snapshot(6, 1, 0, installed_evidence="received")]
    assert read(spec, evidenced, end=7, days=WEEK)["value"] == 0


def test_level_snapshot_without_the_viewer_days_is_not_tracked_never_a_time_bucket():
    row = evaluate(SNAPSHOT, [snapshot(5, 1, 10)], at(5), at(6), selected=prepare(SNAPSHOT, [snapshot(5, 1, 10)]))
    assert row["status"] == "not tracked" and row["value"] is None and "timezone" in row["reason"]


def test_level_snapshot_an_unreadable_day_is_unknown_and_not_silently_dropped():
    rows = [Event("snapshot", at(5), {"output_day": "yesterday", "revision": 1, "state": "closed",
                                      "installed_total": 10}, None, None, "Observed")]
    row = read(SNAPSHOT, rows)
    assert (row["value"], row["unknown"], row["partial"]) == (None, 1, True)


def test_latest_without_order_never_sees_a_tombstone_and_keeps_today_behaviour():
    rows = [snapshot(5, 1, 10), snapshot(5, 3, 99, state="withdrawn", hour=1)]
    picked = select({"event": "snapshot", "latest": ["output_day"]}, rows, [retracted_snapshot(6, 9)])
    assert [row.attrs["revision"] for row in picked] == [3]  # by ts, as today: no order, no tombstone, no placeholder
    operand = {"event": "snapshot", "latest": ["output_day"], "order": "revision"}
    marked = select(operand, [snapshot(5, 1, 10, state="closed")], [retracted_snapshot(6, 9)], keep_suppressed=True)
    assert {row.attrs.get(SUPPRESSED, False) for row in marked} == {False, True}
