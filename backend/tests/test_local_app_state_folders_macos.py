"""CORSIA's own folders beside the live state folder are closed to local connected apps on a Mac."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

from infra.platform_paths import LEGACY_FOLDER, SOURCE_STATE_DIRECTORY, STATE_DIRECTORY

REPO = Path(__file__).resolve().parents[2]
APP = Path("Library/Application Support/CORSIA")
START_FRESH = Path("CORSIA backups")
DATABASE_BACKUPS = Path("backups/corsia")
BEFORE_THE_MOVE = APP.with_name(LEGACY_FOLDER) / STATE_DIRECTORY
FOLDERS = (
    START_FRESH, DATABASE_BACKUPS, APP / SOURCE_STATE_DIRECTORY, APP / "adopted",
    APP / "earlier-app-folder", APP / "state.discarded", BEFORE_THE_MOVE,
)
# A Mac's disk usually takes any letter case, and a folder keeps the one it was made with.
OTHER_CASE = (Path("corsia Backups"), Path("Backups/corsia"), APP / "Source-State", APP / "Adopted")


@pytest.fixture
def home(monkeypatch, tmp_path) -> Path:
    from infra import config

    home = tmp_path.resolve() / "home"
    workspace = home / "work"
    workspace.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(config, "WORKSPACE", workspace)
    monkeypatch.setattr(config, "STATE_ROOT", home / APP / "state")
    return home


def _profile(home: Path, state: Path) -> str:
    from tools.mcp_local_transport import mcp_cache_root
    from tools.safehouse_launch import mcp_private_state_profile

    return mcp_private_state_profile(home / "app.sb", home / "safehouse", state, mcp_cache_root() / "app")


def _run(profile: str, command: str, *paths: Path) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", f"(version 1)\n{profile}", "/bin/sh", "-c", command, "sh", *map(str, paths)],
        capture_output=True, text=True, check=False,
    )
    if result.returncode == 71 and "sandbox_apply: Operation not permitted" in result.stderr:
        if os.environ.get("CORSIA_REQUIRE_SAFEHOUSE") == "1" or os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail("required sandbox could not be applied")
        pytest.skip("nested macOS sandbox unavailable in this execution environment")
    return result


def _closed(profile: str, path: Path) -> bool:
    patterns = re.findall(r'^\(deny file-read\* file-write\* \(regex #"([^"]*)"\)\)$', profile, re.M)
    return any(re.search(pattern, str(path)) for pattern in patterns)


@pytest.mark.parametrize("folder", (*FOLDERS, *OTHER_CASE), ids=str)
def test_the_profile_closes_each_folder_in_any_letter_case(home, folder):
    profile = _profile(home, home / APP / "state")

    assert _closed(profile, home / folder)
    assert _closed(profile, home / folder / "kept")
    assert not _closed(profile, (home / folder).with_name(f"{folder.name}-other"))
    assert not _closed(profile, (home / folder).parent)


def test_the_apps_own_cache_is_opened_before_any_folder_is_closed(home):
    # The last matching rule wins, so nothing after the one grant may open a path again.
    rules = [line for line in _profile(home, home / APP / "state").splitlines() if line.startswith(("(allow", "(deny"))]
    grants = [index for index, rule in enumerate(rules) if rule.startswith("(allow file-write*")]
    refusals = [index for index, rule in enumerate(rules) if rule.startswith("(deny file-read* file-write*")]

    assert len(grants) == 1
    assert refusals and grants[0] < min(refusals)


def test_the_profile_names_the_folders_the_code_that_fills_them_uses():
    from tools import safehouse_launch

    source = REPO / "desktop" / "src-tauri" / "src"
    start_fresh = (source / "start_fresh.rs").read_text(encoding="utf-8")
    adoption = (source / "adoption.rs").read_text(encoding="utf-8")
    state_move = (source / "state_move.rs").read_text(encoding="utf-8")
    first_run = (source / "first_run.rs").read_text(encoding="utf-8")
    unfinished_setup = (source / "unfinished_setup.rs").read_text(encoding="utf-8")
    app_paths = (source / "app_paths.rs").read_text(encoding="utf-8")
    script = (REPO / "scripts" / "corsia-backup-db").read_text(encoding="utf-8")

    assert re.findall(r'^pub const BACKUPS_FOLDER: &str = "([^"]*)";$', start_fresh, re.M) == [
        safehouse_launch.START_FRESH_FOLDER
    ]
    assert re.findall(r'fn adopted_dir\(&self\) -> PathBuf \{\s*self\.app_dir\.join\("([^"]*)"\)', adoption) == [
        safehouse_launch.ADOPTED_FOLDER
    ]
    assert re.findall(r'app_dir\.join\("([^"]*)"\)\.join\(JOURNAL\)', adoption) == [safehouse_launch.ADOPTED_FOLDER]
    assert re.findall(r'let adopted = paths\.app_dir\.join\("([^"]*)"\);', state_move) == [
        safehouse_launch.ADOPTED_FOLDER
    ]
    assert re.findall(r'^const EARLIER_FOLDER: &str = "([^"]*)";$', state_move, re.M) == [
        safehouse_launch.EARLIER_APP_FOLDER
    ]
    assert re.findall(r'^const DISCARDED_STATE: &str = "([^"]*)";$', unfinished_setup, re.M) == [
        safehouse_launch.DISCARDED_STATE_FOLDER
    ]
    assert re.findall(r'^pub\(crate\) const LEGACY_STATE_FOLDER: &str = "([^"]*)";$', first_run, re.M) == [LEGACY_FOLDER]
    assert re.findall(r'^pub\(crate\) const STATE_DIRECTORY: &str = "([^"]*)";$', app_paths, re.M) == [STATE_DIRECTORY]
    assert re.findall(r'legacy: support\.join\(([\w:]+)\)\.join\(([\w:]+)\)', state_move) == [
        ("first_run::LEGACY_STATE_FOLDER", "app_paths::STATE_DIRECTORY")
    ]
    assert re.findall(r'"Application Support" / "CORSIA" / "([^"]*)"$', script, re.M) == [SOURCE_STATE_DIRECTORY]
    assert re.findall(r'^BACKUP_DIR="\$HOME/([^"]*)"$', script, re.M) == [safehouse_launch.DATABASE_BACKUPS_FOLDER]


def _kept(profile: str, path: Path) -> bool:
    """Whether the app may neither make nor remove ``path``, whatever it is."""
    patterns = re.findall(r'^\(deny file-write-create file-write-unlink \(regex #"([^"]*)"\)\)$', profile, re.M)
    return any(re.search(pattern, str(path)) for pattern in patterns)


def test_links_followed_names_every_link_on_the_way(tmp_path):
    from tools.host_path_resolution import links_followed

    root = tmp_path.resolve()
    (root / "real" / "inner").mkdir(parents=True)
    (root / "side").mkdir()
    (root / "side" / "second").symlink_to("../real")
    (root / "first").symlink_to(root / "side" / "second")
    (root / "real" / "inner" / "last").symlink_to(root / "missing")

    assert links_followed(root / "first" / "inner" / "last" / "file") == {
        root / "first", root / "side" / "second", root / "real" / "inner" / "last",
    }
    assert links_followed(root / "real" / "inner" / "absent") == frozenset()


def test_the_profile_keeps_a_link_on_the_way_and_the_folders_that_hold_it(home):
    disk = home / "disk"
    (disk / "saved").mkdir(parents=True)
    (home / "links").mkdir()
    (home / "links" / "saved").symlink_to(disk / "saved")
    (home / "backups").symlink_to(home / "links" / "saved")
    profile = _profile(home, home / APP / "state")

    assert _closed(profile, disk / "saved" / "corsia" / "kept")
    for place in (home / "backups", home / "links" / "saved", home / "links", disk / "saved", disk, home):
        assert _kept(profile, place), place
    assert not _kept(profile, home / "links" / "other")
    assert not _kept(profile, home / "ordinary")


def test_only_a_missing_backups_folder_of_the_persons_own_may_be_made(home):
    missing = _profile(home, home / APP / "state")
    assert not _kept(missing, home / "backups")
    assert _kept(missing, home / APP)
    assert _kept(missing, home / BEFORE_THE_MOVE.parent)

    (home / "backups").mkdir()
    assert _kept(_profile(home, home / APP / "state"), home / "backups")


def test_a_place_that_cannot_be_looked_at_is_kept(monkeypatch, home):
    shut = home / "backups"

    def refusing(call):
        def wrapped(path, *args, **kwargs):
            if isinstance(path, (str, os.PathLike)) and Path(path) == shut:
                raise PermissionError(1, "Operation not permitted", str(path))
            return call(path, *args, **kwargs)
        return wrapped

    for name in ("lstat", "stat", "readlink"):
        monkeypatch.setattr(os, name, refusing(getattr(os, name)))
    profile = _profile(home, home / APP / "state")

    assert _kept(profile, shut)
    assert _closed(profile, shut / "corsia" / "kept")


@pytest.mark.skipif(sys.platform != "darwin", reason="needs the macOS sandbox")
@pytest.mark.parametrize("folder", (*FOLDERS, *OTHER_CASE), ids=str)
def test_a_local_app_cannot_read_change_or_move_each_folder(home, folder):
    kept = home / folder / "kept"
    kept.parent.mkdir(parents=True)
    kept.write_text("fixture", encoding="utf-8")
    ordinary = home / "ordinary" / "file"
    ordinary.parent.mkdir()
    ordinary.write_text("fixture", encoding="utf-8")
    profile = _profile(home, home / APP / "state")

    allowed = _run(profile, 'cat "$1/file" && mv "$1" "$1-x" && cat "$1-x/file"', ordinary.parent)
    assert (allowed.returncode, allowed.stdout) == (0, "fixturefixture"), allowed.stderr

    for command in ('cat "$1"', 'printf other > "$1"', 'rm "$1"'):
        refused = _run(profile, command, kept)
        assert refused.returncode != 0 and "fixture" not in refused.stdout, command
    # Moving the folder, or one above it, would give the same files another path.
    for parent in kept.parents:
        if parent == home:
            break
        moved = _run(profile, 'mv "$1" "$1-x" && cat "$1-x/$2"', parent, kept.relative_to(parent))
        assert moved.returncode != 0 and "fixture" not in moved.stdout, parent
    assert kept.read_text(encoding="utf-8") == "fixture"


@pytest.mark.skipif(sys.platform != "darwin", reason="needs the macOS sandbox")
def test_a_local_app_may_use_a_backups_folder_of_the_persons_own(home):
    (home / "backups").mkdir()
    profile = _profile(home, home / APP / "state")

    used = _run(
        profile, 'mkdir -p "$1/photos" && printf ok > "$1/photos/one" && cat "$1/photos/one"', home / "backups",
    )

    assert (used.returncode, used.stdout) == (0, "ok"), used.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="needs the macOS sandbox")
@pytest.mark.parametrize("name", ("backups", "Backups"))
def test_a_local_app_cannot_choose_where_a_missing_backups_folder_leads(home, name):
    elsewhere = home / "elsewhere"
    elsewhere.mkdir()
    profile = _profile(home, home / APP / "state")

    prepared = _run(profile, 'ln -s "$2" "$1"', home / "prepared", elsewhere)
    assert prepared.returncode == 0, prepared.stderr

    for command in ('ln -s "$2" "$1"', 'mv "$3" "$1"'):
        refused = _run(profile, command, home / name, elsewhere, home / "prepared")
        assert refused.returncode != 0, command
        assert not os.path.lexists(home / name), command


@pytest.mark.skipif(sys.platform != "darwin", reason="needs the macOS sandbox")
@pytest.mark.parametrize("name", ("backups", "Backups"))
def test_a_local_app_can_make_and_fill_a_missing_backups_folder(home, name):
    profile = _profile(home, home / APP / "state")

    made = _run(profile, 'mkdir "$1" && printf ok > "$1/one" && cat "$1/one"', home / name)
    assert (made.returncode, made.stdout) == (0, "ok"), made.stderr

    for command in ('mv "$1" "$1-x"', 'mkdir "$1/corsia"', 'ln -s "$2" "$1/corsia"'):
        refused = _run(profile, command, home / name, home)
        assert refused.returncode != 0, command
    assert (home / name / "one").read_text(encoding="utf-8") == "ok"
    assert not os.path.lexists(home / name / "corsia")


@pytest.mark.skipif(sys.platform != "darwin", reason="needs the macOS sandbox")
@pytest.mark.parametrize("link", (Path("backups"), DATABASE_BACKUPS), ids=str)
def test_a_local_app_cannot_change_a_link_that_leads_to_the_backups(home, link):
    place = home / link
    target = home / "disk" / "saved"
    target.mkdir(parents=True)
    place.parent.mkdir(exist_ok=True)
    place.symlink_to(target, target_is_directory=True)
    (home / DATABASE_BACKUPS).mkdir(exist_ok=True)
    kept = home / DATABASE_BACKUPS / "kept"
    kept.write_text("fixture", encoding="utf-8")
    profile = _profile(home, home / APP / "state")
    other = _run(profile, 'mkdir "$1" && ln -s "$1" "$1-link"', home / "other")
    assert other.returncode == 0, other.stderr

    for command in ('rm "$1"', 'mv "$1" "$1-x"', 'ln -sfn "$2" "$1"', 'mv -fh "$2-link" "$1"', 'mv "$3" "$3-x"'):
        refused = _run(profile, command, place, home / "other", target.parent)
        assert refused.returncode != 0, command
        assert place.readlink() == target, command
    refused = _run(profile, 'cat "$1"', kept)
    assert refused.returncode != 0 and "fixture" not in refused.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="needs the macOS sandbox")
def test_a_backup_folder_that_leads_to_the_apps_cache_stays_closed(home):
    from tools.mcp_local_transport import mcp_cache_root

    cache = mcp_cache_root() / "app"
    cache.mkdir(parents=True)
    (home / "backups").mkdir()
    (home / DATABASE_BACKUPS).symlink_to(cache, target_is_directory=True)
    (cache / "kept").write_text("fixture", encoding="utf-8")
    profile = _profile(home, home / APP / "state")

    for command in ('cat "$1"', 'printf other > "$1"', 'rm "$1"'):
        refused = _run(profile, command, cache / "kept")
        assert refused.returncode != 0 and "fixture" not in refused.stdout, command
    assert (cache / "kept").read_text(encoding="utf-8") == "fixture"


@pytest.mark.skipif(sys.platform != "darwin", reason="needs the macOS sandbox")
def test_a_source_install_keeps_its_state_closed_and_the_apps_cache_open(monkeypatch, home):
    from infra import config
    from tools.mcp_local_transport import mcp_cache_root

    state = home / APP / SOURCE_STATE_DIRECTORY
    state.mkdir(parents=True)
    (state / "corsia.db").write_text("fixture", encoding="utf-8")
    monkeypatch.setattr(config, "STATE_ROOT", state)
    cache = mcp_cache_root() / "app"
    cache.mkdir(parents=True)
    profile = _profile(home, state)

    allowed = _run(profile, 'printf ok > "$1/own" && cat "$1/own"', cache)
    assert (allowed.returncode, allowed.stdout) == (0, "ok"), allowed.stderr
    refused = _run(profile, 'cat "$1"', state / "corsia.db")
    assert refused.returncode != 0 and "fixture" not in refused.stdout
