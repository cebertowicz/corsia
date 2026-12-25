"""Give one module its own ``httpx.AsyncClient`` without touching the shared library.

Setting ``AsyncClient`` on ``module.httpx`` changes ``httpx`` for the whole process. A library
first imported while that is in place, such as ``openai``, which subclasses ``httpx.AsyncClient``
at import, then fails or keeps the stand-in after the test.
"""

from __future__ import annotations

import types

import httpx


def replace_async_client(monkeypatch, module, factory) -> None:
    """Make ``module``'s calls to ``httpx.AsyncClient`` reach ``factory``; the rest stays real."""
    own = types.SimpleNamespace(**{name: getattr(httpx, name) for name in dir(httpx) if not name.startswith("_")})
    own.AsyncClient = factory
    monkeypatch.setattr(module, "httpx", own)
