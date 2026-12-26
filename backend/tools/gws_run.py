"""Run the pinned gws program in the sandbox local connected apps run under.

The account's access token reaches only gws's own process, through its environment, and is
scrubbed from everything gws prints before anything else sees it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
from pathlib import Path
from typing import NamedTuple

import certifi

from tools.gws_messages import FETCHED_AT_START, NOT_FOUND

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 120
CACHE_NAME = "corsia-gws"
_TOKEN_SHAPE = re.compile(r"ya29\.[A-Za-z0-9._\-]+")
TOKEN_ENV = "GOOGLE_WORKSPACE_CLI_TOKEN"

UNSAFE_NAME = re.compile(r"[^A-Za-z0-9@._+-]")


class GwsUnavailable(Exception):
    """The gws program or its sandbox can't be set up; the text is safe to show."""


class Completed(NamedTuple):
    code: int
    stdout: str
    stderr: str


def build_args(
    args: list[str], params: dict | None, body: dict | None, upload: str | None, output: str | None,
) -> list[str]:
    """The words after ``gws`` for one call; ``upload`` and ``output`` are already workspace paths."""
    built = list(args)
    for flag, data in (("--params", params), ("--json", body)):
        if data is not None:
            built += [flag, json.dumps(data)]
    for flag, path in (("--upload", upload), ("--output", output)):
        if path is not None:
            built += [flag, path]
    return built


def scrub(text: str, token: str | None) -> str:
    """``text`` with the access token, and anything shaped like one, removed."""
    if token:
        text = text.replace(token, "[token]")
    return _TOKEN_SHAPE.sub("[token]", text)


def config_dir(account_id: str) -> Path:
    """A writable folder for gws's own cache, in CORSIA's cache area and outside the workspace."""
    from tools.mcp_local_transport import mcp_cache_root

    folder = mcp_cache_root() / CACHE_NAME / "config" / UNSAFE_NAME.sub("_", account_id)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def gws_program() -> Path:
    """The gws that ships with CORSIA: the app's bundled copy, else the one the installer or a start set up.

    Never downloads anything.
    """
    from infra.platform_paths import app_bundle_root
    from tools.managed_runtime import installed_runtime_path

    bundle = app_bundle_root()
    bundled = None if bundle is None else bundle / "Contents" / "Resources" / "libexec" / "gws"
    if bundled is not None and bundled.is_file():
        return bundled
    if (installed := installed_runtime_path("gws")) is not None:
        return installed
    raise GwsUnavailable(NOT_FOUND + FETCHED_AT_START if bundle is None else NOT_FOUND)


def install_missing_gws() -> None:
    """At a source install's start, fetch the pinned gws if it's missing, then delete the version it replaces.

    The app brings its own copy. A failure is logged, and the next start tries again.
    """
    from connections.pinned_harness import install_pinned
    from infra.platform_paths import app_bundle_root
    from tools.managed_runtime import ManagedRuntimeError, installed_runtime_path, remove_other_versions

    if app_bundle_root() is not None or installed_runtime_path("gws") is not None:
        return
    try:
        install_pinned("gws")
        remove_other_versions("gws")
    except ManagedRuntimeError as exc:
        log.warning("could not set up CORSIA's gws copy: %s", exc)


def _launch(words: list[str], account_id: str, token: str | None, workdir: Path | None):
    """The sandboxed launch of gws for ``words``: its parameters and the profile file to delete after.

    gws only reads ``--upload`` and writes ``--output`` files inside its working directory, so that
    is the workspace.
    """
    from mcp.client.stdio import get_default_environment

    from tools.mcp_config import MCPConfigError
    from tools.mcp_local_transport import safehouse_stdio_parameters

    program = str(gws_program())
    env = {"GOOGLE_WORKSPACE_CLI_CONFIG_DIR": str(config_dir(account_id)), "SSL_CERT_FILE": certifi.where()}
    if token:
        env[TOKEN_ENV] = token
    try:
        params, profile = safehouse_stdio_parameters(
            CACHE_NAME, {"connected_app_id": CACHE_NAME}, program, words, env, cwd=workdir,
        )
    except MCPConfigError as error:
        raise GwsUnavailable(str(error)) from None
    return params, profile, {**get_default_environment(), **params.env}


def _run(words: list[str], account_id: str, token: str | None, workdir: Path | None) -> Completed:
    params, profile, env = _launch(words, account_id, token, workdir)
    try:
        done = subprocess.run(
            [params.command, *params.args], env=env, cwd=params.cwd, capture_output=True,
            text=True, timeout=TIMEOUT_SECONDS, check=False,
        )
    except subprocess.TimeoutExpired:
        return Completed(1, "", "gws did not answer in time.")
    finally:
        profile.unlink(missing_ok=True)
    return Completed(done.returncode, scrub(done.stdout, token), scrub(done.stderr, token))


async def run_gws(words: list[str], *, account_id: str, token: str | None, workdir: Path | None = None) -> Completed:
    """Run ``gws <words>`` as one account (``token`` None: no sign-in at all) and return scrubbed output."""
    return await asyncio.to_thread(_run, words, account_id, token, workdir)
