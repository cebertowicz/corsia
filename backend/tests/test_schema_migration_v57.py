"""Schema v57 closes the submissions a review rejection failed before sent-back."""

from __future__ import annotations


from infra.schema import SCHEMA_VERSION
from plans import rejection


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 232
