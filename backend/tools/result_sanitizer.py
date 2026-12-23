"""Sanitize tool results without losing connected-app, media or failure metadata."""
from typing import Any

from host_access.credential_sanitizer import CredentialSafeText, sanitize_credential_text
from infra.tool_result_errors import carry_failure
from tools.mcp_stamp import restamp


def carry_result(source: Any, text: str) -> str:
    """``text``, a transformed copy of the result ``source``, keeping the failure verdict, the connected
    app's stamp and the media reference ``source`` carried: rebuilding a string drops all three."""
    carried = carry_failure(source, restamp(source, text))
    media = getattr(source, "media", None)
    if media is None:
        return carried
    # The media reference is what the provider boundary needs to resolve bytes.
    from core.media_reads import MediaToolResult

    return MediaToolResult(carried, media)


def sanitize_result(result: Any) -> Any:
    """Apply the text/media boundary; read_file's CredentialSafeText is pre-redacted."""
    if isinstance(result, CredentialSafeText):
        return carry_failure(result, str(result))
    if not isinstance(result, str):
        return result
    return carry_result(result, sanitize_credential_text(result))
