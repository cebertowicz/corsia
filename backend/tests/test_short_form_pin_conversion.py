# Short-form pin conversion (#1000): a pin saved as "heads/main" becomes the branch
# name once, at startup, read from real Git in a temporary repository and a real
# database.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from infra.git_state_cache import clear_git_state_cache


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        cwd=repo, check=True, capture_output=True, text=True,
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # Isolate the global/system config so the answers are deterministic on any host.
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    path = (tmp_path / "repo").resolve()
    subprocess.run(
        ["git", "-c", "init.defaultRefFormat=files", "init", "-b", "main", str(path)],
        check=True, capture_output=True, text=True,
    )
    _git(path, "commit", "--allow-empty", "-m", "init")
    clear_git_state_cache()
    return path


def _seed_policy(
    repo: Path, pin: str | None, *, repo_name: str = "app", path: str | None = None,
) -> None:
    """Store one project and one policy row for ``repo``, with ``pin`` as its pin."""
    from infra.database import get_db

    db = get_db()
    try:
        db.execute(
            "INSERT OR IGNORE INTO projects (id, name, created_at, updated_at) "
            "VALUES ('p1', 'One', 't', 't')"
        )
        db.execute(
            "INSERT INTO project_repo_policies (project_id, repo_name, repo_path, "
            "pinned_branch, protect_base_checkout) VALUES ('p1', ?, ?, ?, 0)",
            (repo_name, str(path if path is not None else repo), pin),
        )
        db.commit()
    finally:
        db.close()


def _stored_pin(repo_name: str = "app") -> str | None:
    """Read the row's stored pin back, the way a reader would."""
    from infra.database import get_db

    db = get_db()
    try:
        row = db.execute(
            "SELECT pinned_branch FROM project_repo_policies "
            "WHERE project_id = 'p1' AND repo_name = ?",
            (repo_name,),
        ).fetchone()
    finally:
        db.close()
    return None if row is None else str(row["pinned_branch"])


def _convert():
    from infra.short_form_pin_conversion import convert_short_form_pins

    return convert_short_form_pins()


def _coalesce_error(repo: Path, pin: str | None) -> str | None:
    from infra.project_repo_policy import RepoPolicy, coalesce_repo_policies

    effective = coalesce_repo_policies(
        [RepoPolicy("p1", "app", repo.resolve(), pin, False)]
    )
    assert len(effective) == 1
    return effective[0].enforcement_error


def test_a_pin_saved_by_the_defect_converts(isolated_db, repo: Path) -> None:
    _git(repo, "tag", "main")
    _seed_policy(repo, "heads/main")
    clear_git_state_cache()

    result = _convert()

    assert result == 1
    stored = _stored_pin()
    assert stored == "main"
    assert _coalesce_error(repo, stored) is None


def test_a_real_branch_named_heads_main_stays(isolated_db, repo: Path) -> None:
    _git(repo, "branch", "heads/main")
    _git(repo, "checkout", "heads/main")
    _seed_policy(repo, "heads/main")
    clear_git_state_cache()

    result = _convert()

    assert result == 0
    assert _stored_pin() == "heads/main"


def test_a_deleted_slashed_branch_with_a_tag_converts(isolated_db, repo: Path) -> None:
    _git(repo, "branch", "heads/main")
    _git(repo, "branch", "-D", "heads/main")
    _git(repo, "tag", "main")
    _seed_policy(repo, "heads/main")
    clear_git_state_cache()

    result = _convert()

    assert result == 1
    assert _stored_pin() == "main"


def test_a_slashed_pin_without_the_tag_stays(isolated_db, repo: Path) -> None:
    _seed_policy(repo, "heads/main")
    clear_git_state_cache()

    result = _convert()

    assert result == 0
    assert _stored_pin() == "heads/main"


def test_a_real_slashed_branch_beside_the_checkout_stays(
    isolated_db, repo: Path
) -> None:
    _git(repo, "branch", "heads/main")
    _git(repo, "tag", "main")
    _seed_policy(repo, "heads/main")
    clear_git_state_cache()

    result = _convert()

    assert result == 0
    assert _stored_pin() == "heads/main"


def test_off_branch_at_one_start_converts_at_the_next(isolated_db, repo: Path) -> None:
    _git(repo, "tag", "main")
    _git(repo, "checkout", "-b", "work")
    _seed_policy(repo, "heads/main")
    clear_git_state_cache()

    assert _convert() == 0
    assert _stored_pin() == "heads/main"

    _git(repo, "checkout", "main")
    clear_git_state_cache()

    assert _convert() == 1
    assert _stored_pin() == "main"


def test_an_unreadable_repository_stays_and_is_logged_unreadable(
    isolated_db, repo: Path
) -> None:
    from loguru import logger

    from infra.short_form_pin_conversion import convert_short_form_pins

    _seed_policy(repo, "heads/main", path=str(repo / "gone"))
    messages: list[str] = []
    sink = logger.add(messages.append)
    try:
        result = convert_short_form_pins()
    finally:
        logger.remove(sink)

    assert result == 0
    assert _stored_pin() == "heads/main"
    assert [line for line in messages if "unreadable" in line]
    assert not [line for line in messages if "mismatch" in line]


def test_an_unreadable_repository_does_not_stop_the_others(
    isolated_db, repo: Path
) -> None:
    _git(repo, "tag", "main")
    _seed_policy(repo, "heads/main", path=str(repo.parent / "gone"))
    _seed_policy(repo, "heads/main", repo_name="web")
    clear_git_state_cache()

    assert _convert() == 1
    assert _stored_pin("app") == "heads/main"
    assert _stored_pin("web") == "main"


def test_a_second_run_changes_nothing(isolated_db, repo: Path) -> None:
    _git(repo, "tag", "main")
    _seed_policy(repo, "heads/main")
    clear_git_state_cache()

    assert _convert() == 1
    assert _convert() == 0
    assert _stored_pin() == "main"


def test_exact_pins_are_never_read_from_git(
    isolated_db, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import infra.short_form_pin_conversion as conversion

    _seed_policy(repo, "main")
    _seed_policy(repo, "feature/x", repo_name="web")

    def forbid(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("an exact pin was read from Git")

    monkeypatch.setattr(conversion, "short_form_pin_branch", forbid)

    assert _convert() == 0
    assert _stored_pin() == "main"
    assert _stored_pin("web") == "feature/x"


def test_startup_runs_the_conversion(
    isolated_db, tmp_path, monkeypatch, repo: Path
) -> None:
    import app_lifecycle
    import automation.stored_error_conversion as stored_errors
    import core.project_path_conversion as path_conversion
    import core.skill_data_conversion as skill_data_conversion
    import core.skill_key_conversion as skill_key_conversion
    import core.system_projection as system_projection
    import infra.config as config
    import infra.guidance_git as guidance_git
    import infra.startup_prerequisites as prerequisites
    import registry.durable_writes as durable_writes
    import registry.relocate as relocate

    calls: list[str] = []

    def record(name: str):
        return lambda *_args, **_kwargs: calls.append(name)

    for directory in ("UPLOADS_DIR", "LOGS_DIR", "RUNTIME_DIR"):
        monkeypatch.setattr(config, directory, tmp_path / directory)
    monkeypatch.setattr(
        prerequisites, "prepare_startup_prerequisites", record("prerequisites"),
    )
    monkeypatch.setattr(app_lifecycle.app_startup_init, "init_db", record("init_db"))
    monkeypatch.setattr(
        path_conversion, "convert_legacy_project_paths", record("paths"),
    )
    monkeypatch.setattr(durable_writes, "recover_write_intents", record("writes"))
    monkeypatch.setattr(
        relocate, "recover_interrupted_relocations", record("relocations"),
    )
    monkeypatch.setattr(
        system_projection, "ensure_system_projection", record("projection"),
    )
    monkeypatch.setattr(
        skill_key_conversion, "convert_legacy_skill_keys", record("skill_keys"),
    )
    monkeypatch.setattr(
        skill_data_conversion, "convert_legacy_skill_data", record("skill_data"),
    )
    monkeypatch.setattr(guidance_git, "startup_sweep", record("sweep"))
    # The other startup conversion (#4212) is recorded here; its own tests run it.
    monkeypatch.setattr(
        stored_errors, "convert_stored_errors", record("stored_errors"),
    )
    # So is the analytics store's open, which carries its thread-name conversion.
    monkeypatch.setattr(
        app_lifecycle.app_startup_init, "_open_analytics_store", record("analytics"),
    )

    class QuietLogger:
        def info(self, *_args: object) -> None:
            pass

    _git(repo, "tag", "main")
    _seed_policy(repo, "heads/main")
    clear_git_state_cache()

    app_lifecycle.app_startup_init.initialize_startup(QuietLogger())

    assert "paths" in calls
    assert "stored_errors" in calls
    assert "analytics" in calls
    assert _stored_pin() == "main"
