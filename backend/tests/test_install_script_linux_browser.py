"""The Linux installer's browser step, run from the real script against a stand-in root.

The script's fixed system paths and archive digests are replaced with ones under tmp_path, and
its admin commands are stubs, so nothing here needs an administrator or touches the machine.
"""

from __future__ import annotations

import hashlib
import io
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

INSTALL = Path(__file__).resolve().parents[2] / "scripts" / "install.sh"
PINNED = "910a12fff6170202195f72ef3d353801c7063d301ab80b1f51b77d791fda60ce"
REAL_TOOLS = "bash sh env cat mkdir rm cp mv tee test chmod mktemp install tar".split()
STUBS = {
    "uname": 'case "$1" in -s) echo Linux ;; -m) echo aarch64 ;; esac',
    "id": "echo 1000",
    # Every system folder reads as root's own unless a test says otherwise.
    "stat": 'case "$2" in %u) echo "${STUB_OWNER:-0}" ;; %a) echo "${STUB_MODE:-755}" ;; esac',
    "dpkg-query": '[ "${STUB_PACKAGES:-0}" = 1 ] && printf "install ok installed"',
    "apt-get": 'echo "apt-get $1" >> "$STUB_LOG"',
    "sudo": 'echo "sudo $*" >> "$STUB_LOG"; case "$1" in -n) exit 1 ;; -v) exit 0 ;; esac; exec "$@"',
    # `stop` ends the installer the way a closed terminal or Ctrl-C does, part-way through.
    "curl": (
        'echo curl >> "$STUB_LOG"; case "${STUB_CURL:-}" in fail) exit 22 ;; '
        'stop) echo part > "$4"; kill -TERM "$PPID"; exit 1 ;; esac; cp "$STUB_ARCHIVE" "$4"'
    ),
    "unzip": '[ "${STUB_UNZIP:-}" != fail ] || exit 9; tar -xf "$2" -C "$4"',
    "apparmor_parser": 'echo apparmor_parser >> "$STUB_LOG"; [ "${STUB_RULE:-}" != fail ]',
}


class Box:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.opt = root / "opt-corsia"
        self.browser = self.opt / "chromium"
        self.rule = root / "apparmor.d" / "corsia-chromium"
        self.log = root / "calls.log"
        self.bin = root / "bin"
        self.archive = root / "chrome.archive"
        self.userns = root / "userns"
        self.rule.parent.mkdir()
        self.bin.mkdir()
        self.userns.write_text("1\n")
        (root / "os-release").write_text("ID=ubuntu\n")
        for name in REAL_TOOLS:
            (self.bin / name).symlink_to(shutil.which(name) or name)
        for name, body in STUBS.items():
            self.stub(name, body)
        # macOS ships shasum, not sha256sum; both read `<digest>  <file>` lines with -c.
        checker = shutil.which("sha256sum") or f"{shutil.which('shasum')} -a 256"
        self.stub("sha256sum", f'exec {checker} "$@"')
        self.publish("one")

    def stub(self, name: str, body: str) -> None:
        path = self.bin / name
        path.unlink(missing_ok=True)
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)

    def publish(self, build: str) -> None:
        """Pin a new browser build, as a CORSIA release that moves the pin does."""
        body = f"#!/bin/sh\necho {build}\n".encode()
        with tarfile.open(self.archive, "w") as archive:
            info = tarfile.TarInfo("chrome-linux-arm64/chrome")
            info.size, info.mode = len(body), 0o755
            archive.addfile(info, io.BytesIO(body))
        script = INSTALL.read_text()
        for old, new in {
            PINNED: hashlib.sha256(self.archive.read_bytes()).hexdigest(),
            "/opt/corsia": str(self.opt),
            "/etc/apparmor.d/": f"{self.rule.parent}/",
        }.items():
            assert old in script, old
            script = script.replace(old, new)
        (self.root / "install.sh").write_text(script)

    def run(self, **extra: str) -> subprocess.CompletedProcess[str]:
        self.log.write_text("")
        return subprocess.run(
            ["/bin/bash", "-c", 'source "$1"; linux_browser_deps; linux_install_chromium', "_", str(self.root / "install.sh")],
            env={
                "PATH": str(self.bin), "HOME": str(self.root), "STUB_LOG": str(self.log), "STUB_ARCHIVE": str(self.archive),
                "CORSIA_INSTALL_SOURCE_ONLY": "1", "CORSIA_INSTALL_SUDO": str(self.bin / "sudo"),
                "CORSIA_INSTALL_TTY": "/dev/null", "CORSIA_INSTALL_OS_RELEASE": str(self.root / "os-release"),
                "CORSIA_INSTALL_USERNS_RESTRICT": str(self.userns), **extra,
            },
            text=True, capture_output=True, check=False, timeout=30,
        )

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()

    def installed(self) -> str | None:
        chrome = self.browser / "chrome"
        return chrome.read_text().split()[-1] if chrome.exists() else None

    def leftovers(self) -> list[str]:
        return [path.name for path in self.opt.iterdir() if path != self.browser] if self.opt.exists() else []


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def test_a_first_run_installs_the_browser_and_its_rule(box):
    result = box.run()

    assert result.returncode == 0, result.stderr
    assert box.installed() == "one"
    assert box.rule.read_text() == (
        f"#include <tunables/global>\nprofile corsia-chromium {box.browser}/chrome flags=(unconfined) {{\n  userns,\n}}\n"
    )
    assert box.leftovers() == []
    assert "The browser is ready." in result.stdout


@pytest.mark.parametrize("restricted", ["1\n", "0\n"])
def test_a_second_run_needs_no_administrator_and_downloads_nothing(box, restricted):
    box.userns.write_text(restricted)
    assert box.run().returncode == 0

    result = box.run(STUB_PACKAGES="1")

    assert result.returncode == 0, result.stderr
    assert box.calls() == []
    assert result.stdout == "     The browser is ready.\n"
    assert box.rule.exists() is (restricted == "1\n")


@pytest.mark.parametrize("distro, version, suffix", [("ubuntu", "24.04", "t64"), ("debian", "12", ""), ("debian", "13", "t64")])
def test_a_second_run_finds_the_packages_under_the_names_the_release_gives_them(box, distro, version, suffix):
    # dpkg-query reports a renamed package only under its real name, never the one it provides.
    (box.root / "os-release").write_text(f'ID={distro}\nVERSION_ID="{version}"\n')
    renamed = ["libasound2", "libatk1.0-0", "libatk-bridge2.0-0", "libatspi2.0-0", "libcups2"]
    absent = "|".join(name + ("" if suffix else "t64") for name in renamed)
    box.stub("dpkg-query", f'case "$3" in {absent}) exit 1 ;; esac; printf "install ok installed"')
    assert box.run().returncode == 0

    result = box.run()

    assert result.returncode == 0, result.stderr
    assert box.calls() == []


def test_a_new_pinned_browser_replaces_the_old_one(box):
    assert box.run().returncode == 0
    box.publish("two")

    result = box.run(STUB_PACKAGES="1")

    assert result.returncode == 0, result.stderr
    assert box.installed() == "two"
    assert box.leftovers() == []
    assert "sudo -v" in box.calls()


def test_a_rule_file_whose_rule_never_loaded_is_loaded(box):
    # An earlier installer wrote the file first, so it can be there after a load that failed.
    assert box.run().returncode == 0
    (box.browser / ".corsia-archive").unlink()

    result = box.run(STUB_PACKAGES="1")

    assert result.returncode == 0, result.stderr
    assert "apparmor_parser" in box.calls()


def test_a_missing_rule_is_added_without_downloading_the_browser_again(box):
    box.userns.write_text("0\n")
    assert box.run().returncode == 0
    box.userns.write_text("1\n")

    result = box.run(STUB_PACKAGES="1")

    assert result.returncode == 0, result.stderr
    assert box.rule.exists() and box.leftovers() == []
    assert "apparmor_parser" in box.calls() and "curl" not in box.calls()


@pytest.mark.parametrize("how, message", [
    ({"STUB_CURL": "fail"}, "Couldn’t download the browser."),
    ({"STUB_CURL": "stop"}, ""),
    ({"STUB_UNZIP": "fail"}, ""),
])
@pytest.mark.parametrize("had_browser", [True, False])
def test_a_stopped_install_leaves_nothing_and_keeps_the_browser_that_worked(box, had_browser, how, message):
    if had_browser:
        assert box.run().returncode == 0
        box.publish("two")

    result = box.run(STUB_PACKAGES="1", **how)

    assert result.returncode != 0
    assert message in result.stderr
    assert box.installed() == ("one" if had_browser else None)
    assert box.leftovers() == []
    # Nothing is remembered from the stopped run: the next one installs.
    assert box.run(STUB_PACKAGES="1").returncode == 0
    assert box.installed() == ("two" if had_browser else "one")


@pytest.mark.parametrize("name", ["HUP", "INT", "TERM"])
def test_a_signal_ends_the_install_as_an_ordinary_exit(box, name):
    # Ended by the signal itself (a negative code), bash could also end the tidy step it had just begun.
    box.stub("curl", f'kill -{name} "$PPID"; exit 1')

    result = box.run()

    assert result.returncode == 1
    assert box.leftovers() == []


def test_a_second_signal_does_not_cut_the_tidy_step_short(box):
    # The tidy step's first command is a `sh`; the folder is removed only after it.
    box.stub("sh", f'kill -TERM "$PPID"; exec {shutil.which("sh")} "$@"')

    result = box.run(STUB_CURL="stop")

    assert result.returncode == 1
    assert box.leftovers() == []


def test_a_download_that_does_not_match_its_digest_is_refused(box):
    assert box.run().returncode == 0
    box.publish("two")
    box.archive.write_bytes(box.archive.read_bytes() + b"changed")

    result = box.run(STUB_PACKAGES="1")

    assert result.returncode == 1
    assert "Couldn’t verify the browser download." in result.stderr
    assert box.installed() == "one" and box.leftovers() == []


def test_a_rule_that_does_not_load_stops_before_the_browser_is_touched(box):
    result = box.run(STUB_RULE="fail")

    assert result.returncode == 1
    assert "Couldn’t enable the browser sandbox." in result.stderr
    assert "curl" not in box.calls()
    assert not box.rule.exists() and box.installed() is None and box.leftovers() == []


def test_a_swap_that_fails_puts_the_working_browser_back(box):
    assert box.run().returncode == 0
    box.publish("two")
    box.stub("mv", f'case "$1" in *chrome-linux-arm64) exit 1 ;; esac; exec {shutil.which("mv")} "$@"')

    result = box.run(STUB_PACKAGES="1")

    assert result.returncode != 0
    assert box.installed() == "one" and box.leftovers() == []


def test_the_next_run_recovers_a_browser_left_aside_by_a_run_that_was_killed(box):
    assert box.run().returncode == 0
    aside = box.opt / ".browser-killed"
    aside.mkdir()
    box.browser.rename(aside / "previous")

    result = box.run(STUB_PACKAGES="1", STUB_CURL="fail")

    assert result.returncode == 1
    assert box.installed() == "one" and box.leftovers() == []


def test_a_password_refused_during_the_tidy_does_not_cost_the_browser_left_aside(box):
    assert box.run().returncode == 0
    aside = box.opt / ".browser-killed"
    aside.mkdir()
    box.browser.rename(aside / "previous")
    # The first administrator command is refused; the ones after it are allowed.
    box.stub("sudo", (
        'case "$1" in -n) exit 1 ;; -v) exit 0 ;; esac; '
        f'[ -e "{box.root}/asked" ] || {{ echo > "{box.root}/asked"; exit 1; }}; exec "$@"'
    ))

    result = box.run(STUB_PACKAGES="1", STUB_CURL="fail")

    assert result.returncode == 1
    assert box.installed() == "one" and box.leftovers() == []


@pytest.mark.parametrize("unsafe", [{"STUB_OWNER": "1000"}, {"STUB_MODE": "777"}])
def test_an_install_path_others_can_write_is_refused(box, unsafe):
    result = box.run(STUB_PACKAGES="1", **unsafe)

    assert result.returncode == 1
    assert "The browser install path is not safe." in result.stderr
    assert box.calls() == [] and not box.opt.exists()


def test_a_linked_install_or_rule_path_is_refused(box, tmp_path):
    box.rule.symlink_to(tmp_path / "elsewhere")
    assert "The browser rule path is not safe." in box.run(STUB_PACKAGES="1").stderr
    box.opt.symlink_to(tmp_path)
    assert "The browser install path is not safe." in box.run(STUB_PACKAGES="1").stderr
    assert box.calls() == []
