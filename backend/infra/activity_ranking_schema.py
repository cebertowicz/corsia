"""Durable state for the person's activity queue: its order, nudges, places and the person's day.

``ask_places`` holds one row per (person, ask key) that someone placed: the person's side, the
lead's side and the asker's date. It owns only the place, never the ask: the ask's existence, text
and closing stay with its source, and the row joins on Activity's row key. Today or Later is worked
out at read time (``plans.ask_place_rules``); nothing fires at a date. ``plans.ask_place`` is its
one writer of places. ``orphan_since`` is the nightly retention run's: when it first found the
row's ask gone from Activity (``plans.ask_place_retention``); any place write clears it.

``activity_rank_nudges`` holds one row per (person, scope): the last note about new asks, where its
lead's review stands (``plans.ask_review`` writes it) and where its lead's read of new asks does
(``plans.ask_arrivals``).

``person_settings`` holds the person's time zone, the one value every reader uses to tell which
day it is for them. It is seeded from the machine's zone and then written only from the person's
own session (``PUT /api/me/time-zone``).
"""

ACTIVITY_RANKING_SQL = """
CREATE TABLE IF NOT EXISTS activity_ranks (
    user_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    item_key TEXT NOT NULL,
    position INTEGER NOT NULL,
    reason TEXT NOT NULL,
    ranked_by TEXT NOT NULL,
    ranked_at TEXT NOT NULL,
    PRIMARY KEY (user_id, scope, item_key)
);
CREATE TABLE IF NOT EXISTS activity_rank_nudges (
    user_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    last_enqueued_at TEXT NOT NULL,
    seen_keys TEXT NOT NULL DEFAULT '[]',
    today_empty INTEGER,
    review_at TEXT,
    review_lead TEXT,
    review_seq INTEGER,
    review_started_at TEXT,
    review_basis TEXT,
    review_pages TEXT,
    reviewed_by TEXT,
    arrivals_upto INTEGER,
    arrivals_pages TEXT,
    PRIMARY KEY (user_id, scope)
);
"""

ASK_PLACES_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ask_places (
    user_id TEXT NOT NULL,
    ask_key TEXT NOT NULL,
    person_place TEXT CHECK (person_place IN ('later','today')),
    person_until TEXT CHECK (person_until IS NULL OR person_place='later'),
    person_set_at TEXT,
    lead_place TEXT CHECK (lead_place IN ('later','today')),
    lead_until TEXT CHECK (lead_until IS NULL OR lead_place='later'),
    lead_reason TEXT,
    lead_id TEXT,
    lead_marker TEXT,
    lead_set_at TEXT,
    asker_due TEXT,
    asker_id TEXT,
    asker_set_at TEXT,
    ask_instance TEXT,
    orphan_since TEXT,
    PRIMARY KEY (user_id, ask_key)
);
CREATE INDEX IF NOT EXISTS idx_ask_places_key ON ask_places(ask_key);
CREATE TABLE IF NOT EXISTS person_settings (
    user_id TEXT PRIMARY KEY,
    time_zone TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""
