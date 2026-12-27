"""Pinned, fail-closed runtimes for CORSIA on macOS and Linux."""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
import platform
import shutil
import stat
import tarfile
import tempfile
import threading
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from infra.platform_paths import APP_FOLDER
from tools.gws_release import GWS_MAC_ARM64_SHA256, GWS_VERSION as _GWS_VERSION
from tools.runtime_download import (  # noqa: F401  callers catch these through this module
    ManagedRuntimeCancelled, ManagedRuntimeChecksumError, ManagedRuntimeDownloadError, ManagedRuntimeError,
    ManagedRuntimeUnverifiedError, download as _download,
)


@dataclass(frozen=True, slots=True)
class RuntimePin:
    version: str
    url: str
    sha256: str
    archive: str
    executable: str
    # Set instead of sha256 where the maker publishes SHA-512 only (npm's `integrity`).
    sha512: str = ""


def _pin_record(pin: RuntimePin) -> dict[str, str]:
    """The marker fields of a pin; an unset sha512 is left out so existing installs stay valid."""
    record = asdict(pin)
    if not record["sha512"]:
        del record["sha512"]
    return record


_NODE_VERSION = "26.15.1"
_UV_VERSION = "0.13.17"
_GH_VERSION = "2.102.0"
# The agents' Claude Code and Codex: each maker's own per-platform npm package, fetched
# directly (no npm at run time). Move a version only after the vendor-dependency check.
_CLAUDE_CODE_VERSION = "2.1.358"
_CODEX_VERSION = "0.180.0"
_NPM = "https:" "//registry.npmjs.org"


def _claude_pin(platform_name: str, sha512: str) -> RuntimePin:
    package = f"claude-code-{platform_name}"
    return RuntimePin(_CLAUDE_CODE_VERSION, f"{_NPM}/@anthropic-ai/{package}/-/{package}-{_CLAUDE_CODE_VERSION}.tgz", "", "tar.gz", "package/claude", sha512)


def _codex_pin(platform_name: str, triple: str, sha512: str) -> RuntimePin:
    return RuntimePin(_CODEX_VERSION, f"{_NPM}/@openai/codex/-/codex-{_CODEX_VERSION}-{platform_name}.tgz", "", "tar.gz", f"package/vendor/{triple}/bin/codex", sha512)


# Update pins only in source review: replace URL and maker-published SHA together.
RUNTIME_PINS: dict[str, dict[str, RuntimePin]] = {
    "node": {
        "arm64": RuntimePin(_NODE_VERSION, f"https://nodejs.org/dist/v{_NODE_VERSION}/node-v{_NODE_VERSION}-darwin-arm64.tar.gz", "61736b6519adcc3142aba5a7cffe0763cd750f96b58a27ea4c95f109d9fe6515", "tar.gz", f"node-v{_NODE_VERSION}-darwin-arm64/bin/node"),
        "x86_64": RuntimePin(_NODE_VERSION, f"https://nodejs.org/dist/v{_NODE_VERSION}/node-v{_NODE_VERSION}-darwin-x64.tar.gz", "e03baed9ebdf74d98987bff133984d3546458ace517fe6669c6e995ff0c61a32", "tar.gz", f"node-v{_NODE_VERSION}-darwin-x64/bin/node"),
        "linux-x86_64": RuntimePin(_NODE_VERSION, f"https://nodejs.org/dist/v{_NODE_VERSION}/node-v{_NODE_VERSION}-linux-x64.tar.xz", "382e7f8a496c242fcfa2063d23d7904cb5b0629a6cb059e26548f047511e41ae", "tar.xz", f"node-v{_NODE_VERSION}-linux-x64/bin/node"),
        "linux-arm64": RuntimePin(_NODE_VERSION, f"https://nodejs.org/dist/v{_NODE_VERSION}/node-v{_NODE_VERSION}-linux-arm64.tar.xz", "47740c479c839dec174bfffccda8207540211c4d33031759fa168472f2fa6420", "tar.xz", f"node-v{_NODE_VERSION}-linux-arm64/bin/node"),
    },
    "uv": {
        "arm64": RuntimePin(_UV_VERSION, f"https://github.com/astral-sh/uv/releases/download/{_UV_VERSION}/uv-aarch64-apple-darwin.tar.gz", "12d7e5283a4107716389940d8b7b9eff3e5e8152edf3cf51b26d3a7b6736b4ab", "tar.gz", "uv-aarch64-apple-darwin/uv"),
        "x86_64": RuntimePin(_UV_VERSION, f"https://github.com/astral-sh/uv/releases/download/{_UV_VERSION}/uv-x86_64-apple-darwin.tar.gz", "eb37547e938896bcaa35fb0d7e52b41cb5f62cf4e41f5ea5cc676216e8ef25ff", "tar.gz", "uv-x86_64-apple-darwin/uv"),
        "linux-x86_64": RuntimePin(_UV_VERSION, f"https://github.com/astral-sh/uv/releases/download/{_UV_VERSION}/uv-x86_64-unknown-linux-gnu.tar.gz", "aed32e5d7f83da8d91dc5cd266791282eb2c4d0393ae825d26786d1cf72ac55c", "tar.gz", "uv-x86_64-unknown-linux-gnu/uv"),
        "linux-arm64": RuntimePin(_UV_VERSION, f"https://github.com/astral-sh/uv/releases/download/{_UV_VERSION}/uv-aarch64-unknown-linux-gnu.tar.gz", "2eefc2d3869caf3d37b709ac7c06b5edf41fedae286a0c0d98f62ee20f8980b4", "tar.gz", "uv-aarch64-unknown-linux-gnu/uv"),
    },
    "gh": {
        "arm64": RuntimePin(_GH_VERSION, f"https://github.com/cli/cli/releases/download/v{_GH_VERSION}/gh_{_GH_VERSION}_macOS_arm64.zip", "da922c20d1792e5b2cbf375593d7a658acf034c12c84e007e71c76ef959c337e", "zip", f"gh_{_GH_VERSION}_macOS_arm64/bin/gh"),
        "x86_64": RuntimePin(_GH_VERSION, f"https://github.com/cli/cli/releases/download/v{_GH_VERSION}/gh_{_GH_VERSION}_macOS_amd64.zip", "b245f24eb2bf5f75b426b4c26da3651a107f8d5b6f4fddfbfccc5679041378b3", "zip", f"gh_{_GH_VERSION}_macOS_amd64/bin/gh"),
    },
    "claude-code": {
        "arm64": _claude_pin("darwin-arm64", "ca00069f604f4a5aebde40028ae3c6e4fde47886f830425a50555621daae1f663eddc4eb23058a0a8c29d47a817d08b75144beab460230ad2fdcbaae70cd10d8"),
        "x86_64": _claude_pin("darwin-x64", "e3e285877f51c69e6b5137ed194652e1a6cc6f4aed7f286f45577fe8d5a892d201b04fa599f30c54c9868a9ab534a4bea14211472be9a9f901339e0f600f6abb"),
        "linux-x86_64": _claude_pin("linux-x64", "849ceaecafa85b02d901ee95969080be4d961376502b26f34af7811376bef550f920240792873e279c2ed5a89a6c9b9369f308987112f62f4241823a2df17528"),
        "linux-arm64": _claude_pin("linux-arm64", "620a7a730050aee0e000124c1ae36a53dbf30647b4e936365e74ba4d6afeecb8107e2292070aabad3166282202755411648c35f99f0e4e8c4032abd4abe71a12"),
    },
    "codex": {
        "arm64": _codex_pin("darwin-arm64", "aarch64-apple-darwin", "d7d206f1f3469b034fa9d90ff44bac7c324a08fd627b1afe5aaa6050c4810f97d2b2d2b6e69e06fa0e30e371b5325bb6f3a3c8fa71440d6c80d5b8d5493c4024"),
        "x86_64": _codex_pin("darwin-x64", "x86_64-apple-darwin", "01cb5ac96899d6c395402664644305cd1079784622f016a27ac6aff902d94a4c231fc6533cc45554cffd991907457bf42d876c8d8ac4afca242923cd8aa98708"),
        "linux-x86_64": _codex_pin("linux-x64", "x86_64-unknown-linux-musl", "27834356eb39a264c22bea2737e6bc28551c5e63f675d737141fc53e292b1907c8539789c8c67fe60bb96efa78f7ef696dbbf1d98c0ee950ccaa64fe6ab73242"),
        "linux-arm64": _codex_pin("linux-arm64", "aarch64-unknown-linux-musl", "f1b881aa3e572eb8df0753ca079fd69598ca506850f24a110558b908847083ded95e571dd37f6f8b327780e7ebff7cffd2c51a23ef51c7c19512d4be7ec439b0"),
    },
    "gws": {
        "arm64": RuntimePin(_GWS_VERSION, f"https://github.com/googleworkspace/cli/releases/download/v{_GWS_VERSION}/google-workspace-cli-aarch64-apple-darwin.tar.gz", GWS_MAC_ARM64_SHA256, "tar.gz", "gws"),
        # Intel Macs run from a source checkout only (the app is arm64), so this pin is used by scripts/install.sh and a source install's start.
        "x86_64": RuntimePin(_GWS_VERSION, f"https://github.com/googleworkspace/cli/releases/download/v{_GWS_VERSION}/google-workspace-cli-x86_64-apple-darwin.tar.gz", "51f9bd731404d4bba26c36e2e30dd68c56dccd1f834c01252cb0b14d6a6544b2", "tar.gz", "gws"),
        "linux-x86_64": RuntimePin(_GWS_VERSION, f"https://github.com/googleworkspace/cli/releases/download/v{_GWS_VERSION}/google-workspace-cli-x86_64-unknown-linux-musl.tar.gz", "4db473dde4b1ab872e4ff35d769b0d4af1f1a6441a605e79d5cf8ada9c87e920", "tar.gz", "gws"),
        "linux-arm64": RuntimePin(_GWS_VERSION, f"https://github.com/googleworkspace/cli/releases/download/v{_GWS_VERSION}/google-workspace-cli-aarch64-unknown-linux-musl.tar.gz", "e700fe63524932b10ec2130b47ece90aa850e66005fe52ccfc4cf8767bf9919a", "tar.gz", "gws"),
    },
}
COMMAND_RUNTIME = {"node": "node", "npm": "node", "npx": "node", "uv": "uv", "uvx": "uv", "gh": "gh"}
_RUNTIME_LOCKS: dict[str, threading.Lock] = {}
_RUNTIME_LOCKS_GUARD = threading.Lock()


def macos_arch(machine: str | None = None) -> str:
    normalized = (machine or platform.machine()).lower()
    if normalized in {"arm64", "aarch64"}:
        return "arm64"
    if normalized in {"x86_64", "amd64"}:
        return "x86_64"
    raise ManagedRuntimeError(f"CORSIA has no pinned runtime for architecture {normalized!r}")


def application_cache_root(home: Path | None = None) -> Path:
    """The CORSIA-owned cache parent whose children must not be agent-replaceable."""
    base = Path.home() if home is None else Path(home)
    if platform.system() == "Linux":
        # Not XDG_CACHE_HOME: the installer's shell and the systemd service can disagree on it.
        return base / ".cache" / "corsia"
    return base / "Library" / "Caches" / APP_FOLDER


def runtime_cache_root(home: Path | None = None) -> Path:
    """One executable cache, outside CORSIA state and private roots."""
    return application_cache_root(home) / "runtimes"


def _pin(kind: str, arch: str | None = None) -> tuple[str, RuntimePin]:
    try:
        selected = arch or macos_arch()
        return selected, RUNTIME_PINS[kind][selected]
    except KeyError as exc:
        raise ManagedRuntimeError(f"CORSIA has no pinned {kind} runtime for this Mac") from exc


def _install_dir(kind: str, arch: str, pin: RuntimePin, root: Path) -> Path:
    return root / kind / pin.version / arch


def _expected_executable(directory: Path, pin: RuntimePin) -> Path:
    return directory / pin.executable


def _marker_path(directory: Path) -> Path:
    return directory / ".corsia-runtime.json"


def _valid_install(directory: Path, kind: str, arch: str, pin: RuntimePin) -> bool:
    try:
        marker = json.loads(_marker_path(directory).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    executable = _expected_executable(directory, pin)
    return marker == {"kind": kind, "arch": arch, **_pin_record(pin)} and executable.is_file() and os.access(executable, os.X_OK)


def runtime_is_installed(kind: str, *, root: Path | None = None, arch: str | None = None) -> bool:
    selected, pin = _pin(kind, arch)
    return _valid_install(_install_dir(kind, selected, pin, root or runtime_cache_root()), kind, selected, pin)


def machine_key() -> str:
    """This machine's pin key: the Mac architecture, or ``linux-<arch>`` on Linux."""
    arch = macos_arch()
    return f"linux-{arch}" if platform.system() == "Linux" else arch


def pinned_executable_path(kind: str, *, root: Path | None = None) -> Path | None:
    """Where this machine's pinned executable lives once installed; fetches nothing.

    None only when no pin exists for this machine.
    """
    try:
        selected, pin = _pin(kind, machine_key())
    except ManagedRuntimeError:
        return None
    return _expected_executable(_install_dir(kind, selected, pin, root or runtime_cache_root()), pin)


def remove_other_versions(kind: str, *, root: Path | None = None) -> None:
    """Delete installed versions of ``kind`` other than this machine's current pin."""
    try:
        _selected, pin = _pin(kind, machine_key())
    except ManagedRuntimeError:
        return
    parent = (root or runtime_cache_root()) / kind
    with _runtime_lock(kind):
        for version_dir in parent.iterdir() if parent.is_dir() else ():
            if version_dir.name == pin.version or version_dir.name.startswith(".") or version_dir.is_symlink():
                continue
            _make_writable(version_dir)
            shutil.rmtree(version_dir, ignore_errors=True)


def installed_runtime_path(kind: str, *, root: Path | None = None) -> Path | None:
    """The verified executable of a pinned runtime for this machine, or None; fetches nothing."""
    try:
        selected = machine_key()
        _selected, pin = _pin(kind, selected)
    except ManagedRuntimeError:
        return None
    install = _install_dir(kind, selected, pin, root or runtime_cache_root())
    return _expected_executable(install, pin) if _valid_install(install, kind, selected, pin) else None


def runtime_fetch_plan(command: str, *, path: str | None = None, root: Path | None = None) -> tuple[str, RuntimePin] | None:
    """Describe a missing pinned download without downloading it."""
    kind = COMMAND_RUNTIME.get(command)
    if kind is None or shutil.which(command, path=path) is not None:
        return None
    selected, pin = _pin(kind)
    return None if runtime_is_installed(kind, root=root, arch=selected) else (kind, pin)


def _matches_pin(sha256: str, archive: Path, pin: RuntimePin) -> bool:
    """Check the download against its pin; a SHA-512 pin re-reads the archive."""
    if not pin.sha512:
        return sha256 == pin.sha256
    digest = hashlib.sha512()
    with archive.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest() == pin.sha512


def _safe_member(name: str) -> bool:
    path = Path(name)
    return not path.is_absolute() and ".." not in path.parts


def _safe_tar_member(member: tarfile.TarInfo) -> bool:
    if not _safe_member(member.name):
        return False
    if not (member.issym() or member.islnk()):
        return True
    target = Path(member.linkname)
    if member.issym():
        target = Path(member.name).parent / target
    if target.is_absolute():
        return False
    depth = 0
    for part in target.parts:
        if part in {"", "."}:
            continue
        if part == "..":
            if depth == 0:
                return False
            depth -= 1
        else:
            depth += 1
    return True


def _extract(archive: Path, destination: Path, pin: RuntimePin) -> None:
    if pin.archive in {"tar.gz", "tar.xz"}:
        with tarfile.open(archive, "r:gz" if pin.archive == "tar.gz" else "r:xz") as source:
            tar_members = source.getmembers()
            if any(not _safe_tar_member(member) for member in tar_members):
                raise ManagedRuntimeUnverifiedError("download archive has an unsafe path")
            for member in tar_members:
                source.extract(member, destination)
    elif pin.archive == "zip":
        with zipfile.ZipFile(archive) as source:
            zip_members = source.infolist()
            if any(not _safe_member(member.filename) or stat.S_ISLNK(member.external_attr >> 16) for member in zip_members):
                raise ManagedRuntimeUnverifiedError("download archive has an unsafe path")
            source.extractall(destination, members=zip_members)
    else:
        raise ManagedRuntimeUnverifiedError("unsupported pinned archive format")


def _make_read_execute_only(path: Path) -> None:
    for item in sorted(path.rglob("*"), reverse=True):
        mode = item.stat().st_mode
        item.chmod(0o555 if item.is_dir() or mode & stat.S_IXUSR else 0o444)
    path.chmod(0o555)


def _make_writable(path: Path) -> None:
    """Restore enough permissions to remove a prior immutable failed install."""
    if path.is_symlink():
        path.unlink()
        return
    for item in sorted(path.rglob("*"), reverse=True):
        if not item.is_symlink():
            item.chmod(0o755 if item.is_dir() else 0o644)
    path.chmod(0o755)


def _runtime_lock(kind: str) -> threading.Lock:
    """Return the one process-local install lock for a pinned runtime kind."""
    with _RUNTIME_LOCKS_GUARD:
        return _RUNTIME_LOCKS.setdefault(kind, threading.Lock())


@contextmanager
def _held_install_lock(kind: str, should_stop: Callable[[], bool] | None) -> Iterator[None]:
    """Hold ``kind``'s install lock; a caller that can stop does so while another install holds it."""
    lock = _runtime_lock(kind)
    while not lock.acquire(timeout=0.25):
        if should_stop is not None and should_stop():
            raise ManagedRuntimeCancelled("pinned runtime install was stopped while another install ran")
    try:
        yield
    finally:
        lock.release()


def ensure_runtime(
    kind: str, *, root: Path | None = None, arch: str | None = None, should_stop: Callable[[], bool] | None = None,
) -> Path:
    """Fetch one pinned runtime atomically, or return its verified executable.

    ``should_stop`` lets a caller end the download early (``ManagedRuntimeCancelled``).
    """
    selected, pin = _pin(kind, arch)
    base = root or runtime_cache_root()
    final = _install_dir(kind, selected, pin, base)
    with _held_install_lock(kind, should_stop):
        if _valid_install(final, kind, selected, pin):
            return _expected_executable(final, pin)
        staging: Path | None = None
        try:
            if final.exists():
                _make_writable(final)
                shutil.rmtree(final)
            final.parent.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=f".{kind}-{pin.version}-", dir=final.parent))
            archive = staging / "download"
            if not _matches_pin(_download(pin.url, archive, should_stop), archive, pin):
                raise ManagedRuntimeChecksumError("download checksum did not match the pinned runtime")
            unpacked = staging / "runtime"
            unpacked.mkdir()
            _extract(archive, unpacked, pin)
            executable = _expected_executable(unpacked, pin)
            if not executable.is_file():
                raise ManagedRuntimeUnverifiedError("download did not contain the pinned executable")
            executable.chmod(executable.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            _marker_path(unpacked).write_text(json.dumps({"kind": kind, "arch": selected, **_pin_record(pin)}, sort_keys=True), encoding="utf-8")
            os.replace(unpacked, final)
            _make_read_execute_only(final)
            return _expected_executable(final, pin)
        except ManagedRuntimeError:
            raise
        except (OSError, tarfile.TarError, zipfile.BadZipFile) as exc:
            raise ManagedRuntimeError(f"pinned runtime install failed: {type(exc).__name__}") from exc
        finally:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)


def command_path(command: str, *, path: str | None = None, root: Path | None = None) -> str | None:
    """Resolve a person install first, then only a matching CORSIA pin."""
    if found := shutil.which(command, path=path):
        return found
    kind = COMMAND_RUNTIME.get(command)
    if kind is None:
        return None
    executable = ensure_runtime(kind, root=root)
    return str(executable if command == "node" else executable.with_name(command))


def runtime_bin_dir(kind: str, *, root: Path | None = None) -> Path | None:
    """Where a pinned runtime's commands will be once installed; fetches nothing."""
    try:
        selected, pin = _pin(kind)
    except ManagedRuntimeError:
        return None
    return _expected_executable(_install_dir(kind, selected, pin, root or runtime_cache_root()), pin).parent


def command_bin_dir(command: str, *, root: Path | None = None) -> Path | None:
    kind = COMMAND_RUNTIME.get(command)
    return ensure_runtime(kind, root=root).parent if kind else None


def installed_command_path(command: str, *, root: Path | None = None) -> str | None:
    """Return a previously verified CORSIA command without fetching anything."""
    kind = COMMAND_RUNTIME.get(command)
    if kind is None or not runtime_is_installed(kind, root=root):
        return None
    _arch, pin = _pin(kind)
    executable = _expected_executable(_install_dir(kind, macos_arch(), pin, root or runtime_cache_root()), pin)
    return str(executable if command == "node" else executable.with_name(command))
