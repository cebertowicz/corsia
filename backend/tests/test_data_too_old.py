"""Data below the lowest registered upgrade step is refused before anything is touched."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from infra import data_version, database_migrations, startup_progress
from infra.migration_plan import UPGRADING_RELEASE, DataTooOldError, MigrationError, plan_steps
from infra.schema import SCHEMA_VERSION
from service_script_fixtures import fake_checkout

REPO = Path(__file__).resolve().parents[2]
FLOOR = min(database_migrations.MIGRATIONS)


def _database(path: Path, version: int) -> Path:
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE kept (value TEXT)")
    connection.execute("INSERT INTO kept VALUES ('keep me')")
    connection.execute(f"PRAGMA user_version={version}")
    connection.commit()
    connection.close()
    return path


def test_the_floor_is_the_lowest_registered_step():
    steps = {7: None, 8: None}
    assert plan_steps(7, 9, steps) == [7, 8]
    with pytest.raises(DataTooOldError, match="can’t upgrade it. Your data wasn’t changed."):
        plan_steps(6, 9, steps)


def test_no_registered_steps_and_a_gap_above_the_floor_keep_their_own_message():
    for version, steps in ((1, {}), (8, {7: None})):
        with pytest.raises(MigrationError, match=f"no migration registered from schema version {version}") as refused:
            plan_steps(version, 9, steps)
        assert not isinstance(refused.value, DataTooOldError)


def test_startup_refuses_old_data_before_any_lock_backup_or_write(tmp_path):
    from infra.database import SchemaVersionError, initialize_schema

    path = _database(tmp_path / "corsia.db", FLOOR - 1)
    before = path.read_bytes()
    connection = sqlite3.connect(path)
    statements: list[str] = []
    connection.set_trace_callback(statements.append)
    try:
        with pytest.raises(SchemaVersionError, match="from before CORSIA"):
            initialize_schema(connection)
    finally:
        connection.close()
    assert all(statement.startswith(("PRAGMA user_version", "SELECT")) for statement in statements), statements
    assert path.read_bytes() == before
    assert [entry.name for entry in tmp_path.iterdir()] == ["corsia.db"]


def test_startup_progress_gives_the_refusal_apart_from_the_diagnostic(tmp_path):
    import json

    from infra.database import SchemaVersionError

    def failed(error: BaseException) -> dict:
        with pytest.raises(type(error)):
            with startup_progress.publishing(tmp_path):
                raise error
        return json.loads((tmp_path / startup_progress.FILE_NAME).read_text())

    refused = SchemaVersionError(str(DataTooOldError()))
    refused.__cause__ = DataTooOldError()
    shown = failed(refused)["refusal"]
    assert shown["terminal"] == str(DataTooOldError())
    assert shown["release"]["url"] in shown["terminal"]
    # The app's window opens the release from a button, so its words don't carry the address.
    assert shown["release"]["version"] in shown["message"]
    assert shown["release"]["url"] not in shown["message"]
    ordinary = failed(RuntimeError("database locked"))
    assert (ordinary["error"], ordinary["refusal"]) == ("database locked", None)


def test_the_version_is_the_committed_one_not_the_file_headers(tmp_path):
    path = tmp_path / "corsia.db"
    service = sqlite3.connect(path)
    service.execute("PRAGMA journal_mode=WAL")
    service.execute("PRAGMA wal_autocheckpoint=0")
    service.execute("CREATE TABLE kept (value TEXT)")
    service.execute("PRAGMA user_version=5")
    service.commit()
    service.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    service.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    service.commit()
    try:
        assert int.from_bytes(path.read_bytes()[60:64], "big") == 5
        assert data_version.stored_data_version(path) == SCHEMA_VERSION
    finally:
        service.close()


def test_a_missing_or_empty_database_has_no_version(tmp_path):
    assert data_version.stored_data_version(tmp_path / "missing.db") is None
    sqlite3.connect(tmp_path / "empty.db").close()
    (tmp_path / "empty.db").touch()
    assert data_version.stored_data_version(tmp_path / "empty.db") is None
    assert not data_version.data_too_old(None)


def _restart(command: str, state: Path, tmp_path: Path, force: str) -> tuple[subprocess.CompletedProcess, Path]:
    trace = tmp_path / "effects.log"
    result = subprocess.run(
        ["/bin/bash", "-c", """
ok() { :; }
warn() { :; }
fail() { printf 'FAIL: %s\\n' "$*"; }
source scripts/corsia.d/runtime.sh
source scripts/corsia.d/service.sh
lifecycle_say() { printf '%s\\n' "$1"; }
service_installed() { return 1; }
require_port_served_by_this_checkout() { return 0; }
is_backend_running() { return 0; }
drain_and_wait() { printf 'drain\\n' >> "$TRACE"; }
bounce_server() { printf 'bounce\\n' >> "$TRACE"; }
""" + command],
        cwd=REPO, text=True, capture_output=True, timeout=60, check=False,
        env={
            "PATH": os.environ["PATH"], "HOME": str(tmp_path), "TRACE": str(trace), "FORCE": force,
            "PYTHON": sys.executable, "BACKEND_DIR": str(REPO / "backend"), "BACKEND_PORT": "9999",
            "SELF_CHECKOUT": str(tmp_path / "checkout"), "CORSIA_DIR": str(tmp_path / "checkout"),
            "CORSIA_STATE_DIR": str(state), "CORSIA_WORKSPACE": str(tmp_path / "workspace"),
        },
    )
    return result, trace


def _prepare_build(tmp_path: Path) -> None:
    stage = tmp_path / "checkout/frontend/node_modules/.corsia-dist-stage"
    stage.mkdir(parents=True)
    Path(f"{stage}.prepared").touch()


@pytest.mark.parametrize("force", ["false", "true"])
@pytest.mark.parametrize("command, prepared", [
    ("restart_prepared", True), ("restart_current_release", True), ("restart_current_release", False),
])
def test_a_restart_refuses_old_data_before_it_drains_or_stops(tmp_path, command, prepared, force):
    if prepared:
        _prepare_build(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    database = _database(state / "corsia.db", FLOOR - 1)
    before = database.read_bytes()
    result, trace = _restart(command, state, tmp_path, force)
    assert result.returncode != 0
    assert result.stdout.count("FAIL: This data is from before CORSIA") == 1, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    assert "Do this now: install CORSIA" in lines[0]
    # v0.5.3 can't record its restart in data below version 114, so there it doesn't wait for running work.
    assert lines[1] == "Let your agents finish what they’re working on first: the restart below can cut it off."
    assert lines[2] == f"In {tmp_path / 'checkout'}, run:"
    # The script spells the release out itself, so a changed release must change here too.
    tag = f"v{UPGRADING_RELEASE['version']}"
    assert lines[4] == f"  git fetch origin tag {tag} && git checkout {tag}"
    assert UPGRADING_RELEASE["url"].endswith(f"/{tag}")
    assert not trace.exists()
    assert database.read_bytes() == before


@pytest.mark.parametrize("content", [None, b"not a database" * 100])
@pytest.mark.parametrize("command, effects", [("restart_prepared", "drain\nbounce\n"), ("restart_current_release", "bounce\n")])
def test_a_restart_goes_on_when_the_data_is_current_or_unreadable(tmp_path, command, effects, content):
    state = tmp_path / "state"
    state.mkdir()
    if content is None:
        _database(state / "corsia.db", SCHEMA_VERSION)
    else:
        (state / "corsia.db").write_bytes(content)
    result, trace = _restart(command, state, tmp_path, "false")
    assert trace.read_text() == effects, result.stdout + result.stderr


def _service_restart(tmp_path: Path, system: str, version: int) -> tuple[subprocess.CompletedProcess, Path]:
    """Run the real command in a copied checkout whose service functions only record that they ran."""
    checkout, trace = fake_checkout(tmp_path / "checkout"), tmp_path / "effects.log"
    for route in ("service.sh", "systemd.sh"):
        with (checkout / "scripts/corsia.d" / route).open("a") as script:
            for effect in ("service_restart", "service_stop", "service_install", "drain_and_wait"):
                script.write(f"\n{effect}() {{ echo {route}:{effect} >> '{trace}'; }}\n")
    binary, state = tmp_path / "bin", tmp_path / "state"
    binary.mkdir()
    state.mkdir()
    for name, body in {"uname": f"echo {system}", "launchctl": "exit 1", "systemctl": "exit 1"}.items():
        (binary / name).write_text(f"#!/bin/sh\n{body}\n")
        (binary / name).chmod(0o755)
    _database(state / "corsia.db", version)
    result = subprocess.run(
        ["/bin/bash", str(checkout / "scripts/corsia"), "service", "restart"],
        text=True, capture_output=True, timeout=60, check=False,
        env={
            "PATH": f"{binary}:/usr/bin:/bin", "HOME": str(tmp_path / "home"), "BACKEND_PORT": "3999",
            "CORSIA_PYTHON": sys.executable, "CORSIA_WORKSPACE": str(tmp_path / "workspace"), "CORSIA_STATE_DIR": str(state),
            "CORSIA_ENV_FILE": str(tmp_path / "missing.env"),
        },
    )
    return result, trace


@pytest.mark.parametrize("system, route", [("Darwin", "service.sh"), ("Linux", "systemd.sh")])
def test_a_service_restart_refuses_old_data_before_any_effect(tmp_path, system, route):
    (tmp_path / "old").mkdir()
    result, trace = _service_restart(tmp_path / "old", system, FLOOR - 1)
    assert result.returncode != 0
    assert (result.stdout + result.stderr).count("This data is from before CORSIA") == 1, result.stdout + result.stderr
    assert not trace.exists()
    (tmp_path / "current").mkdir()
    result, trace = _service_restart(tmp_path / "current", system, SCHEMA_VERSION)
    assert result.returncode == 0, result.stdout + result.stderr
    assert trace.read_text() == f"{route}:service_restart\n"


def test_an_app_managed_install_never_prints_the_source_checkout_steps(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    _database(state / "corsia.db", FLOOR - 1)
    command = "source scripts/corsia.d/app_mode.sh; app_mode_install_overrides; restart_current_release"
    result, trace = _restart(command, state, tmp_path, "false")
    assert (result.stdout, trace.read_text()) == ("", "bounce\n"), result.stderr
    result, _ = _restart(command.replace("restart_current_release", "refuse_update_of_data_too_old"), state, tmp_path, "false")
    assert (result.returncode, result.stdout) == (0, ""), result.stderr
