"""The cloud reviewer's unavailability error; host-access reviewer code imports ``CCUnavailableError``."""

from __future__ import annotations


class CCUnavailableError(Exception):
    """Raised when the configured cloud reviewer cannot serve the request."""
