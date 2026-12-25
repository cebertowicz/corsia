"""A measure can't group, rank, join or price rows by an attribute that holds a list (``infra.measure_kpi_fields``)."""
from __future__ import annotations

import pytest

from core.correction_learning import TRIAGE_EVENT
from infra.measure_validation import Lines, load, validate

FILE = """schema: corsia.measures/1
namespace: demo
kpis:
  k: {title: K, unit: n, min_n: 1, %s}
"""


def _validate(fields: str) -> None:
    text = FILE % fields.replace("EVENT", TRIAGE_EVENT)
    validate(load(text), Lines(text))


LISTED = {
    "distinct": "formula: count, num: {event: EVENT, distinct: KEY}",
    "distinct in den": "formula: ratio, num: {event: EVENT}, den: {event: EVENT, distinct: KEY}",
    "on": "formula: count, num: {event: EVENT, match: [{event: EVENT, on: KEY, mode: exists}]}",
    "by": "formula: count, num: {event: EVENT}, coverage: {by: KEY, of: {event: EVENT}}",
    "attr in a share": "formula: share, num: {event: EVENT, attr: KEY, values: [x]}",
    "attr in a percentile": "formula: percentile, num: {event: EVENT, attr: KEY, p: 50}",
    "sum": "formula: count, num: {event: EVENT, sum: KEY}",
    "cost_of": "formula: count, num: {event: EVENT, cost_of: KEY}",
}


@pytest.mark.parametrize("place", LISTED)
def test_a_field_that_needs_one_value_refuses_a_list_and_names_its_line(place) -> None:
    with pytest.raises(ValueError, match=rf"line 4: kpi k {place.split()[0]} names about, which holds a list"):
        _validate(LISTED[place].replace("KEY", "about"))


@pytest.mark.parametrize("place", LISTED)
def test_the_same_field_still_takes_an_attribute_with_one_value(place) -> None:
    _validate(LISTED[place].replace("KEY", "point"))


@pytest.mark.parametrize("field", ["latest: [about]", "first: [about]", "where: {about: present}"])
def test_the_older_checks_already_refuse_a_list(field) -> None:
    with pytest.raises(ValueError, match="needs id or enum attributes|needs an id or enum attribute"):
        _validate("formula: count, num: {event: EVENT, %s}" % field)
