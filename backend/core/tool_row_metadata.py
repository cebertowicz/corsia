"""How a reader of stored tool rows guards their metadata before ``json_extract``.

``json_extract`` raises ``malformed JSON`` on metadata that is not JSON, and that refuses the
whole statement, not just the row. ``json_valid(X, 2)`` is true for JSON5 text, which takes
RFC 8259 JSON and the NaN a Python writer can emit; it never raises, and the JSON functions
read every text it accepts. Tool-row metadata is written as text, so a BLOB is not admitted.
``core.lesson_report_sql`` guards its JSON with the same flag. Every reader of ``messages``
rows with ``role='tool'`` that extracts from ``metadata`` guards with this one predicate, so
they agree on which rows are readable: ``api.audit_tool_results`` and
``jobs.machinery_cost``.
"""

from __future__ import annotations


def readable_json_sql(column: str) -> str:
    """SQL that is true when ``column`` holds JSON the JSON functions read without raising."""
    return f"json_valid({column},2)"
