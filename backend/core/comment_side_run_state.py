"""Per-run state for comment side runs, keyed by fork_id.

A restart ends every side run, so this is memory, never the database. One home for what a running side
run accumulates: its writes and follow-ups, when it started and what its provider calls measured, how it
started and what stopped it, and the once-a-run flags its end line and wrap-up read. The runtime owns
these objects and mutates them in place; this module only declares them so the group sits in one place."""

from __future__ import annotations

from collections import Counter

_starting: set[str] = set()
# Page and comment writes per running side run: the end's news row counts them, and the progress note
# lists each while main is on related work.
_steps: dict[str, Counter] = {}
_follow_ups: dict[str, list[tuple[str, str]]] = {}  # each follow-up's id and title, in the order added
# For the run's one end line: when it started, and what its provider calls measured.
_started: dict[str, float] = {}
_spend: dict[str, Counter] = {}
# How the run started: warm (an exact copy) or not at all, and the case that stopped it.
_start_mode: dict[str, str] = {}
_start_case: dict[str, str] = {}
# The once-flag: the runs that have heard the wrap-up. Set when the line is carried below a result,
# cleared when the run is forgotten.
_done: set[str] = set()
