"""Keep every schema a ``tools_load`` reply carries whole.

A reply over the shared result limit reaches the model with its middle left out,
wherever that falls: a pack that outgrew the limit lost tool names and settings
(#5123). So a reply stops before the limit and names the tools it left out.
"""

from __future__ import annotations

import json
from typing import Any

from core.token_estimation import _estimate_tokens
from core.tool_result_projection import HARNESS_TOOL_RESULT_BUDGET_TOKENS


def _reply(schemas: list[dict[str, Any]], count: int, note: str) -> str:
    """The reply that carries the first ``count`` schemas: a header line, one JSON line, then any notes.

    ``core.loaded_tool_usage`` reads the schemas back from that second line.
    """
    lines = [
        f"Loaded {count} tool(s). Call each with "
        'tool_call(name="<tool>", arguments={...}) using its parameters.',
        json.dumps(schemas[:count], ensure_ascii=False),
    ]
    if left := [schema["name"] for schema in schemas[count:]]:
        lines.append(
            "Not loaded yet, because this reply has no room for them whole: " + ", ".join(left)
            + ". Load the ones you need with tools_load(names=[...])."
            + ("" if count else f" Load {left[0]} in a call of its own: it fits only without this text.")
        )
    if note:
        lines.append(note)
    return "\n".join(lines)


def _fits(reply: str) -> bool:
    return _estimate_tokens(reply) <= HARNESS_TOOL_RESULT_BUDGET_TOKENS


def whole_schemas_reply(schemas: list[dict[str, Any]], *, note: str = "") -> str:
    """As many of ``schemas`` as reach the model whole, in order, naming the rest; ``note`` ends the reply.

    When the first fits only without the text around it, none goes out and the reply says
    to load it by itself. A connected app's schema can be over the limit even so: it goes
    out and is cut like any other result, with the marker that says where the rest is.
    """
    count = len(schemas)
    while count and not _fits(_reply(schemas, count, note)):
        count -= 1
    if not count and not _fits(_reply(schemas[:1], 1, "")):
        count = 1
    return _reply(schemas, count, note)
