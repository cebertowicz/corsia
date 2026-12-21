#!/bin/bash
# Stage a macOS app and prove bundled Python imports cannot modify it.
set -euo pipefail

[ "$#" -eq 1 ] || { echo "usage: $0 /path/to/CORSIA.app" >&2; exit 64; }
readonly SOURCE_APP="$1"
[ -d "$SOURCE_APP" ] || { echo "error: app bundle not found: $SOURCE_APP" >&2; exit 1; }

readonly TEMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/corsia-python-immutability.XXXXXX")"
cleanup() { rm -rf "$TEMP_ROOT"; }
trap cleanup EXIT

readonly APP="$TEMP_ROOT/CORSIA.app"
ditto "$SOURCE_APP" "$APP"
readonly RESOURCES="$APP/Contents/Resources"
readonly PYTHON_ROOT="$RESOURCES/python314t"
readonly PYTHON="$PYTHON_ROOT/bin/python3"
readonly BACKEND_PACKAGES="$PYTHON_ROOT/backend-packages"
readonly HELPER_ROOT="$RESOURCES/python"
readonly HELPER_PYTHON="$HELPER_ROOT/bin/python3"
readonly OMLX_PACKAGES="$HELPER_ROOT/omlx-packages"
readonly CLASSIFIER_PACKAGES="$HELPER_ROOT/classifier-packages"
readonly BACKEND_ROOT="$RESOURCES/backend"
[ -x "$PYTHON" ] || { echo "error: bundled Python is missing: $PYTHON" >&2; exit 1; }
[ -d "$BACKEND_PACKAGES" ] || { echo "error: bundled site-packages are missing: $BACKEND_PACKAGES" >&2; exit 1; }
[ -x "$HELPER_PYTHON" ] || { echo "error: helper Python is missing: $HELPER_PYTHON" >&2; exit 1; }
[ -d "$OMLX_PACKAGES" ] || { echo "error: bundled MLX packages are missing: $OMLX_PACKAGES" >&2; exit 1; }
[ -d "$CLASSIFIER_PACKAGES" ] || { echo "error: classifier packages are missing: $CLASSIFIER_PACKAGES" >&2; exit 1; }
[ -d "$BACKEND_ROOT" ] || { echo "error: bundled backend is missing: $BACKEND_ROOT" >&2; exit 1; }

snapshot() {
  # The mtime/mode list makes the required before/after file inventory readable;
  # the hashes close the same-second-mtime and content-preserving-path gaps.
  {
    printf 'mtime\tmode\tpath\n'
    find "$APP" -type f -print0 | xargs -0 stat -f '%m\t%p\t%N' | LC_ALL=C sort
    printf 'sha256\tpath\n'
    find "$APP" -type f -print0 | xargs -0 shasum -a 256 | LC_ALL=C sort
  }
}

# Packaging and installation can reset source mtimes. Do that before the
# baseline snapshot: unchecked-hash bytecode must remain usable and read-only.
find "$RESOURCES" -type f -name '*.py' -exec touch {} +
printf 'bundled-python-mtime-reset=simulated\n'

readonly BEFORE="$TEMP_ROOT/before"
readonly AFTER="$TEMP_ROOT/after"
snapshot > "$BEFORE"

python_sources="$(find "$RESOURCES" -type f -name '*.py' | wc -l | tr -d ' ')"
python_bytecode="$(find "$RESOURCES" -type f -name '*.pyc' | wc -l | tr -d ' ')"
printf 'bundled-python-py=%s\n' "$python_sources"
printf 'bundled-python-pyc=%s\n' "$python_bytecode"
check_bytecode() {
  local interpreter="$1"; shift
  "$interpreter" -I -B - "$@" <<'PY'
from importlib.util import cache_from_source
from pathlib import Path
import sys

missing = [source for root in map(Path, sys.argv[1:]) for source in root.rglob("*.py")
           if not Path(cache_from_source(str(source))).is_file()]
if missing:
    for source in missing:
        print(f"missing bytecode: {source}", file=sys.stderr)
    raise SystemExit(1)
PY
}
check_bytecode "$PYTHON" "$PYTHON_ROOT" "$BACKEND_ROOT" "$RESOURCES/scripts"
check_bytecode "$HELPER_PYTHON" "$HELPER_ROOT" "$BACKEND_ROOT" "$RESOURCES/scripts"

env -i PATH="/usr/bin:/bin:/usr/sbin:/sbin" "$PYTHON" -I -c '
import sys
sys.path[:0] = sys.argv[1:]
import json
import ssl
import fastapi
import core
print("bundled-backend-imports=json,ssl,fastapi,core")
' "$BACKEND_PACKAGES" "$BACKEND_ROOT"
env -i PATH="/usr/bin:/bin:/usr/sbin:/sbin" "$HELPER_PYTHON" -I -c '
import sys
sys.path[:0] = sys.argv[1:]
import mlx
import onnxruntime
import tokenizers
print("bundled-helper-imports=mlx,onnxruntime,tokenizers")
' "$OMLX_PACKAGES" "$CLASSIFIER_PACKAGES"

snapshot > "$AFTER"
if ! cmp -s "$BEFORE" "$AFTER"; then
  echo "error: bundled Python imports modified the staged app" >&2
  diff -u "$BEFORE" "$AFTER" >&2 || true
  exit 1
fi
printf 'bundled-python-immutability=passed\n'
