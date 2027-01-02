"""What a field of a known line may match, what is written for it, and how a shape is built."""

from __future__ import annotations

import errno
import re
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from typing import NamedTuple

# --- field kinds: what a field may match, and what is written for it ----------

_ERROR_PHRASES = (
    "[load_safetensors] Failed to open",
    "[load] Failed to open",
    "[read] Unable to read",
    "[save_safetensors] Failed to open",
    "[write] Unable to write",
)
_ERRNO = re.compile(r"\[Errno ([0-9]{1,4})\]")
_FINISH_REASONS = ("stop", "length", "tool_calls", "abort", "error", "None")
_ROUTES = frozenset({
    "/v1/chat/completions", "/v1/completions", "/v1/messages", "/v1/messages/count_tokens",
    "/v1/responses", "/v1/embeddings", "/v1/rerank", "/v1/models", "/v1/models/status",
    "/v1/decisions", "/v1/systemone", "/v1/tokenize", "/v1/detokenize", "/tokenize",
    "/detokenize", "/health", "/api/status", "/v1/audio/process", "/v1/audio/speech",
    "/v1/audio/transcriptions", "/v1/audio/voices", "/v1/web/search", "/v1/web/fetch",
    "/v1/mcp/execute", "/v1/mcp/servers", "/v1/mcp/tools", "/admin/api/login",
})


@dataclass(frozen=True)
class Known:
    """What CORSIA itself knows about the server, the only source for names."""

    models: frozenset[str] = frozenset()
    cache_folder: str | None = None


def _as_is(value: str, known: Known) -> str:
    return value


def _one_of(allowed: tuple[str, ...], other: str) -> Callable[[str, Known], str]:
    def check(value: str, known: Known) -> str:
        return next((word for word in allowed if word == value), other)

    return check


def _error(value: str, known: Known) -> str:
    numbered = _ERRNO.match(value)
    if numbered:
        number = int(numbered.group(1))
        name = errno.errorcode.get(number)
        if name:
            return f"[Errno {number}] {name}"
    return next((p for p in _ERROR_PHRASES if value.startswith(p)), "error text left out")


def _model(value: str, known: Known) -> str:
    return next((name for name in known.models if name == value), "[name left out]")


def _folder(value: str, known: Known) -> str:
    folder = known.cache_folder
    return folder if folder is not None and folder == value else "[folder left out]"


def _route(value: str, known: Known) -> str:
    return next((route for route in _ROUTES if route == value), "other path")


def _status(value: str, known: Known) -> str:
    return next((str(s.value) for s in HTTPStatus if str(s.value) == value), "other status")


def _cache_file(value: str, known: Known) -> str:
    found = re.fullmatch(r".*/([0-9a-f]{16})[0-9a-f]{0,112}\.safetensors", value)
    return f"block {found.group(1)}" if found else "[file left out]"


_N = r"[0-9]{1,18}"
_SIZE = r"-?[0-9]{1,15}(?:\.[0-9]{1,3})? ?(?:B|KB|MB|GB|TB|PB)"
_NUM = r"[0-9]{1,15}(?:\.[0-9]{1,6})?"

#: kind -> (regex, render). ``render`` None means the text is matched and thrown away.
#: A left-out part with a written field after it is a ``word``, never a ``drop``. ``rest``
#: and ``error`` take all they can, so only the line's own ending may follow them.
_KINDS: dict[str, tuple[str, Callable[[str, Known], str] | None]] = {
    "n": (_N, _as_is),
    "int": (r"-?" + _N, _as_is),
    "num": (_NUM, _as_is),
    "size": (_SIZE, _as_is),
    "hex": (r"[0-9a-f]{16}", _as_is),
    "bool": (r"True|False", _as_is),
    "limit": (r"None|" + _N, _as_is),
    "ttft": (r"unavailable|" + _NUM + "s", _as_is),
    "source": (r"[a-z-]{1,40}", _one_of(("background", "inline-fallback"), "other")),
    "tier": (r"[a-z_]{1,40}", _one_of(("safe", "balanced", "aggressive", "custom"), "other")),
    "pressure": (r"[A-Za-z]{1,20}", _one_of(("ok", "soft", "hard", "Ok", "Soft", "Hard"), "other")),
    "switch": (r"enabled|disabled", _as_is),
    "engine": (r"distributed|Splash", _as_is),
    "finish": (r"[A-Za-z_]{0,40}", _one_of(_FINISH_REASONS, "other")),
    "method": (r"GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS", _as_is),
    "arrow": (r"→|->", lambda value, known: "->"),
    "unhandled": (r" \(unhandled\)", _as_is),
    "mark": (r" e2e", _as_is),
    "model": (r".{0,300}?", _model),
    "folder": (r".{0,4096}?", _folder),
    "route": (r"/\S{0,4096}", _route),
    "status": (r"[1-5][0-9]{2}", _status),
    "file": (r".{0,4096}?", _cache_file),
    "error": (r".*", _error),
    "drop": (r".{0,4096}?", None),
    "word": (r"[^\s:]{1,200}", None),
    "rest": (r".*", None),
}

_TOKEN = re.compile(r"\{([a-z_0-9]+):([a-z]+)\}|(⟨)|(⟩)")


class Shape(NamedTuple):
    logger: str
    pattern: re.Pattern[str]
    kinds: dict[str, str]
    template: str

    def rebuild(self, message: str, known: Known) -> str | None:
        """The record's message, or None when ``message`` is not this shape."""
        found = self.pattern.fullmatch(message)
        if found is None:
            return None
        values = {
            name: render(found.group(name), known)
            for name, kind in self.kinds.items()
            if (render := _KINDS[kind][1]) is not None and found.group(name) is not None
        }
        # An optional ⟨part⟩ of the template is written only when all its fields matched.
        parts = re.split(r"⟨(.*?)⟩", self.template)
        out = []
        for index, part in enumerate(parts):
            if index % 2 and any(n not in values for n in re.findall(r"\{([a-z_0-9]+)\}", part)):
                continue
            out.append(part.format(**values))
        return "".join(out)


def _shape(logger: str, source: str, template: str) -> Shape:
    regex, kinds, at = [], {}, 0
    for token in _TOKEN.finditer(source):
        regex.append(re.escape(source[at:token.start()]))
        at = token.end()
        name, kind, opening, _closing = token.groups()
        if name:
            kinds[name] = kind
            regex.append(f"(?P<{name}>{_KINDS[kind][0]})")
        else:
            regex.append("(?:" if opening else ")?")
    regex.append(re.escape(source[at:]))
    return Shape(f"omlx.{logger}", re.compile("".join(regex)), kinds, template)


def shapes(logger: str, *pairs: tuple[str, str]) -> list[Shape]:
    return [_shape(logger, source, template) for source, template in pairs]
