"""CORSIA's own internet connections refuse a withdrawn root and keep trusting everything else.

Servers are real HTTPS sockets on 127.0.0.1. ``SSL_CERT_FILE`` and ``SSL_CERT_DIR`` stand in for the
operating system's list, and each caller's own fetch runs unreplaced.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import http.server
import ipaddress
import ssl
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID
from mailhost_fakes import Authority, make_authority
from websockets.exceptions import InvalidStatus

from api import cli_install
from connections.mailhost import tls
from infra import https_context, relay_client, relay_key, relay_settings, update_status
from library import index, items
from tools import runtime_download

BODY = b"#!/bin/sh\n"
EMSIGN_ECC_G3 = """-----BEGIN CERTIFICATE-----
MIICTjCCAdOgAwIBAgIKPPYHqWhwDtqLhDAKBggqhkjOPQQDAzBrMQswCQYDVQQG
EwJJTjETMBEGA1UECxMKZW1TaWduIFBLSTElMCMGA1UEChMcZU11ZGhyYSBUZWNo
bm9sb2dpZXMgTGltaXRlZDEgMB4GA1UEAxMXZW1TaWduIEVDQyBSb290IENBIC0g
RzMwHhcNMTgwMjE4MTgzMDAwWhcNNDMwMjE4MTgzMDAwWjBrMQswCQYDVQQGEwJJ
TjETMBEGA1UECxMKZW1TaWduIFBLSTElMCMGA1UEChMcZU11ZGhyYSBUZWNobm9s
b2dpZXMgTGltaXRlZDEgMB4GA1UEAxMXZW1TaWduIEVDQyBSb290IENBIC0gRzMw
djAQBgcqhkjOPQIBBgUrgQQAIgNiAAQjpQy4LRL1KPOxst3iAhKAnjlfSU2fySU0
WXTsuwYc58Byr+iuL+FBVIcUqEqy6HyC5ltqtdyzdc6LBtCGI79G1Y4PPwT01xyS
fvalY8L1X44uT6EYGQIrMgqCZH0Wk9GjQjBAMB0GA1UdDgQWBBR8XQKEE9TMipuB
zhccLikenEhjQjAOBgNVHQ8BAf8EBAMCAQYwDwYDVR0TAQH/BAUwAwEB/zAKBggq
hkjOPQQDAwNpADBmAjEAvvNhzwIQHWSVB7gYboiFBS+DCBeQyh+KTOgNG3qxrdWB
CUfvO6wIBHxcmbHtRwfSAjEAnbpV/KlK6O3t5nYBQnvI+GDZjVGLVTv7jHvrZQnD
+JbNR6iC8hZVdyR+EhCVBCyj
-----END CERTIFICATE-----
"""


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
    return make_authority(tmp_path / name)


def _self_signed(tmp_path) -> Authority:
    """A server certificate that is its own issuer and not an authority, as a home server has."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "home server")])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    files = Authority(tmp_path / "home.pem", tmp_path / "home.pem", tmp_path / "home.key")
    files.cert_file.write_bytes(certificate.public_bytes(pem))
    files.key_file.write_bytes(
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return files


@pytest.fixture
def system_list(tmp_path, monkeypatch):
    """Make the given PEM texts the operating system's whole list, as one file and an empty folder."""
    folder = tmp_path / "certs"
    folder.mkdir()
    monkeypatch.setenv("SSL_CERT_DIR", str(folder))
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "absent.pem"))

    def install(*texts: str) -> None:
        (tmp_path / "list.pem").write_text("\n".join(texts))
        monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "list.pem"))

    return install


def _withdraw(monkeypatch, authority: Authority) -> None:
    der = ssl.PEM_cert_to_DER_cert(authority.ca_file.read_text())
    monkeypatch.setattr(https_context, "WITHDRAWN_ROOTS", frozenset({hashlib.sha256(der).hexdigest()}))


def _open(address: str) -> bytes:
    with urllib.request.urlopen(address, timeout=5, context=https_context.client_context()) as response:
        return response.read()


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
def test_each_caller_refuses_a_withdrawn_root_and_reaches_the_rest(fetch, serve, system_list, tmp_path, monkeypatch):
    withdrawn, trusted = _authority(tmp_path, "withdrawn"), _authority(tmp_path, "trusted")
    system_list(withdrawn.ca_file.read_text(), trusted.ca_file.read_text())
    _withdraw(monkeypatch, withdrawn)
    fetch(serve(trusted), tmp_path, monkeypatch)
    (tmp_path / "tool.tar.gz").unlink(missing_ok=True)
    with pytest.raises((OSError, RuntimeError)) as refused:
        fetch(serve(withdrawn), tmp_path, monkeypatch)
    cause = refused.value
    while cause.__cause__ is not None:
        cause = cause.__cause__
    assert ssl.SSLCertVerificationError in (type(cause), type(getattr(cause, "reason", None)))


def test_the_vendors_own_downloads_refuse_it_too(serve, system_list, tmp_path, monkeypatch):
    """The vendor's script fetches the program with the system's curl, so the real curl runs here."""
    withdrawn, trusted = _authority(tmp_path, "withdrawn"), _authority(tmp_path, "trusted")
    system_list(withdrawn.ca_file.read_text(), trusted.ca_file.read_text())
    _withdraw(monkeypatch, withdrawn)
    script = tmp_path / "install.sh"
    used = []

    def update(server: str) -> tuple[str | None, str]:
        script.write_text(
            f'echo "$CURL_CA_BUNDLE" > "{tmp_path}/list"\ncurl -sS {server}/program -o "{tmp_path}/program"\n'
            f'code=$?\necho $code > "{tmp_path}/code"\nexit $code\n')
        monkeypatch.setattr(cli_install, "_download_script", lambda _vendor: script)
        reason = cli_install._run_installer("codex", cli_install.InstallJob())
        used.append(Path((tmp_path / "list").read_text().strip()))
        return reason, (tmp_path / "code").read_text().strip()

    assert update(serve(trusted)) == (None, "0")
    assert (tmp_path / "program").read_bytes() == BODY
    assert update(serve(withdrawn)) == (cli_install.INSTALLER_STOPPED, "60")  # curl's "certificate not trusted"
    assert all(path.suffix == ".pem" and not path.exists() for path in used)


def test_the_emsign_root_is_left_out(system_list, tmp_path):
    trusted = _authority(tmp_path, "trusted")
    system_list(EMSIGN_ECC_G3, trusted.ca_file.read_text())
    assert len(ssl.create_default_context().get_ca_certs()) == 2
    kept = https_context.client_context().get_ca_certs(binary_form=True)
    assert kept == [ssl.PEM_cert_to_DER_cert(trusted.ca_file.read_text())]


def test_a_list_kept_as_a_folder_is_covered(serve, tmp_path, system_list, monkeypatch):
    withdrawn, trusted = _authority(tmp_path, "withdrawn"), _authority(tmp_path, "trusted")
    # Both authorities share a name, so OpenSSL looks for both under one hash.
    names = [f"{_subject_hash(authority)}.{number}" for number, authority in enumerate((withdrawn, trusted))]
    for name, authority in zip(names, (withdrawn, trusted)):
        (tmp_path / "certs" / name).write_text(authority.ca_file.read_text())
    with urllib.request.urlopen(serve(withdrawn), timeout=5, context=ssl.create_default_context()) as response:
        assert response.read() == BODY  # the folder is really in use
    _withdraw(monkeypatch, withdrawn)
    assert _open(serve(trusted)) == BODY
    with pytest.raises(urllib.error.URLError):
        _open(serve(withdrawn))


def _subject_hash(authority: Authority) -> str:
    """The name OpenSSL gives an authority's file in a certificate folder."""
    return subprocess.run(["openssl", "x509", "-noout", "-subject_hash", "-in", str(authority.ca_file)],
                          capture_output=True, text=True, check=True).stdout.strip()


def test_a_certificate_someone_added_still_works(serve, system_list, tmp_path):
    home = _self_signed(tmp_path)
    system_list(EMSIGN_ECC_G3, home.cert_file.read_text())
    assert _open(serve(home)) == BODY


def test_a_damaged_entry_costs_only_itself(serve, system_list, tmp_path):
    trusted = _authority(tmp_path, "trusted")
    damaged = "-----BEGIN CERTIFICATE-----\n{}\n-----END CERTIFICATE-----"
    system_list(EMSIGN_ECC_G3, damaged.format("AAAA"), damaged.format("A"), trusted.ca_file.read_text())
    assert _open(serve(trusted)) == BODY


def test_the_checks_match_pythons_own(system_list):
    system_list(EMSIGN_ECC_G3)
    default, context = ssl.create_default_context(), https_context.client_context()
    for setting in ("verify_mode", "check_hostname", "verify_flags", "options", "minimum_version"):
        assert getattr(context, setting) == getattr(default, setting)
    assert context.get_ca_certs() == []
