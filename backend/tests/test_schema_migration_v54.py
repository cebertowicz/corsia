"""Schema v54 historically added the unbound-human reply-window indexes."""

from __future__ import annotations


from infra.schema import SCHEMA_VERSION


def test_fresh_schema_is_the_current_version() -> None:
    assert SCHEMA_VERSION == 234
