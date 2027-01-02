"""Deterministic redaction for recognized credentials on model-visible surfaces.

This is intentionally a narrow sanitizer, not arbitrary data-loss prevention.
It preserves surrounding text and structure while removing credential values
in explicit headers, assignments, URLs, cookies, and private-key blocks.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
import re
from typing import Any

from host_access.credential_terminal_codes import spans_with_codes
from host_access.credential_value_forms import labelled_values, line_breaks
from host_access.credential_value_patterns import (
    ASSIGNMENT_RE, AUTH_ASSIGNMENT_RE, COOKIE_ASSIGNMENT_RE, CREDENTIAL_KEY, NAME_START, STRING_ON_NEXT_LINE,
    WORD_START, before_quote, end_after_break, past_breaks,
)


REDACTION_MARKER = "[REDACTED]"

_SENSITIVE_KEY_RE = re.compile(
    rf"^(?:{CREDENTIAL_KEY}|authorization|cookie)$",
    re.IGNORECASE,
)
# GitHub's ``token`` scheme is also an everyday word ("authorization token expired"), so in
# free text it counts only before a credential-shaped value.
_TOKEN_SCHEME = r"token\s+(?=[A-Za-z0-9_.-]{20,})"
# The header name and value may each be quoted, as in a headers dict or a JSON object.
_AUTH_SCHEME_RE = re.compile(
    rf"(?P<prefix>{WORD_START}(?:(?:proxy-)?authorization|auth)(?:\\?[\"'])?\s*[:=]\s*(?:\\?[\"'])?"
    rf"(?:(?:bearer|basic)\s+|{_TOKEN_SCHEME}))"
    r"(?P<value>(?!\[REDACTED\])[^\s\"'`,;}\]\\]+)",
    re.IGNORECASE,
)
_AUTH_SPACE_SCHEME_RE = re.compile(
    rf"(?P<prefix>{WORD_START}authorization\s+(?:(?:bearer|basic)\s+|{_TOKEN_SCHEME}))"
    r"(?P<value>(?!\[REDACTED\])[^\s\"'`,;}\]]+)",
    re.IGNORECASE,
)
_NETRC_PASSWORD_RE = re.compile(
    rf"(?P<prefix>{WORD_START}(?:machine\s+\S+|default)\s+"
    r"(?:login\s+\S+\s+)?password\s+)"
    r"(?P<value>(?!\[REDACTED\])[^\s\"'`,;}\]]+)",
    re.IGNORECASE,
)
_OAUTH_TOKEN_RE = re.compile(
    rf"(?P<prefix>{NAME_START}oauth[-_]?token\s+)"
    r"(?P<value>(?!\[REDACTED\])[^\s\"'`,;}\]]+)",
    re.IGNORECASE,
)
_AUTH_VALUE_RE = re.compile(r"(?P<scheme>bearer|basic|token)(?:\s+(?P<value>[\s\S]*))?", re.IGNORECASE)
# The backslashes before a quote are that quote's. After an escaped tab, the next escaped break with as many
# backslashes ends the value. The next line's own name and string are never part of it.
_COOKIE_CHARACTER = rf"(?!(?<!\\)\\++[\"']|{STRING_ON_NEXT_LINE})[^\r\n\"']"
_COOKIE_NAME = r"(?P<prefix>(?P<kind>set-cookie|cookie)\s*:\s*)"
_COOKIE_HEADER_RE = re.compile(
    rf"(?P<boundary>^|[^A-Za-z0-9_-]|\\[nr]){_COOKIE_NAME}(?P<value>(?:{_COOKIE_CHARACTER})*+)", re.IGNORECASE,
)
_COOKIE_AFTER_TAB_RE = re.compile(
    rf"(?P<boundary>(?<!\\)(?P<escape>\\++)(?-i:t)){_COOKIE_NAME}"
    rf"(?P<value>(?:(?!(?<!\\)(?:(?P=escape){{2}})*+(?P=escape)(?-i:[nrt])){_COOKIE_CHARACTER})*+)", re.IGNORECASE,
)
_URL_USERINFO_RE = re.compile(
    r"(?P<scheme>\b[A-Za-z][A-Za-z0-9+.-]*://)"
    r"(?P<userinfo>[^\s/@]+)@",
)
_PEM_PRIVATE_KEY_RE = re.compile(
    r"(?P<begin>-----BEGIN (?P<label>(?:[A-Z0-9]+ )*PRIVATE KEY)-----)"
    r".*?"
    r"(?:(?P<end>-----END (?P=label)-----)|\Z)",
    re.DOTALL,
)
_PLACEHOLDERS = frozenset(
    {
        "",
        "none",
        "null",
        "unset",
        "missing",
        "<unset>",
        "<missing>",
        "example",
        "sample",
        "dummy",
        "test",
        "changeme",
        REDACTION_MARKER.casefold(),
    }
)


class CredentialSafeText(str):
    """Text already redacted by a source-aware boundary.

    Only content is marked safe (read_file, grep and knowledge search text); a
    failure is plain "Error..." text. So safe text reports success, the verdict
    ``infra.tool_result_errors.is_error_result`` reads.
    """

    failed = False


_PLACEHOLDER_REFERENCE_RE = re.compile(
    r"(?:\$[A-Z_][A-Z0-9_]*|\$\{[A-Za-z_][A-Za-z0-9_]*\}|"
    r"\{[A-Za-z_]+(?:\.[A-Za-z_]+)*\}|<[A-Za-z][A-Za-z_ -]*>|"
    r"[Yy][Oo][Uu][Rr][_-][A-Za-z_-]+)"
)


# A placeholder holding a letter-and-digit run this long could hide a real token body, so it is
# masked rather than kept. 16 is the shortest body _TOKEN_PREFIX_RE below already treats as a
# live key after a known prefix (and a JWT signature's minimum), so both rules agree on length.
_PLACEHOLDER_MAX_ALNUM_RUN = 16
_PLACEHOLDER_LONG_RUN_RE = re.compile(r"[A-Za-z0-9]{%d}" % _PLACEHOLDER_MAX_ALNUM_RUN)


def _is_placeholder(value: str) -> bool:
    value = value.strip()
    return value.casefold() in _PLACEHOLDERS or bool(
        _PLACEHOLDER_REFERENCE_RE.fullmatch(value)
        and not _PLACEHOLDER_LONG_RUN_RE.search(value)
        and not _TOKEN_SHAPE_ANYWHERE_RE.search(value)
        and not _PEM_PRIVATE_KEY_RE.search(value)
    )


def _is_placeholder_at(text: str, start: int, end: int) -> bool:
    if _is_placeholder(text[start:end]):
        return True
    following = text[end + 1:end + 2]
    return bool(
        text[end:end + 1] == "}"
        and (not following or following.isspace() or following in "\"'`\\,;)]}")
        and _is_placeholder(text[start:end + 1])
    )


def _is_credential_key(name: object) -> bool:
    """Whether a binding name is a recognized credential key."""
    return isinstance(name, str) and bool(_SENSITIVE_KEY_RE.fullmatch(name.strip()))


def is_credential_name(name: object) -> bool:
    """Whether a variable or header name is credential-keyed, by the rule data sanitizing applies."""
    return isinstance(name, str) and _is_credential_key(name.strip().strip("\"'").casefold())


def _assigned_values(pattern: re.Pattern[str], text: str) -> Iterator[tuple[int, int]]:
    """What to hide of each value given to a name; of a header's string, all but its scheme."""
    for value in labelled_values(pattern, text):
        if value.before:
            yield value.before
        start = value.start
        if pattern is AUTH_ASSIGNMENT_RE and value.kind == "string":
            written = text[start:value.end].strip()
            if scheme := _AUTH_VALUE_RE.fullmatch(written):
                start = text.index(written, start) + (scheme.end() if scheme["value"] is None else scheme.start("value"))
        if value.kind == "parts" or start < value.end and not _is_placeholder_at(text, start, value.end):
            yield start, value.end


def _next_words(pattern: re.Pattern[str], text: str) -> Iterator[tuple[int, int]]:
    """The word after each match's prefix; it may itself open the next match."""
    at = 0
    while match := pattern.search(text, at):
        at = match.end("prefix")
        start, end = match.span("value")
        if in_string := end_after_break(text, match.start("prefix")):
            start = past_breaks(in_string, text, start, end)
            # The quote that ended the match counts too: the backslashes before it are the string's.
            end = found.start("end") if (found := in_string.search(text, start, end + 1)) else end
            if text[end:end + 1] in ('"', "'"):
                end = before_quote(in_string, text, start, end)
        if start < end and not _is_placeholder_at(text, start, end):
            yield start, end


def _redact_cookie_header(match: re.Match[str]) -> str:
    segments = match.group("value").split(";")
    limit = 1 if match.group("kind").casefold() == "set-cookie" else len(segments)
    rendered: list[str] = []
    for index, segment in enumerate(segments):
        key, separator, value = segment.partition("=")
        if (
            index < limit
            and separator
            and not _is_placeholder(value)
        ):
            segment = f"{key}={REDACTION_MARKER}"
        rendered.append(segment)
    return match.group("boundary") + match.group("prefix") + ";".join(rendered)


def _redact_url_userinfo(match: re.Match[str]) -> str:
    scheme = match.group("scheme")
    transport = scheme[:-3].rsplit("+", 1)[-1].casefold()
    userinfo = match.group("userinfo")
    identity, separator, _credential = userinfo.partition(":")
    if not separator:
        if transport in {"http", "https"}:
            return f"{scheme}{REDACTION_MARKER}@"
        return match.group(0)
    safe_userinfo = f"{identity}:{REDACTION_MARKER}"
    return f"{scheme}{safe_userinfo}@"


def _redact_private_key(match: re.Match[str]) -> str:
    end = match.group("end")
    suffix = f"\n{end}" if end else ""
    return f"{match.group('begin')}\n{REDACTION_MARKER}{suffix}"


def _redact_token_prefix(_match: re.Match[str]) -> str:
    return REDACTION_MARKER


_TOKEN_PREFIX_RE = re.compile(
    rf"{WORD_START}(?:(?:sk-(?:ant-)?|gh[pousr]_|github_pat_|glpat-|xox[a-z]-|xoxe\.xox[a-z]-|xapp-|AIza|ya29\.|dop_v1_)"
    r"[A-Za-z0-9_-]{16,}|(?:AKIA|ASIA)[0-9A-Z]{12,}\b"
    # A signed JWT, made of a base64url JSON header and payload (both open with eyJ) and a signature.
    r"|eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{16,})"
)

# Detect embedded shapes even where a preceding word character hides their boundary.
_TOKEN_SHAPE_ANYWHERE_RE = re.compile(_TOKEN_PREFIX_RE.pattern.replace(WORD_START, "").replace(r"\b", ""))

_Finder = Callable[[re.Pattern[str], str], Iterator[tuple[int, int]]]
_Rewriter = Callable[[re.Match[str]], str]
# Applied in this order; sanitize_credential_text and credential_spans share them.
_WHOLE_VALUE_RULES: tuple[tuple[re.Pattern[str], _Rewriter], ...] = (
    (_PEM_PRIVATE_KEY_RE, _redact_private_key),
    (_URL_USERINFO_RE, _redact_url_userinfo),
    (_COOKIE_HEADER_RE, _redact_cookie_header),
)
# These find what follows a name, which may itself be a name. Each reads the text as it was
# before the others changed it, so a name one of them hides still hides its own value.
_NAMED_VALUE_RULES: tuple[tuple[re.Pattern[str], _Finder], ...] = (
    (_AUTH_SCHEME_RE, _next_words),
    (_AUTH_SPACE_SCHEME_RE, _next_words),
    (_NETRC_PASSWORD_RE, _next_words),
    (_OAUTH_TOKEN_RE, _next_words),
    (ASSIGNMENT_RE, _assigned_values),
    (COOKIE_ASSIGNMENT_RE, _assigned_values),
    (AUTH_ASSIGNMENT_RE, _assigned_values),
)
# These run last, on what the rules above left.
_LAST_RULES: tuple[tuple[re.Pattern[str], _Rewriter], ...] = (
    (_COOKIE_AFTER_TAB_RE, _redact_cookie_header),
    (_TOKEN_PREFIX_RE, _redact_token_prefix),
)
# Rules that recognize a credential by its own text, not by a key or header
# around it. Their matches stay secret whatever the text parses as.
_SHAPE_PATTERNS = frozenset({_PEM_PRIVATE_KEY_RE, _TOKEN_PREFIX_RE})
# Rules whose matches are never code or prose, whatever the text lexes as: a
# credential's own shape, URL userinfo, and cookie values.
_NEVER_CODE_PATTERNS = _SHAPE_PATTERNS | {
    _URL_USERINFO_RE, _COOKIE_HEADER_RE, _COOKIE_AFTER_TAB_RE, COOKIE_ASSIGNMENT_RE,
}


def sanitize_credential_text(value: str) -> str:
    """Redact recognized credential values while retaining useful context."""
    if not isinstance(value, str) or not value:
        return value
    if (spans := spans_with_codes(value, _spans)) is not None:
        return _hidden(value, _merged(spans))
    for pattern, callback in _WHOLE_VALUE_RULES:
        value = pattern.sub(callback, value)
    value = _hidden(value, _merged(span for pattern, find in _NAMED_VALUE_RULES for span in find(pattern, value)))
    for pattern, callback in _LAST_RULES:
        value = pattern.sub(callback, value)
    return value


def _hidden(value: str, spans: list[tuple[int, int]]) -> str:
    kept, end = [], 0
    for start, stop in spans:
        kept += [value[end:start], REDACTION_MARKER, line_breaks(value[start:stop])]
        end = stop
    return "".join(kept) + value[end:]


def credential_spans(
    value: str, *, shape_only: bool = False, never_code: bool = False,
) -> list[tuple[int, int]]:
    """Merged regions of ``value`` that the rules would change.

    Each rule runs on the original text, so a region is reported even when an
    earlier rule would already have rewritten it. ``shape_only`` limits the
    regions to rules that recognize a credential by its own text;
    ``never_code`` adds URL userinfo and cookie values to those.
    Text with terminal codes is also read as a terminal shows it.
    """
    selected = _SHAPE_PATTERNS if shape_only else _NEVER_CODE_PATTERNS if never_code else None
    spans = spans_with_codes(value, lambda text: _spans(text, selected))
    return _spans(value, selected) if spans is None else _merged(spans)


def _spans(value: str, selected: frozenset[re.Pattern[str]] | None = None) -> list[tuple[int, int]]:
    spans = [
        span for pattern, rewrite in (*_WHOLE_VALUE_RULES, *_LAST_RULES) if selected is None or pattern in selected
        for match in pattern.finditer(value) if (span := _changed_span(match, rewrite(match)))
    ]
    for pattern, find in _NAMED_VALUE_RULES:
        if selected is None or pattern in selected:
            spans += find(pattern, value)
    return _merged(spans)


def _changed_span(match: re.Match[str], new: str) -> tuple[int, int] | None:
    """The part of a match that its rewritten text changes."""
    old = match.group(0)
    limit = min(len(old), len(new))
    # Trim only text outside the markers: a value whose edge happens
    # to equal a marker character is still part of the span.
    first = new.find(REDACTION_MARKER)
    if first >= 0:
        head_limit = first
        tail_limit = len(new) - new.rfind(REDACTION_MARKER) - len(REDACTION_MARKER)
    else:
        head_limit = tail_limit = limit
    head = 0
    while head < min(limit, head_limit) and old[head] == new[head]:
        head += 1
    tail = 0
    while tail < min(limit - head, tail_limit) and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    return (match.start() + head, match.end() - tail) if head + tail < len(old) else None


def _merged(spans: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def contains_credential(value: str) -> bool:
    """Whether text carries a recognized credential; hex digests and plain URLs do not count."""
    return bool(value) and sanitize_credential_text(value) != value


def sanitize_credential_data(value: Any) -> Any:
    """Recursively sanitize strings and explicit credential-keyed values."""
    if isinstance(value, str):
        return sanitize_credential_text(value)
    if isinstance(value, Mapping):
        safe: dict[Any, Any] = {}
        for key, child in value.items():
            sanitized = sanitize_credential_data(child)
            normalized_key = (
                key.strip().strip("\"'").casefold()
                if isinstance(key, str)
                else ""
            )
            if (
                isinstance(key, str)
                and _is_credential_key(normalized_key)
                and child is not None
                and not isinstance(child, (Mapping, list, tuple))
            ):
                if isinstance(child, str):
                    sanitized = sanitize_credential_text(child)
                    authorization = (
                        _AUTH_VALUE_RE.fullmatch(child.strip())
                        if normalized_key == "authorization" and len(child.split()) > 1
                        else None
                    )
                    if (
                        authorization is not None
                        and not _is_placeholder(
                            authorization.group("value")
                        )
                    ):
                        sanitized = (
                            f"{authorization.group('scheme')} "
                            f"{REDACTION_MARKER}"
                        )
                    if sanitized == child and not _is_placeholder(authorization.group("value") if authorization else child):
                        sanitized = REDACTION_MARKER
                else:
                    sanitized = REDACTION_MARKER
            safe[key] = sanitized
        return safe
    if isinstance(value, list):
        return [sanitize_credential_data(item) for item in value]
    if isinstance(value, tuple):
        return tuple(sanitize_credential_data(item) for item in value)
    return value
