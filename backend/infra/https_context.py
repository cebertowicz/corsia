"""The certificate authorities CORSIA's own connections to the internet trust.

macOS keeps the list Python and ``curl`` read in ``/etc/ssl/cert.pem``, and it changes only with an
operating system update. So on a Mac CORSIA uses the copy of Mozilla's list it ships (certifi), plus
the authorities a person added to ``/etc/ssl/certs``. Linux distributions maintain their list, so
there it stays in use. A list the person names in ``SSL_CERT_FILE`` wins on both.

Pass ``client_context`` to every connection that leaves this machine, and add ``curl_settings`` to the
environment of a ``curl`` CORSIA starts.
"""

from __future__ import annotations

import os
import ssl
import sys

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
