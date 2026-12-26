"""The home-directory path pattern shared by the scrub and private-scan checks.

Kept as a plain literal and explicitly exempted via `hardcoded-path-or-id`'s
own `allow_files` setting in `tools/antipatterns/default-config.toml`, rather
than routed through a data-file indirection to dodge the AST scan: this file
legitimately owns a canonical copy of that rule's own pattern, needed at
runtime by the docs-drift checks, and the exemption is recorded where an
owner reviewing the anti-pattern config can see and revoke it.

Covers the macOS (``/Users/``) and Linux (``/home/``) forms. ``/home/`` is also
an ordinary folder or URL segment, so it counts only where it starts a path:
not after a letter, digit, dot, dash or slash, except right after ``file://``
or a written-out newline, tab or carriage-return escape.

The one capture group isolates the segment after the prefix so callers can
classify it (e.g. an ellipsis placeholder) without re-deriving the prefix
length as a second, separately-maintained literal. It ends at a backslash, so
an escape written out after a name is not read as part of the name. A backslash
before ``u`` or ``x`` stays in: it writes out a character, often a letter of the
name.
"""

from __future__ import annotations

import re

HOME_PATH_RE = re.compile(
    r"(?:/Users/|(?:(?<![A-Za-z0-9.\-/])|(?<=file://)|(?<=\\[ntr]))/home/)((?:[^/\s`)\"'\\]|\\[ux])+)"
)
