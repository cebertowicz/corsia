"""Ask oMLX when it last wrote a token for one of CORSIA's own calls (#5130).

oMLX holds a tool call back until it is complete and sends only empty chunks
meanwhile, so a long file being written looks the same as a stuck server. Its
admin ``/activity`` page tells them apart: one row per request it is writing,
under the id it returned in the call's ``X-oMLX-Request-ID`` header.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from loguru import logger

from llm.providers.omlx_endpoints import admin_request

_REQUEST_ID_HEADER = "x-omlx-request-id"


def last_token_age(server_id: str | None, response: Any) -> Callable[[], Awaitable[float | None]] | None:
    """The question to ask when this call goes silent, or None when it can't be asked."""
    headers = getattr(response, "_response_headers", None) or {}
    request_id = next((value for name, value in headers.items() if name.lower() == _REQUEST_ID_HEADER), None)
    if not server_id or not request_id:
        return None

    async def ask() -> float | None:
        age, answer = await _read_age(server_id, request_id)
        logger.warning("oMLX call {} on {} went silent; oMLX says: {}", request_id, server_id, answer)
        return age

    return ask


async def _read_age(server_id: str, request_id: str) -> tuple[float | None, str]:
    """Seconds since the request's last token, with oMLX's answer in words for the log.

    None means there is no sign of writing: the request is queued, reading its
    prompt or not listed, or oMLX could not be read.
    """
    try:
        response = await admin_request({"server_id": server_id}, "GET", "/activity")
        if response.status_code != 200:
            return None, f"HTTP {response.status_code}"
        models = response.json()["active_models"]["models"]
        for state in ("generating", "prefilling", "waiting"):
            for row in (row for model in models for row in model[state]):
                if row["request_id"] != request_id:
                    continue
                age = row.get("last_activity_age_seconds") if state == "generating" else None
                if age is None:
                    return None, state
                age = max(0.0, float(age))  # below zero would earn the call more than one bound
                return age, f"last token {age:.0f} s ago, {row.get('generated_tokens')} written"
        return None, "not listed"
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        return None, f"an answer CORSIA can't read ({type(error).__name__})"
    except Exception as error:  # noqa: BLE001 - whatever stopped the question, the call ends as a stall; the caller logs it
        return None, f"no answer ({type(error).__name__}: {error})"
