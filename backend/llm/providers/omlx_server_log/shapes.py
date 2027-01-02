"""Every known line, looked up by its logger."""

from __future__ import annotations

from llm.providers.omlx_server_log.fields import Known, Shape
from llm.providers.omlx_server_log.shapes_cache import CACHE_SHAPES
from llm.providers.omlx_server_log.shapes_server import SERVER_SHAPES

SHAPES: list[Shape] = [*CACHE_SHAPES, *SERVER_SHAPES]

#: A shape is tried only for its own logger.
_BY_LOGGER: dict[str, list[Shape]] = {}
for _entry in SHAPES:
    _BY_LOGGER.setdefault(_entry.logger, []).append(_entry)


def rebuild(logger: str, message: str, known: Known) -> str | None:
    for shape in _BY_LOGGER.get(logger, ()):
        text = shape.rebuild(message, known)
        if text is not None:
            return text
    return None
