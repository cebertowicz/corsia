"""Config loader for the anti-pattern detector.

All settings live in `default-config.toml`, shipped with the package.

Top-level shape:
    [global]
    exclude_globs = ["**/__pycache__/**", "**/.git/**", ...]

    [rules.<rule_id>]
    enabled = true
    severity = "warning"            # override the rule's default
    extra = { ... }                 # rule-specific tuning

Python 3.11+ stdlib `tomllib` is used (read-only TOML parsing).
"""

from __future__ import annotations

import tomllib
from pathlib import Path


_DEFAULT_CONFIG_NAME = "default-config.toml"


def load_config() -> dict:
    """Load the shipped config.

    Raises when the file is missing or unreadable: an empty config would run
    the rules without the severities and exclusions the gate depends on.

    Returns:
        The config dict. Always present keys: `global`, `rules`.
    """
    with (Path(__file__).resolve().parent / _DEFAULT_CONFIG_NAME).open("rb") as fh:
        config = tomllib.load(fh)
    config.setdefault("global", {})
    config.setdefault("rules", {})
    return config


def rule_settings(config: dict, rule_id: str) -> dict:
    """Return the settings for a single rule.

    Defaults: `{"enabled": True}`. Severity, exclude_globs, and any
    rule-specific knobs are filled in from config when present.
    """
    section = config.get("rules", {}).get(rule_id, {})
    out = {"enabled": True}
    out.update(section)
    return out


def global_exclude_globs(config: dict) -> list[str]:
    """Return the list of file globs to skip across all rules."""
    return list(config.get("global", {}).get("exclude_globs", []))


def test_path_globs(config: dict) -> list[str]:
    """Return the globs that mark a file as a test path.

    Used by rules like `mock-where-real-needed` to skip test files.
    """
    return list(config.get("global", {}).get("test_path_globs", []))
