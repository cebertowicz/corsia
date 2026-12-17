"""The mail-host fixture presents a certificate valid under strict verification."""

import socket
import ssl

import pytest
from mailhost_fakes import FakeSmtp, make_authority


def test_mailhost_ca_verifies_strictly_and_rejects_wrong_hostname(tmp_path) -> None:
    authority = make_authority(tmp_path)
    server = FakeSmtp(authority, user="test", password="test")
    context = authority.client_context()
    context.verify_flags |= ssl.VERIFY_X509_STRICT
    try:
        with socket.create_connection(("127.0.0.1", server.port)) as raw:
            with context.wrap_socket(raw, server_hostname="localhost") as connection:
                assert connection.version()
        with socket.create_connection(("127.0.0.1", server.port)) as raw:
            with pytest.raises(ssl.SSLCertVerificationError):
                context.wrap_socket(raw, server_hostname="wrong.example")
    finally:
        server.close()
