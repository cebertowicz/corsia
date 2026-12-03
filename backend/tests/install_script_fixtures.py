"""Shared fake interpreter used by installer tests."""

PYTHON_311_PROBE = (
    'if [ "$1" = -c ]; then exec "$STUB_PYTHON" -c "import sqlite3, sys\n'
    'sys.version_info = (3, 11, 0)\n'
    'sqlite3.sqlite_version_info = ${STUB_SQLITE_INFO:-(3, 50, 4)}\n$2"; fi; '
)
