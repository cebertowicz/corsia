"""Every managed oMLX lifecycle event is also a service-log line, so an upgrade's outcome can be read there (#3809)."""

from __future__ import annotations

import logging
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from llm.providers import omlx_restart as restart  # noqa: E402

SID = "ns-event-log-test"
LOGGER = "llm.providers.omlx.restart"


@pytest.fixture
def events(monkeypatch):
    seen: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(restart, "emit_product_event", lambda cat, action, properties=None: seen.append((cat, action, properties)))
    return seen


def lines(caplog) -> list[tuple[int, str]]:
    return [(r.levelno, r.getMessage()) for r in caplog.records if r.name == LOGGER]


def test_a_completed_upgrade_logs_its_version_at_info(caplog, events):
    caplog.set_level(logging.INFO, logger=LOGGER)
    restart.emit(SID, "restart.completed", status="upgrade", version="0.8.5")
    assert lines(caplog) == [(logging.INFO, f"oMLX {SID} restart.completed status=upgrade version=0.8.5")]
    assert events == [("model_server", "restart.completed",
                       {"provider": "omlx", "server_id": SID, "status": "upgrade", "version": "0.8.5"})]


@pytest.mark.parametrize("action,reason", [
    ("restart.skipped", "not_idle"),
    ("restart.skipped", "loaded_unknown"),
    ("restart.failed", "busy"),
    ("restart.failed", "drain_timeout"),
    ("restart.failed", "stop_failed"),
])
def test_a_skipped_or_failed_upgrade_logs_its_reason_at_warning(caplog, events, action, reason):
    caplog.set_level(logging.INFO, logger=LOGGER)
    restart.emit(SID, action, status="upgrade", reason=reason)
    assert lines(caplog) == [(logging.WARNING, f"oMLX {SID} {action} status=upgrade reason={reason}")]


def test_a_failed_reload_names_the_missing_models(caplog, events):
    caplog.set_level(logging.INFO, logger=LOGGER)
    restart.emit(SID, "restart.failed", status="upgrade", reason="reload_failed", missing=["a-4bit", "b-8bit"])
    assert lines(caplog) == [
        (logging.WARNING, f"oMLX {SID} restart.failed status=upgrade reason=reload_failed missing=['a-4bit', 'b-8bit']"),
    ]


def test_an_attempt_logs_at_info_and_an_unexpected_exit_at_warning(caplog, events):
    caplog.set_level(logging.INFO, logger=LOGGER)
    restart.emit(SID, "restart.attempted", attempt=1, status="upgrade")
    restart.emit(SID, "exit.unexpected", status="signal 9", loaded_models=1)
    assert lines(caplog) == [
        (logging.INFO, f"oMLX {SID} restart.attempted attempt=1 status=upgrade"),
        (logging.WARNING, f"oMLX {SID} exit.unexpected status=signal 9 loaded_models=1"),
    ]


def test_an_event_with_no_properties_logs_just_its_name(caplog, events):
    caplog.set_level(logging.INFO, logger=LOGGER)
    restart.emit(SID, "exit.intent_unknown")
    assert lines(caplog) == [(logging.WARNING, f"oMLX {SID} exit.intent_unknown")]
