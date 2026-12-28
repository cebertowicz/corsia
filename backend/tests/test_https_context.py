"""CORSIA's own internet connections trust the list it ships on a Mac, and the system's elsewhere.

Servers are real HTTPS sockets on 127.0.0.1. A throwaway list stands in for the shipped one, and each
caller's own fetch, and the system's ``curl``, run unreplaced.
"""

from __future__ import annotations

import asyncio
import hashlib
import http.server
import ssl
import subprocess
import sys
import threading
import urllib.error
import urllib.request

import certifi
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from mailhost_fakes import Authority, make_authority
from websockets.exceptions import InvalidStatus

from api import cli_install
from connections.mailhost import tls
from infra import https_context, relay_client, relay_key, relay_settings, update_status
from library import index, items
from llm import local_setup_executable
from tools import runtime_download

BODY = b"#!/bin/sh\n"
SETTINGS = ("CURL_CA_BUNDLE", "CURL_SSL_BACKEND", "SSL_CERT_FILE", "SSL_CERT_DIR")
# emSign ECC Root CA - G3, which Mozilla has withdrawn, by SHA-256.
WITHDRAWN = "86a1ecba089c4a8d3bbe2734c612ba341d813e043cf9e8a862cd5c57a36bbe6b"


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # the relay connection reads no answer in 1.0

    def do_GET(self) -> None:
        body = b"[]" if self.path == "/index.json" else b"{}" if self.path == "/latest.json" else BODY
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        pass


@pytest.fixture
def serve():
    """Start an HTTPS server that presents one authority's certificate; returns its address."""
    running = []

    def start(authority: Authority) -> str:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        server.socket = authority.server_context().wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        running.append(server)
        return f"https://127.0.0.1:{server.server_address[1]}"

    yield start
    for server in running:
        server.shutdown()
        server.server_close()


def _authority(tmp_path, name: str) -> Authority:
    (tmp_path / name).mkdir()
    return make_authority(tmp_path / name, name)  # its own name: OpenSSL skips a folder for a name already loaded


def _folder(tmp_path, authority: Authority) -> str:
    """A certificate folder holding this authority, under the name OpenSSL looks it up by."""
    subject = subprocess.run(["openssl", "x509", "-noout", "-subject_hash", "-in", str(authority.ca_file)],
                             capture_output=True, text=True, check=True).stdout.strip()
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / f"{subject}.0").write_bytes(authority.ca_file.read_bytes())
    return str(folder)


@pytest.fixture
def shipped(tmp_path, monkeypatch) -> Authority:
    """On a Mac, nothing set, with a shipped list that holds this one authority. The system's list doesn't."""
    authority = _authority(tmp_path, "shipped")
    monkeypatch.setattr(https_context, "_ON_A_MAC", True)
    monkeypatch.setattr(certifi, "where", lambda: str(authority.ca_file))
    monkeypatch.setattr(https_context, "_ADDED_ON_A_MAC", str(tmp_path / "none-added"))
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    return authority


def _vendor_update(address, _tmp_path, monkeypatch):
    monkeypatch.setitem(cli_install.INSTALL_URLS, "codex", f"{address}/install.sh")
    script = cli_install._download_script("codex")
    script.unlink()


def _update_check(address, _tmp_path, _monkeypatch):
    update_status._manifest(f"{address}/latest.json")


def _library_index(address, _tmp_path, monkeypatch):
    monkeypatch.setattr(index, "INDEX_URL", f"{address}/index.json")
    index._fetch_index()


def _library_item(address, _tmp_path, _monkeypatch):
    items._fetch_raw(f"{address}/SKILL.md")


def _tool_download(address, tmp_path, _monkeypatch):
    runtime_download.download(f"{address}/tool.tar.gz", tmp_path / "tool.tar.gz")


def _mail_host(address, _tmp_path, _monkeypatch):
    with urllib.request.urlopen(address, timeout=5, context=tls.context()):
        pass


def _relay(address, _tmp_path, monkeypatch):
    monkeypatch.setattr(relay_key, "load", Ed25519PrivateKey.generate)
    connection = relay_settings.Connection(address.replace("https:", "wss:"), "agent", "person")
    with pytest.raises(InvalidStatus):  # this server is no relay, but its certificate was taken
        asyncio.run(relay_client.RelayClient()._session(connection))


@pytest.mark.parametrize(
    "fetch", [_vendor_update, _update_check, _library_index, _library_item, _tool_download, _mail_host, _relay])
def test_each_caller_uses_the_shipped_list(fetch, serve, shipped, tmp_path, monkeypatch):
    fetch(serve(shipped), tmp_path, monkeypatch)
    (tmp_path / "tool.tar.gz").unlink(missing_ok=True)
    with pytest.raises((OSError, RuntimeError)) as refused:
        fetch(serve(_authority(tmp_path, "other")), tmp_path, monkeypatch)
    cause = refused.value
    while cause.__cause__ is not None:
        cause = cause.__cause__
    assert ssl.SSLCertVerificationError in (type(cause), type(getattr(cause, "reason", None)))


def _python(address: str, _tmp_path, _monkeypatch) -> bool:
    try:
        with urllib.request.urlopen(address, timeout=5, context=https_context.client_context()):
            return True
    except urllib.error.URLError as error:
        assert isinstance(error.reason, ssl.SSLCertVerificationError)
        return False


def _vendor_script(address: str, tmp_path, monkeypatch) -> bool:
    """Run the installer step on a script that fetches with the system's curl."""
    script = tmp_path / "install.sh"
    script.write_text(f'curl -sS {address}/program -o "{tmp_path}/program"\ncode=$?\necho $code > "{tmp_path}/code"\nexit $code\n')
    monkeypatch.setattr(cli_install, "_download_script", lambda _vendor: script)
    reason = cli_install._run_installer("codex", cli_install.InstallJob())
    code = (tmp_path / "code").read_text().strip()
    assert (reason, code) in ((None, "0"), (cli_install.INSTALLER_STOPPED, "60"))  # 60: curl's "not trusted"
    return code == "0"


def _omlx_download(address: str, tmp_path, _monkeypatch) -> bool:
    try:
        local_setup_executable.run_command(["curl", "-sS", address, "--output", str(tmp_path / "wheel")])
        return True
    except subprocess.CalledProcessError as error:
        assert error.returncode == 60
        return False


every_way = pytest.mark.parametrize("trusts", [_python, _vendor_script, _omlx_download])


@every_way
def test_with_nothing_set_only_the_shipped_list_counts(trusts, serve, shipped, tmp_path, monkeypatch):
    assert trusts(serve(shipped), tmp_path, monkeypatch)
    assert not trusts(serve(_authority(tmp_path, "other")), tmp_path, monkeypatch)


@every_way
def test_an_authority_added_to_macos_certificate_folder_counts_too(trusts, serve, shipped, tmp_path, monkeypatch):
    own = _authority(tmp_path, "own")
    monkeypatch.setattr(https_context, "_ADDED_ON_A_MAC", _folder(tmp_path, own))
    assert trusts(serve(own), tmp_path, monkeypatch)
    assert trusts(serve(shipped), tmp_path, monkeypatch)


@every_way
def test_a_folder_the_person_names_adds_to_the_shipped_list(trusts, serve, shipped, tmp_path, monkeypatch):
    own = _authority(tmp_path, "own")
    monkeypatch.setenv("SSL_CERT_DIR", _folder(tmp_path, own))
    assert trusts(serve(own), tmp_path, monkeypatch)
    assert trusts(serve(shipped), tmp_path, monkeypatch)
    # macOS's own file isn't loaded beside them; a folder's certificates aren't listed until used.
    listed = https_context.client_context().get_ca_certs(binary_form=True)
    assert listed == [ssl.PEM_cert_to_DER_cert(shipped.ca_file.read_text())]


@every_way
def test_a_list_the_person_names_replaces_the_shipped_one(trusts, serve, shipped, tmp_path, monkeypatch):
    own = _authority(tmp_path, "own")
    monkeypatch.setenv("SSL_CERT_FILE", str(own.ca_file))
    assert trusts(serve(own), tmp_path, monkeypatch)
    assert not trusts(serve(shipped), tmp_path, monkeypatch)


@pytest.mark.parametrize("trusts", [_vendor_script, _omlx_download])
def test_a_list_the_person_names_for_curl_is_kept(trusts, serve, shipped, tmp_path, monkeypatch):
    own = _authority(tmp_path, "own")
    monkeypatch.setenv("CURL_CA_BUNDLE", str(own.ca_file))
    assert trusts(serve(own), tmp_path, monkeypatch)
    assert not trusts(serve(shipped), tmp_path, monkeypatch)


@pytest.mark.parametrize(("name", "value"), [("CURL_CA_BUNDLE", "/own.pem"), ("CURL_SSL_BACKEND", "secure-transport")])
def test_what_the_person_chose_for_curl_is_all_it_gets(name, value, shipped, monkeypatch):
    monkeypatch.setenv(name, value)
    assert https_context.curl_settings() == {name: value}


def test_off_a_mac_the_systems_own_list_stays_in_use(shipped, monkeypatch):
    monkeypatch.setattr(https_context, "_ON_A_MAC", False)
    assert https_context.curl_settings() == {}
    context, default = https_context.client_context(), ssl.create_default_context()
    assert context.cert_store_stats() == default.cert_store_stats()


@pytest.mark.skipif(sys.platform != "darwin", reason="the shipped list is used on a Mac")
def test_the_real_shipped_list_lacks_the_withdrawn_root(monkeypatch):
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    trusted = {hashlib.sha256(der).hexdigest() for der in https_context.client_context().get_ca_certs(binary_form=True)}
    assert len(trusted) > 50 and WITHDRAWN not in trusted
