"""The certificate authorities trusted by the connections that use this module.

macOS keeps the list Python and ``curl`` read in ``/etc/ssl/cert.pem``, and it changes only with an
operating system update. So on a Mac CORSIA uses the copy of Mozilla's list it ships (certifi), plus
the authorities a person added to ``/etc/ssl/certs``. Linux distributions maintain their list, so
there it stays in use. A list the person names in ``SSL_CERT_FILE`` wins on both.

A connection Python opens takes ``client_context``; a ``curl`` CORSIA starts takes ``curl_settings`` in
its environment, and a ``git`` command that contacts a remote takes ``git_settings``.
"""

from __future__ import annotations

import os
import ssl
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

from infra.backend_git import git_argv

_ON_A_MAC = sys.platform == "darwin"
_ADDED_ON_A_MAC = "/etc/ssl/certs"  # macOS ships it empty


def _in_place_of_macos_list() -> dict[str, str]:
    """The file and folder to trust on a Mac; empty where the system's list or the person's own applies."""
    if not _ON_A_MAC or os.environ.get("SSL_CERT_FILE"):
        return {}
    import certifi  # here, because the Linux installer runs this module before any package is installed

    return {"SSL_CERT_FILE": certifi.where(), "SSL_CERT_DIR": os.environ.get("SSL_CERT_DIR") or _ADDED_ON_A_MAC}


def client_context() -> ssl.SSLContext:
    """A fresh client context: certificate required, host name checked."""
    trusted = _in_place_of_macos_list()
    return ssl.create_default_context(cafile=trusted.get("SSL_CERT_FILE"), capath=trusted.get("SSL_CERT_DIR"))


def curl_settings() -> dict[str, str]:
    """The environment that makes ``curl`` trust the same authorities. A person's own settings are kept."""
    names = ("CURL_CA_BUNDLE", "SSL_CERT_FILE", "SSL_CERT_DIR")
    return {name: os.environ[name] for name in names if os.environ.get(name)} | _in_place_of_macos_list()


def git_settings(repo: Path, remote: str | None = None, env: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment that makes one ``git`` command to ``remote`` trust the same authorities.

    Empty, so git decides as it always did, when the address isn't https or the person has chosen a list
    for git themselves: in the environment, or in any config git reads for that address. No ``remote``
    means the one a plain ``git pull`` would use. Anything but a remote, such as a branch that follows it
    in the command, also comes back empty, with no error. Contacts nothing.
    """
    env = os.environ if env is None else env
    trusted = _in_place_of_macos_list()
    if not trusted or "GIT_SSL_CAINFO" in env or "GIT_SSL_CAPATH" in env:
        return {}

    def ask(*args: str) -> str:
        # An error git has here, it has again in the command that follows, which reports it.
        return subprocess.run(git_argv(*args), cwd=repo, env=env, capture_output=True, text=True, timeout=30).stdout

    address = ask("ls-remote", "--get-url", *([remote] if remote else [])).strip()
    if not address.lower().startswith("https:"):
        return {}
    own = ask("config", "--get-urlmatch", "http", address).lower().splitlines()
    if any(line.startswith(("http.sslcainfo", "http.sslcapath")) for line in own):
        return {}
    return {"GIT_SSL_CAINFO": trusted["SSL_CERT_FILE"], "GIT_SSL_CAPATH": trusted["SSL_CERT_DIR"]}
