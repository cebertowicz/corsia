"""Exchange a code for the person's own Google Desktop client."""

import httpx

from connections.account_state import CONSENT_CANCELLED, PROVIDER_UNAVAILABLE, REQUEST_REFUSED
from connections.google.client import TIMEOUT_SECONDS, TOKEN_URL, GoogleRequestFailed, GoogleSignInError


def _no_code_cause(redirect_error: str | None) -> str:
    """Why Google's redirect came back without a code; one that names no error counts as the person declining."""
    if redirect_error in (None, "", "access_denied"):
        return CONSENT_CANCELLED
    return PROVIDER_UNAVAILABLE if redirect_error in ("server_error", "temporarily_unavailable") else REQUEST_REFUSED


async def exchange(code: object, *, verifier: str | None, client_id: str, client_secret: str | None,
                   redirect_uri: str, redirect_error: str | None, denied: str, browser_denied: str) -> dict:
    """Exchange one authorization code without exposing provider errors."""
    if not isinstance(code, str) or not code:
        raise GoogleSignInError(denied, browser_message=browser_denied, cause=_no_code_cause(redirect_error))
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as http:
            response = await http.post(TOKEN_URL, data={
                "grant_type": "authorization_code", "code": code, "code_verifier": verifier,
                "client_id": client_id, "client_secret": client_secret, "redirect_uri": redirect_uri,
            })
    except httpx.HTTPError:
        raise GoogleRequestFailed() from None
    if response.status_code != 200:
        cause = PROVIDER_UNAVAILABLE if response.status_code >= 500 else REQUEST_REFUSED
        raise GoogleSignInError(denied, browser_message=browser_denied, cause=cause)
    try:
        return response.json()
    except ValueError:
        raise GoogleSignInError(denied, browser_message=browser_denied, cause=PROVIDER_UNAVAILABLE) from None
