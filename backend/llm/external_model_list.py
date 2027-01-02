"""What an external endpoint's answer to the model list call says."""

from __future__ import annotations

import httpx


class NotAModelList(ValueError):
    """An endpoint answered its model list call with something else."""

    def __init__(self) -> None:
        super().__init__(
            "The endpoint answered, but not with a model list. Its saved models are kept. "
            "Check its URL under Advanced, then use Test connection."
        )


def read_model_list(resp: httpx.Response) -> list[dict]:
    """The entries with a model id in a 200 answer to the model list call.

    The one reading shared by discovery and the health sweep. A list is an
    object whose ``data`` is a list; ``data: null``, or ``"object": "list"`` with
    no ``data``, is an empty one. Anything else raises, so it is never taken for
    an endpoint that dropped every model.
    """
    try:
        body = resp.json()
    except ValueError as exc:
        raise NotAModelList from exc
    if not isinstance(body, dict) or ("data" not in body and body.get("object") != "list"):
        raise NotAModelList
    entries = body.get("data")
    if entries is None:
        return []
    if not isinstance(entries, list):
        raise NotAModelList
    return [
        m for m in entries
        if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]
    ]
