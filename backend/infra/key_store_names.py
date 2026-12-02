"""The shape of a Settings › Credentials entry's short name, apart from the store so pure modules can use it."""

from __future__ import annotations

import re

#: Lowercase letters, digits and hyphens, up to 40 characters.
NAME_PATTERN = re.compile(r"^[a-z0-9-]{1,40}$")
