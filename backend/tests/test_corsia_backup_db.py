"""Regression coverage for the operational SQLite backup path resolver."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from infra.platform_paths import default_state_root


def _write_marker_database(path: Path, marker: str, *, wal: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    database = sqlite3.connect(path)
    try:
        if wal:
            # CORSIA's own database is in WAL mode, and a copy of it inherits that.
            database.execute("PRAGMA journal_mode=WAL")
        database.execute("CREATE TABLE marker (value TEXT NOT NULL)")
        database.execute("INSERT INTO marker(value) VALUES (?)", (marker,))
        database.commit()
    finally:
        database.close()


def _run_backup(home: Path, **environment_overrides: str) -> str:
    script = Path(__file__).resolve().parents[2] / "scripts" / "corsia-backup-db"
    environment = os.environ.copy()
    environment["HOME"] = str(home)
    environment.pop("CORSIA_WORKSPACE", None)
    environment.pop("CORSIA_STATE_DIR", None)
    environment.update(environment_overrides)
    result = subprocess.run(
        [str(script)],
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    backups = list((home / "backups" / "corsia").glob("corsia-*.db"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as database:
        return database.execute("SELECT value FROM marker").fetchone()[0]


def _write_v2_bootstrap(home: Path, workspace: Path, state_root: Path) -> None:
    bootstrap = home / ".corsia" / "config.json"
    bootstrap.parent.mkdir(parents=True)
    bootstrap.write_text(
        json.dumps(
            {
                "version": 2,
                "workspace": {
                    "id": "workspace-test",
                    "name": "Test",
                    "root": str(workspace),
                },
                "state_root": str(state_root),
            }
        ),
        encoding="utf-8",
    )


def test_backup_uses_v2_bootstrap_state_root(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    state_root = tmp_path / "state"
    workspace.mkdir()
    _write_marker_database(state_root / "corsia.db", "canonical-state")
    _write_marker_database(
        workspace / ".corsia" / "corsia.db",
        "stale-workspace-state",
    )
    stale_override = tmp_path / "stale-override"
    _write_marker_database(
        stale_override / ".corsia" / "corsia.db",
        "stale-environment-state",
    )
    _write_v2_bootstrap(home, workspace, state_root)

    assert _run_backup(home, CORSIA_WORKSPACE=str(stale_override)) == "canonical-state"


def test_backup_retention_keeps_only_the_requested_count(tmp_path: Path) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    state_root = tmp_path / "state"
    workspace.mkdir()
    _write_marker_database(state_root / "corsia.db", "production-state")
    _write_v2_bootstrap(home, workspace, state_root)
    backup_dir = home / "backups" / "corsia"
    _write_marker_database(backup_dir / "corsia-20000101-000000.db", "old-state")
    _write_marker_database(backup_dir / "corsia-20000102-000000.db", "older-state")
    script = Path(__file__).resolve().parents[2] / "scripts" / "corsia-backup-db"
    environment_vars = os.environ.copy()
    environment_vars.pop("CORSIA_WORKSPACE", None)
    environment_vars.pop("CORSIA_STATE_DIR", None)

    result = subprocess.run(
        [str(script), "--keep", "1"],
        env={**environment_vars, "HOME": str(home)},
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr

    backups = list(backup_dir.glob("corsia-*.db"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as database:
        assert database.execute("SELECT value FROM marker").fetchone()[0] == (
            "production-state"
        )


def test_backup_retention_never_prunes_unrelated_files(tmp_path: Path) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    state_root = tmp_path / "state"
    workspace.mkdir()
    _write_marker_database(state_root / "corsia.db", "production-state")
    _write_v2_bootstrap(home, workspace, state_root)
    backup_dir = home / "backups" / "corsia"
    unrelated = backup_dir / "corsia-prod-20000101-000000.db"
    _write_marker_database(unrelated, "pre-collapse-backup")
    script = Path(__file__).resolve().parents[2] / "scripts" / "corsia-backup-db"
    environment_vars = os.environ.copy()
    environment_vars.pop("CORSIA_WORKSPACE", None)
    environment_vars.pop("CORSIA_STATE_DIR", None)

    result = subprocess.run(
        [str(script), "--keep", "1"],
        env={**environment_vars, "HOME": str(home)},
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert unrelated.is_file()


def test_backup_preserves_legacy_bootstrap_support(tmp_path: Path) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "legacy-workspace"
    _write_marker_database(
        workspace / ".corsia" / "corsia.db",
        "legacy-state",
    )
    bootstrap = home / ".corsia" / "config.json"
    bootstrap.parent.mkdir(parents=True)
    bootstrap.write_text(
        json.dumps({"workspace": str(workspace)}),
        encoding="utf-8",
    )

    assert _run_backup(home) == "legacy-state"


def test_backup_uses_platform_state_for_env_only_runtime(tmp_path: Path) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    state_root = default_state_root(env={}, platform=sys.platform, home=home)
    _write_marker_database(state_root / "corsia.db", "platform-state")

    assert _run_backup(home, CORSIA_WORKSPACE=str(workspace)) == "platform-state"


def test_backup_stops_when_the_bootstrap_file_cannot_be_checked(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root can search any folder")
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    corsia_dir = home / ".corsia"
    corsia_dir.mkdir(parents=True)
    (corsia_dir / "config.json").write_text("{}", encoding="utf-8")
    state_root = default_state_root(env={}, platform=sys.platform, home=home)
    _write_marker_database(state_root / "corsia.db", "platform-state")
    script = Path(__file__).resolve().parents[2] / "scripts" / "corsia-backup-db"
    environment_vars = os.environ.copy()
    environment_vars.pop("CORSIA_STATE_DIR", None)
    environment_vars.update({"HOME": str(home), "CORSIA_WORKSPACE": str(workspace)})

    corsia_dir.chmod(0o000)
    try:
        result = subprocess.run(
            [str(script)],
            env=environment_vars,
            text=True,
            capture_output=True,
            check=False,
        )
    finally:
        corsia_dir.chmod(0o755)

    assert result.returncode == 1
    assert "could not be checked" in result.stderr
    assert "Failed to resolve" in result.stderr
    assert list((home / "backups" / "corsia").glob("corsia-*.db")) == []


def _backup_with_keys(home: Path, state_root: Path, *extra: str) -> subprocess.CompletedProcess:
    script = Path(__file__).resolve().parents[2] / "scripts" / "corsia-backup-db"
    environment_vars = os.environ.copy()
    environment_vars.pop("CORSIA_WORKSPACE", None)
    environment_vars.pop("CORSIA_STATE_DIR", None)
    result = subprocess.run(
        [str(script), *extra],
        env={**environment_vars, "HOME": str(home)},
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result


def test_backup_copies_the_key_store_file_privately_and_rotates_it_with_the_database(tmp_path: Path) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    state_root = tmp_path / "state"
    workspace.mkdir()
    _write_marker_database(state_root / "corsia.db", "production-state", wal=True)
    (state_root / "keys").mkdir()
    (state_root / "keys" / "values.json").write_text('{"web-search": "synthetic-value"}', encoding="utf-8")
    _write_v2_bootstrap(home, workspace, state_root)
    backup_dir = home / "backups" / "corsia"
    old = backup_dir / "corsia-20000101-000000.db"
    _write_marker_database(old, "old-state")
    old_keys = backup_dir / "corsia-20000101-000000.keys.json"
    old_keys.write_text("{}", encoding="utf-8")
    # What an earlier version of the script, or a look inside a copy, leaves beside it.
    for suffix in ("-wal", "-shm"):
        (backup_dir / (old.name + suffix)).write_bytes(b"")

    result = _backup_with_keys(home, state_root, "--keep", "1")

    copies = list(backup_dir.glob("corsia-*.keys.json"))
    assert len(copies) == 1 and copies[0] != old_keys
    assert copies[0].read_text(encoding="utf-8") == '{"web-search": "synthetic-value"}'
    database_copy = copies[0].with_suffix("").with_suffix(".db")
    # The run leaves its two files and nothing else: the old copy goes with its
    # key copy and side files, and checking the new copy creates no side files.
    assert sorted(path.name for path in backup_dir.iterdir()) == sorted([database_copy.name, copies[0].name])
    assert oct(copies[0].stat().st_mode & 0o777) == "0o600"
    assert oct(backup_dir.stat().st_mode & 0o777) == "0o700"
    assert "synthetic-value" not in result.stdout + result.stderr


def test_backup_fails_and_keeps_no_half_backup_when_the_key_store_copy_fails(tmp_path: Path) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    state_root = tmp_path / "state"
    workspace.mkdir()
    _write_marker_database(state_root / "corsia.db", "production-state", wal=True)
    (state_root / "keys").mkdir()
    (state_root / "keys" / "values.json").write_text('{"web-search": "synthetic-value"}', encoding="utf-8")
    _write_v2_bootstrap(home, workspace, state_root)
    backup_dir = home / "backups" / "corsia"
    old = backup_dir / "corsia-20000101-000000.db"
    _write_marker_database(old, "old-state")
    old_keys = backup_dir / "corsia-20000101-000000.keys.json"
    old_keys.write_text("{}", encoding="utf-8")
    # A cp that writes half the file and then fails, as a full disk does.
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "cp").write_text('#!/bin/sh\nprintf \'{"web\' > "$2"\nexit 1\n', encoding="utf-8")
    (fake_bin / "cp").chmod(0o755)
    script = Path(__file__).resolve().parents[2] / "scripts" / "corsia-backup-db"
    environment_vars = os.environ.copy()
    environment_vars.pop("CORSIA_WORKSPACE", None)
    environment_vars.pop("CORSIA_STATE_DIR", None)
    environment_vars.update({"HOME": str(home), "PATH": f"{fake_bin}{os.pathsep}{environment_vars['PATH']}"})

    result = subprocess.run(
        [str(script), "--keep", "1"],
        env=environment_vars,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 1
    assert "Key store copied" not in result.stdout
    assert "ERROR: Key store could not be copied" in result.stderr
    # Neither half of the new backup stays, and the earlier pair is not rotated out for it.
    assert sorted(path.name for path in backup_dir.iterdir()) == [old.name, old_keys.name]
    assert "synthetic-value" not in result.stdout + result.stderr


def test_backup_fails_and_keeps_no_file_when_the_key_store_cannot_be_checked(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root can search any folder")
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    state_root = tmp_path / "state"
    workspace.mkdir()
    _write_marker_database(state_root / "corsia.db", "production-state", wal=True)
    keys_dir = state_root / "keys"
    keys_dir.mkdir()
    (keys_dir / "values.json").write_text('{"web-search": "synthetic-value"}', encoding="utf-8")
    _write_v2_bootstrap(home, workspace, state_root)
    backup_dir = home / "backups" / "corsia"
    old = backup_dir / "corsia-20000101-000000.db"
    _write_marker_database(old, "old-state")
    old_keys = backup_dir / "corsia-20000101-000000.keys.json"
    old_keys.write_text("{}", encoding="utf-8")
    script = Path(__file__).resolve().parents[2] / "scripts" / "corsia-backup-db"
    environment_vars = os.environ.copy()
    environment_vars.pop("CORSIA_WORKSPACE", None)
    environment_vars.pop("CORSIA_STATE_DIR", None)

    keys_dir.chmod(0o000)
    try:
        result = subprocess.run(
            [str(script), "--keep", "1"],
            env={**environment_vars, "HOME": str(home)},
            text=True,
            capture_output=True,
            check=False,
        )
    finally:
        keys_dir.chmod(0o755)

    assert result.returncode == 1
    assert "Key store copied" not in result.stdout
    assert f"ERROR: Key store at {state_root.resolve() / 'keys' / 'values.json'} could not be checked" in result.stderr
    assert sorted(path.name for path in backup_dir.iterdir()) == [old.name, old_keys.name]
    assert "synthetic-value" not in result.stdout + result.stderr


def test_backup_fails_and_keeps_no_file_when_the_database_copy_fails(tmp_path: Path) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    state_root = tmp_path / "state"
    workspace.mkdir()
    _write_marker_database(state_root / "corsia.db", "production-state")
    _write_v2_bootstrap(home, workspace, state_root)
    backup_dir = home / "backups" / "corsia"
    old = backup_dir / "corsia-20000101-000000.db"
    _write_marker_database(old, "old-state")
    old_keys = backup_dir / "corsia-20000101-000000.keys.json"
    old_keys.write_text("{}", encoding="utf-8")
    # A .backup that leaves a file behind and then fails; other calls run as usual.
    real_sqlite3 = shutil.which("sqlite3")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "sqlite3").write_text(
        "#!/bin/sh\n"
        'case "$2" in\n'
        '  .backup*) target=${2#*\\\'}; : > "${target%\\\'}"; exit 1 ;;\n'
        "esac\n"
        f'exec "{real_sqlite3}" "$@"\n',
        encoding="utf-8",
    )
    (fake_bin / "sqlite3").chmod(0o755)
    script = Path(__file__).resolve().parents[2] / "scripts" / "corsia-backup-db"
    environment_vars = os.environ.copy()
    environment_vars.pop("CORSIA_WORKSPACE", None)
    environment_vars.pop("CORSIA_STATE_DIR", None)
    environment_vars.update({"HOME": str(home), "PATH": f"{fake_bin}{os.pathsep}{environment_vars['PATH']}"})

    result = subprocess.run(
        [str(script), "--keep", "1"],
        env=environment_vars,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 1
    assert "Backup created" not in result.stdout
    assert "ERROR: Database copy failed; no backup was kept from this run" in result.stderr
    assert sorted(path.name for path in backup_dir.iterdir()) == [old.name, old_keys.name]


def test_backup_without_a_key_store_file_writes_no_key_copy(tmp_path: Path) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    state_root = tmp_path / "state"
    workspace.mkdir()
    _write_marker_database(state_root / "corsia.db", "production-state")
    _write_v2_bootstrap(home, workspace, state_root)

    _backup_with_keys(home, state_root)

    assert list((home / "backups" / "corsia").glob("*.keys.json")) == []
