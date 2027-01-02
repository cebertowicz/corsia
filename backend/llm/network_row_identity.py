"""How a model served by a network server (oMLX or External) is identified in the catalog.

A row's identity is its transport string ``<provider>@<server_id>/<model id>``:
discovery finds a row by it, dispatch parses it, and nothing moves a row to
another server. The catalog also keys rows by ``(provider, provider_model_id)``,
and several servers of one provider can serve the same model id, so a network
row's ``provider_model_id`` is the served id qualified by its server. The id the
server itself serves, and the only one sent on the wire, is the tail of the
transport string.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)


def catalog_model_id(server_id: str, model_id: str) -> str:
    """A network row's ``provider_model_id``: the served id qualified by its server."""
    return f"{server_id}/{model_id}"


def served_model_id(litellm_model: str) -> str:
    """The model id the server serves, from ``<provider>@<server_id>/<id>``."""
    return litellm_model.partition("@")[2].partition("/")[2]


class AmbiguousServedModel(ValueError):
    """More than one server's row serves the model a transport string names."""


def unique_row_by_served_id(db, provider: str, model_id: str):
    """The one available ``provider`` row serving ``model_id`` on any server, or None.

    For a transport string whose server id no longer names a row (an install
    that re-registered its server). Raises :class:`AmbiguousServedModel` when
    rows on several servers serve the id: choosing one would send the work to
    a machine nobody chose.
    """
    if not model_id:
        return None
    rows = db.execute(
        "SELECT * FROM models WHERE provider = ? AND available = 1 AND litellm_model LIKE ?",
        (provider, f"{provider}@%"),
    ).fetchall()
    matches = [row for row in rows if served_model_id(row["litellm_model"]) == model_id]
    if len(matches) > 1:
        raise AmbiguousServedModel(
            f"{model_id} is served by {len(matches)} {provider} servers; name the server"
        )
    return matches[0] if matches else None


def row_by_served_id_or_none(db, provider: str, model_id: str):
    """:func:`unique_row_by_served_id` for readers that treat "no single row" as no row."""
    try:
        return unique_row_by_served_id(db, provider, model_id)
    except AmbiguousServedModel as exc:
        log.warning("catalog fallback refused: %s", exc)
        return None
