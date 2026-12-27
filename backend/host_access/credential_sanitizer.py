"""Deterministic redaction for recognized credentials on model-visible surfaces.

This is intentionally a narrow sanitizer, not arbitrary data-loss prevention.
It preserves surrounding text and structure while removing credential values
in explicit headers, assignments, URLs, cookies, and private-key blocks.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
import re
from typing import Any


REDACTION_MARKER = "[REDACTED]"

_CREDENTIAL_KEY = (
    r"(?:pgpassword|"
    r"(?:[A-Za-z0-9]+[-_])*(?:"
    r"api[-_]?key|token|secret|password|passwd|credentials?|"
    r"private[-_]?key|secret[-_]access[-_]key))"
)
_SENSITIVE_KEY_RE = re.compile(
    rf"^(?:{_CREDENTIAL_KEY}|authorization|cookie)$",
    re.IGNORECASE,
)
# A quote may be escaped (\") when the text is itself JSON-encoded, such as a tool call's arguments.
_ASSIGNMENT_LABEL_RE = re.compile(
    rf"(?P<prefix>(?:(?P<key_quote>\\?[\"']){_CREDENTIAL_KEY}(?P=key_quote)"
    rf"|(?<![A-Za-z0-9_-]){_CREDENTIAL_KEY})\s*[:=]\s*)",
    re.IGNORECASE,
)
_ASSIGNMENT_RE = re.compile(
    _ASSIGNMENT_LABEL_RE.pattern +
    r"(?:(?P<quote>\\?[\"'])(?P<quoted>.*?)(?P=quote)"
    r"|(?P<bare>[^\s,;&}\]]+))",
    re.IGNORECASE,
)
_COOKIE_LABEL_RE = re.compile(r"(?P<prefix>(?<![A-Za-z0-9_-])cookie\s*=\s*)", re.IGNORECASE)
_COOKIE_ASSIGNMENT_RE = re.compile(
    _COOKIE_LABEL_RE.pattern +
    r"(?:(?P<quote>[\"'])(?P<quoted>.*?)(?P=quote)"
    r"|(?P<bare>[^\s,;&}\]]+))",
    re.IGNORECASE,
)
# GitHub's ``token`` scheme is also an everyday word ("authorization token expired"), so in
# free text it counts only before a credential-shaped value.
_TOKEN_SCHEME = r"token\s+(?=[A-Za-z0-9_.-]{20,})"
# The header name and value may each be quoted, as in a headers dict or a JSON object.
_AUTH_SCHEME_RE = re.compile(
    r"(?P<prefix>\b(?:(?:proxy-)?authorization|auth)(?:\\?[\"'])?\s*[:=]\s*(?:\\?[\"'])?"
    rf"(?:(?:bearer|basic)\s+|{_TOKEN_SCHEME}))"
    r"(?P<value>(?!\[REDACTED\])[^\s\"'`,;}\]\\]+)",
    re.IGNORECASE,
)
_AUTH_SPACE_SCHEME_RE = re.compile(
    rf"(?P<prefix>\bauthorization\s+(?:(?:bearer|basic)\s+|{_TOKEN_SCHEME}))"
    r"(?P<value>(?!\[REDACTED\])[^\s\"'`,;}\]]+)",
    re.IGNORECASE,
)
_NETRC_PASSWORD_RE = re.compile(
    r"(?P<prefix>\b(?:machine\s+\S+|default)\s+"
    r"(?:login\s+\S+\s+)?password\s+)"
    r"(?P<value>(?!\[REDACTED\])[^\s\"'`,;}\]]+)",
    re.IGNORECASE,
)
_OAUTH_TOKEN_RE = re.compile(
    r"(?P<prefix>(?<![A-Za-z0-9_-])oauth[-_]?token\s+)"
    r"(?P<value>(?!\[REDACTED\])[^\s\"'`,;}\]]+)",
    re.IGNORECASE,
)
_AUTH_VALUE_RE = re.compile(
    r"(?P<scheme>bearer|basic|token)\s+(?P<value>.+)",
    re.IGNORECASE,
)
_COOKIE_HEADER_RE = re.compile(
    r"(?P<boundary>^|[^A-Za-z0-9_-]|\\[rn])"
    r"(?P<prefix>(?P<kind>set-cookie|cookie)\s*:\s*)"
    r"(?P<value>[^\r\n\"']*)",
    re.IGNORECASE,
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

    Only content is marked safe (read_file text, grep match lines, the entries a
    knowledge search found); a failure is plain "Error..." text. So safe text
    reports success, the verdict ``infra.tool_result_errors.is_error_result``
    reads.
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


def _matched_placeholder(match: re.Match[str], value: str, group: str) -> bool:
    if _is_placeholder(value):
        return True
    end = match.end(group)
    following = match.string[end + 1:end + 2]
    return bool(
        match.string[end:end + 1] == "}"
        and (not following or following.isspace() or following in "\"'`\\,;)]}")
        and _is_placeholder(value + "}")
    )


def _is_credential_key(name: object) -> bool:
    """Whether a binding name is a recognized credential key."""
    return isinstance(name, str) and bool(_SENSITIVE_KEY_RE.fullmatch(name.strip()))


def is_credential_name(name: object) -> bool:
    """Whether a variable or header name is credential-keyed, by the rule data sanitizing applies."""
    return isinstance(name, str) and _is_credential_key(name.strip().strip("\"'").casefold())


def _redact_assignment(match: re.Match[str]) -> str:
    value = match.group("quoted")
    if value is None:
        value = match.group("bare") or ""
    if _matched_placeholder(match, value, "quoted" if match.group("quoted") is not None else "bare"):
        return match.group(0)
    quote = match.group("quote") or ""
    return f"{match.group('prefix')}{quote}{REDACTION_MARKER}{quote}"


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


def _redact_space_value(match: re.Match[str]) -> str:
    if _matched_placeholder(match, match.group("value"), "value"):
        return match.group(0)
    return match.group("prefix") + REDACTION_MARKER


def _redact_auth_scheme(match: re.Match[str]) -> str:
    if _matched_placeholder(match, match.group("value"), "value"):
        return match.group(0)
    return match.group("prefix") + REDACTION_MARKER


def _redact_token_prefix(_match: re.Match[str]) -> str:
    return REDACTION_MARKER


_TOKEN_PREFIX_RE = re.compile(
    r"\b(?:sk-(?:ant-)?|gh[pousr]_|github_pat_|glpat-|xox[a-z]-|xoxe\.xox[a-z]-|xapp-|AIza|ya29\.|dop_v1_)"
    r"[A-Za-z0-9_-]{16,}|\b(?:AKIA|ASIA)[0-9A-Z]{12,}\b"
    # A signed JWT, made of a base64url JSON header and payload (both open with eyJ) and a signature.
    r"|\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{16,}"
)

# Detect embedded shapes even where a preceding word character hides their boundary.
_TOKEN_SHAPE_ANYWHERE_RE = re.compile(_TOKEN_PREFIX_RE.pattern.replace(r"\b", ""))

_Rules = tuple[tuple[re.Pattern[str], Callable[[re.Match[str]], str]], ...]
# Applied in this order; sanitize_credential_text and credential_spans share them.
_WHOLE_VALUE_RULES: _Rules = (
    (_PEM_PRIVATE_KEY_RE, _redact_private_key),
    (_URL_USERINFO_RE, _redact_url_userinfo),
    (_COOKIE_HEADER_RE, _redact_cookie_header),
)
# These hide the next word, which may itself be a label (see _labelled_values). Each reads the text
# as it was before the others changed it, so a label one of them hides still hides its own value.
_NEXT_WORD_RULES: _Rules = (
    (_AUTH_SCHEME_RE, _redact_auth_scheme),
    (_AUTH_SPACE_SCHEME_RE, _redact_space_value),
    (_NETRC_PASSWORD_RE, _redact_space_value),
    (_OAUTH_TOKEN_RE, _redact_space_value),
    (_ASSIGNMENT_RE, _redact_assignment),
    (_COOKIE_ASSIGNMENT_RE, _redact_assignment),
)
_RULES: _Rules = (*_WHOLE_VALUE_RULES, *_NEXT_WORD_RULES, (_TOKEN_PREFIX_RE, _redact_token_prefix))
# Rules that recognize a credential by its own text, not by a key or header
# around it. Their matches stay secret whatever the text parses as.
_SHAPE_PATTERNS = frozenset({_PEM_PRIVATE_KEY_RE, _TOKEN_PREFIX_RE})
# Rules whose matches are never code or prose, whatever the text lexes as: a
# credential's own shape, URL userinfo, and cookie values.
_NEVER_CODE_PATTERNS = _SHAPE_PATTERNS | {
    _URL_USERINFO_RE, _COOKIE_HEADER_RE, _COOKIE_ASSIGNMENT_RE,
}
# The label alone, and the quote its value may open with, for the rules whose value can run on over further labels.
_LABEL_RES = {
    _ASSIGNMENT_RE: (_ASSIGNMENT_LABEL_RE, re.compile(r"\\?[\"']")),
    _COOKIE_ASSIGNMENT_RE: (_COOKIE_LABEL_RE, re.compile(r"[\"']")),
}


def _labelled_values(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    """Each label with its value, in order, also a label that stands inside the value before it."""
    label_re, quote_re = _LABEL_RES.get(pattern, (pattern, None))
    at = bare_end = 0
    while label := label_re.search(text, at):
        at = label.end("prefix")
        if at < bare_end and not (quote_re and quote_re.match(text, at)):
            continue  # Its value ends where the one it stands in ends, which is hidden already.
        match = pattern.match(text, label.start())
        if match is None:
            continue
        if match.groupdict().get("quote") is None:
            bare_end = match.end()
        yield match


def sanitize_credential_text(value: str) -> str:
    """Redact recognized credential values while retaining useful context."""
    if not isinstance(value, str) or not value:
        return value
    for pattern, callback in _WHOLE_VALUE_RULES:
        value = pattern.sub(callback, value)
    kept, end = [], 0
    for start, stop in _changed_spans(value, _NEXT_WORD_RULES):
        kept += [value[end:start], REDACTION_MARKER]
        end = stop
    return _TOKEN_PREFIX_RE.sub(_redact_token_prefix, "".join(kept) + value[end:])


def credential_spans(
    value: str, *, shape_only: bool = False, never_code: bool = False,
) -> list[tuple[int, int]]:
    """Merged regions of ``value`` that the rules would change.

    Each rule runs on the original text, so a region is reported even when an
    earlier rule would already have rewritten it. ``shape_only`` limits the
    regions to rules that recognize a credential by its own text;
    ``never_code`` adds URL userinfo and cookie values to those.
    """
    selected = _SHAPE_PATTERNS if shape_only else _NEVER_CODE_PATTERNS if never_code else None
    return _changed_spans(
        value, tuple(rule for rule in _RULES if selected is None or rule[0] in selected),
    )


def _changed_spans(value: str, rules: _Rules) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for pattern, callback in rules:
        labelled = (pattern, callback) in _NEXT_WORD_RULES
        for match in _labelled_values(pattern, value) if labelled else pattern.finditer(value):
            old, new = match.group(0), callback(match)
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
            if head + tail < len(old):
                spans.append((match.start() + head, match.end() - tail))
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
                        if normalized_key == "authorization"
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
