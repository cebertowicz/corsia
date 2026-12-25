"""Schema v60 gives every armed event wait on open plan work a deadline (W4)."""

from __future__ import annotations


from infra.schema import SCHEMA_VERSION

_ARCHIVED = "2026-09-20T10:00:00.000000+00:00"


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 234
