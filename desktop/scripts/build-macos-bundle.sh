#!/bin/bash
# Build CORSIA's signed-app resources. Run from any directory on macOS 15+.
set -euo pipefail

readonly ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
readonly BUILD_ROOT="$ROOT/desktop/.build-macos"
readonly BUNDLE_ROOT="$ROOT/desktop/bundle"
readonly PYTHON_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.14.11%2B20261215-aarch64-apple-darwin-freethreaded-install_only.tar.gz"
readonly PYTHON_SHA256="0b00f9ec68a6da4605af497373d177a2b868ab37f9a2710524ef704b210348b9"
readonly PYTHON_ARCHIVE="python-3.14t.tar.gz"
readonly HELPER_PYTHON_VERSION="3.11.18+20261215"
readonly HELPER_PYTHON_ARCHIVE="cpython-${HELPER_PYTHON_VERSION}-aarch64-apple-darwin-install_only.tar.gz"
readonly HELPER_PYTHON_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.11.18%2B20261215-aarch64-apple-darwin-install_only.tar.gz"
readonly HELPER_PYTHON_SHA256="d9fcb9ccd4e3bc66bc775bdf595789bc5bd1a12716d2742a0f071e7f8502446f"
# Shared with source setup; this file is valid both as shell and Python.
source "$ROOT/backend/llm/omlx_release.py"
readonly OMLX_VERSION OMLX_SHA256
readonly OMLX_WHEEL="omlx-${OMLX_VERSION}-cp311-cp311-macosx_15_0_universal2.whl"
readonly OMLX_URL="https://github.com/jundot/omlx/releases/download/v${OMLX_VERSION}/${OMLX_WHEEL}"
# Build Git from its upstream release instead of copying Apple's CLT binary. Runtime
# prefix discovery makes helpers and templates follow the executable after CORSIA.app moves.
readonly GIT_VERSION="2.53.1"
readonly GIT_ARCHIVE="git-${GIT_VERSION}.tar.xz"
# kernel.org's CDN, not mirrors.edge: that name resolves to one regional mirror, which can
# stop answering for minutes; the CDN serves the same signed tarball from many locations.
readonly GIT_URL="https://cdn.kernel.org/pub/software/scm/git/${GIT_ARCHIVE}"
readonly GIT_SHA256="5b1ddf295034a3b0d86101a626fbf530a5ce733eb1bcbd98b79aef5cd39a205e"
readonly GIT_SOURCE="$BUILD_ROOT/git-${GIT_VERSION}"
# The browser tool's CLI: the upstream native arm64 build. The version must stay inside
# _VERIFIED_FAMILIES in backend/host_access/browser_cli.py.
readonly AGENT_BROWSER_VERSION="0.31.2"
readonly AGENT_BROWSER_URL="https://github.com/vercel-labs/agent-browser/releases/download/v${AGENT_BROWSER_VERSION}/agent-browser-darwin-arm64"
readonly AGENT_BROWSER_SHA256="98042bcfee9afdf6119d6817a04ef5897f519f290491664911779b084ae1b82a"
readonly AGENT_BROWSER_LICENSE_URL="https://raw.githubusercontent.com/vercel-labs/agent-browser/v${AGENT_BROWSER_VERSION}/LICENSE"
readonly AGENT_BROWSER_LICENSE_SHA256="014bb31e83d5c2e76aea1cc6e82217346ab41362f32cb355ad0f5c10aa0aeaff"
# The sandbox every agent shell runs inside: one self-contained bash script. Its floor is
# _MIN_SAFEHOUSE_VERSION in backend/tools/shell_guard.py; without it every shell command is refused.
readonly SAFEHOUSE_VERSION="0.11.1"
readonly SAFEHOUSE_URL="https://github.com/eugene1g/agent-safehouse/releases/download/v${SAFEHOUSE_VERSION}/safehouse.sh"
readonly SAFEHOUSE_SHA256="dd96f92d77aebf142e0ee33f38754b6dc6c6f7a1245129b715f7deea488e3d78"
readonly SAFEHOUSE_LICENSE_URL="https://raw.githubusercontent.com/eugene1g/agent-safehouse/v${SAFEHOUSE_VERSION}/LICENSE"
readonly SAFEHOUSE_LICENSE_SHA256="cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
# The Google Workspace CLI behind the gws tool, in libexec: agents reach it only through that
# tool, never from a shell PATH. Shared with the runtime pins; valid both as shell and Python.
source "$ROOT/backend/tools/gws_release.py"
readonly GWS_VERSION GWS_MAC_ARM64_SHA256
readonly GWS_ARCHIVE="google-workspace-cli-aarch64-apple-darwin.tar.gz"
readonly GWS_URL="https://github.com/googleworkspace/cli/releases/download/v${GWS_VERSION}/${GWS_ARCHIVE}"
# The search program behind the server's file and knowledge searches, in libexec, on no PATH:
# backend/tools/ripgrep_program.py starts it by full path. Built from its published source because
# the maker's Mac build carries PCRE2 10.45, which has a published flaw (CVE-2025-58050) and which
# no search here uses. The crate's Cargo.lock pins every dependency by checksum.
readonly RIPGREP_VERSION="16.0.0"
readonly RIPGREP_URL="https://static.crates.io/crates/ripgrep/ripgrep-${RIPGREP_VERSION}.crate"
readonly RIPGREP_SHA256="bc0622e53bb9c097500ebbd2db7f00e4ec332cd1a2432cad3f127ee21655f41b"

skip_dmg=false
for argument in "$@"; do
  case "$argument" in
    --skip-dmg) skip_dmg=true ;;
    *) echo "usage: $0 [--skip-dmg]" >&2; exit 64 ;;
  esac
done

fail() { echo "error: $*" >&2; exit 1; }
fetch_verified() {
  local url="$1" file="$2" digest="$3"
  curl --fail --location --retry 3 --retry-all-errors --silent --show-error "$url" --output "$file"
  echo "${digest}  ${file}" | shasum --algorithm 256 --check --status || fail "SHA-256 mismatch for $(basename "$file")"
}
fetch_agent_browser() {
  local download="$BUILD_ROOT/downloads/agent-browser-darwin-arm64"
  fetch_verified "$AGENT_BROWSER_URL" "$download" "$AGENT_BROWSER_SHA256"
  install -m 0755 "$download" "$BUNDLE_ROOT/bin/agent-browser"
  fetch_verified "$AGENT_BROWSER_LICENSE_URL" "$BUILD_ROOT/downloads/agent-browser-LICENSE" "$AGENT_BROWSER_LICENSE_SHA256"
  mkdir -p "$BUNDLE_ROOT/licenses/agent-browser"
  install -m 0644 "$BUILD_ROOT/downloads/agent-browser-LICENSE" "$BUNDLE_ROOT/licenses/agent-browser/LICENSE"
  printf 'agent-browser %s\n%s\nsha256 %s\n' "$AGENT_BROWSER_VERSION" "$AGENT_BROWSER_URL" "$AGENT_BROWSER_SHA256" > "$BUNDLE_ROOT/licenses/agent-browser/SOURCE"
  [ "$("$BUNDLE_ROOT/bin/agent-browser" --version)" = "agent-browser $AGENT_BROWSER_VERSION" ] \
    || fail "bundled agent-browser does not report version $AGENT_BROWSER_VERSION"
}
fetch_safehouse() {
  local download="$BUILD_ROOT/downloads/safehouse.sh" license="$BUILD_ROOT/downloads/safehouse-LICENSE"
  fetch_verified "$SAFEHOUSE_URL" "$download" "$SAFEHOUSE_SHA256"
  fetch_verified "$SAFEHOUSE_LICENSE_URL" "$license" "$SAFEHOUSE_LICENSE_SHA256"
  install -m 0755 "$download" "$BUNDLE_ROOT/bin/safehouse"
  mkdir -p "$BUNDLE_ROOT/licenses/safehouse"
  install -m 0644 "$license" "$BUNDLE_ROOT/licenses/safehouse/LICENSE"
  printf 'agent-safehouse %s\n%s\nsha256 %s\n' "$SAFEHOUSE_VERSION" "$SAFEHOUSE_URL" "$SAFEHOUSE_SHA256" > "$BUNDLE_ROOT/licenses/safehouse/SOURCE"
  [ "$("$BUNDLE_ROOT/bin/safehouse" --version | grep -Eo '[0-9]+\.[0-9]+\.[0-9]+' | head -1)" = "$SAFEHOUSE_VERSION" ] \
    || fail "bundled safehouse does not report version $SAFEHOUSE_VERSION"
}
fetch_gws() {
  local download="$BUILD_ROOT/downloads/$GWS_ARCHIVE" unpacked="$BUILD_ROOT/gws"
  fetch_verified "$GWS_URL" "$download" "$GWS_MAC_ARM64_SHA256"
  mkdir -p "$unpacked" "$BUNDLE_ROOT/libexec" "$BUNDLE_ROOT/licenses/gws"
  tar -xzf "$download" -C "$unpacked"
  install -m 0755 "$unpacked/gws" "$BUNDLE_ROOT/libexec/gws"
  install -m 0644 "$unpacked/LICENSE" "$BUNDLE_ROOT/licenses/gws/LICENSE"
  printf 'gws %s\n%s\nsha256 %s\n' "$GWS_VERSION" "$GWS_URL" "$GWS_MAC_ARM64_SHA256" > "$BUNDLE_ROOT/licenses/gws/SOURCE"
  [ "$("$BUNDLE_ROOT/libexec/gws" --version | head -1)" = "gws $GWS_VERSION" ] \
    || fail "bundled gws does not report version $GWS_VERSION"
}
build_ripgrep() {
  local archive="$BUILD_ROOT/downloads/ripgrep-${RIPGREP_VERSION}.crate"
  local source="$BUILD_ROOT/ripgrep-${RIPGREP_VERSION}" target="$BUILD_ROOT/ripgrep-target" name
  fetch_verified "$RIPGREP_URL" "$archive" "$RIPGREP_SHA256"
  tar -xzf "$archive" -C "$BUILD_ROOT"
  # ripgrep's build script writes the commit of the Git checkout around it into its version;
  # the ceiling stops Git from finding this repository, which is not ripgrep's.
  GIT_CEILING_DIRECTORIES="$BUILD_ROOT" \
    cargo build --manifest-path "$source/Cargo.toml" --profile release-lto --locked --target-dir "$target"
  mkdir -p "$BUNDLE_ROOT/libexec" "$BUNDLE_ROOT/licenses/ripgrep"
  install -m 0755 "$target/release-lto/rg" "$BUNDLE_ROOT/libexec/rg"
  # Cargo.lock names the crates compiled in, for scripts/third_party_notices.py.
  for name in COPYING LICENSE-MIT UNLICENSE Cargo.lock; do
    install -m 0644 "$source/$name" "$BUNDLE_ROOT/licenses/ripgrep/$name"
  done
  printf 'ripgrep %s\n%s\nsha256 %s\n' "$RIPGREP_VERSION" "$RIPGREP_URL" "$RIPGREP_SHA256" > "$BUNDLE_ROOT/licenses/ripgrep/SOURCE"
  [ "$("$BUNDLE_ROOT/libexec/rg" --version | head -1)" = "ripgrep $RIPGREP_VERSION" ] \
    || fail "bundled ripgrep does not report version $RIPGREP_VERSION"
}
build_git_runtime() {
  local archive="$BUILD_ROOT/downloads/$GIT_ARCHIVE"
  local stage="$BUILD_ROOT/git-stage"
  local stage_root="$stage/git-runtime"
  local stage_core="$stage_root/libexec/git-core"
  local bundle_core="$BUNDLE_ROOT/libexec/git-core"
  local -a git_make_args=(
    prefix=/git-runtime
    RUNTIME_PREFIX=YesPlease
    SKIP_DASHED_BUILT_INS=YesPlease
    NO_GETTEXT=YesPlease
    NO_TCLTK=YesPlease
    NO_PERL=YesPlease
    NO_PYTHON=YesPlease
    NO_BASH_COMPLETION=YesPlease
  )
  # Git runs these built-ins by their dashed names for local transports.
  # SKIP_DASHED_BUILT_INS installs them only in bin/; they ship in the exec
  # path instead, the one directory Git puts ahead of the caller's PATH.
  local -a transport_built_ins=(git-upload-pack git-receive-pack git-upload-archive)
  # Server-side helpers, and scalar, which is its own binary; none ship.
  local -a excluded_core=(git-daemon git-http-backend git-shell git-cvsserver scalar)
  local entry name

  fetch_verified "$GIT_URL" "$archive" "$GIT_SHA256"
  tar -xJf "$archive" -C "$BUILD_ROOT"
  make -C "$GIT_SOURCE" -j2 "${git_make_args[@]}"
  make -C "$GIT_SOURCE" "${git_make_args[@]}" INSTALL_SYMLINKS=YesPlease DESTDIR="$stage" install

  # The installed stage, rather than selected build outputs, is the runtime
  # contract: it retains every Git scripted subcommand and relocatable template.
  [ -x "$stage_root/bin/git" ] || fail "Git install did not produce bin/git"
  [ -d "$stage_core" ] || fail "Git install did not produce libexec/git-core"
  [ -d "$stage_root/share/git-core/templates" ] || fail "Git install did not produce templates"
  mkdir -p "$BUNDLE_ROOT/bin" "$bundle_core" \
    "$BUNDLE_ROOT/share/git-core/templates" "$BUNDLE_ROOT/licenses/git"
  install -m 0755 "$stage_root/bin/git" "$BUNDLE_ROOT/bin/git"

  # Tauri copies resources with symlinks dereferenced, so stage the regular files
  # that will ship: each kept link becomes a copy of its target here, and a link
  # to a binary that does not ship is dropped instead of becoming a copy of it.
  local -a core_filter=()
  for name in "${excluded_core[@]}"; do core_filter+=(--exclude "/$name"); done
  while IFS= read -r -d '' entry; do
    case "$(realpath "$entry")" in
      "$(realpath "$stage_core")"/*|"$(realpath "$stage_root/bin/git")") ;;
      *) core_filter+=(--exclude "/${entry#"$stage_core/"}") ;;
    esac
  done < <(find "$stage_core" -type l -print0)
  rsync -a --copy-links --delete "${core_filter[@]}" "$stage_core/" "$bundle_core/"
  for name in "${transport_built_ins[@]}"; do
    [ "$(realpath "$stage_root/bin/$name")" = "$(realpath "$stage_root/bin/git")" ] \
      || fail "Git install did not provide $name as the git built-in"
    install -m 0755 "$stage_root/bin/git" "$bundle_core/$name"
  done
  rsync -a --copy-links --delete "$stage_root/share/git-core/templates/" "$BUNDLE_ROOT/share/git-core/templates/"
  entry="$(find "$BUNDLE_ROOT/bin/git" "$BUNDLE_ROOT/libexec" "$BUNDLE_ROOT/share" -type l -print -quit)"
  [ -z "$entry" ] || fail "staged Git resource is a symlink Tauri would copy: $entry"

  install -m 0644 "$GIT_SOURCE/COPYING" "$BUNDLE_ROOT/licenses/git/COPYING"
  install -m 0644 "$archive" "$BUNDLE_ROOT/licenses/git/$GIT_ARCHIVE"
  printf 'Corresponding source for Git %s\nUpstream URL: %s\nSHA-256: %s\nBuild: %s\n' \
    "$GIT_VERSION" "$GIT_URL" "$GIT_SHA256" "${git_make_args[*]:1}" > "$BUNDLE_ROOT/licenses/git/SOURCE"
}

[ -n "$PYTHON_URL" ] && [ -n "$PYTHON_SHA256" ] || fail "set the verified 3.14t archive URL and published SHA-256"
[ "$(uname -s)" = "Darwin" ] || fail "macOS is required"
[ "$(uname -m)" = "arm64" ] || fail "Apple silicon is required"
command -v npm >/dev/null || fail "npm is required"
command -v make >/dev/null || fail "make is required to build bundled Git"
build_number="$(git -C "$ROOT" rev-list --count HEAD)"
app_version="${CORSIA_APP_VERSION:-0.1.0-dev.$build_number}"
macos_short_version="${CORSIA_MACOS_SHORT_VERSION:-0.1.0}"
# CFBundleVersion is an integer-only build sequence, deliberately separate
# from the prerelease marketing version (for example, 0.1.0-dev.N).
macos_bundle_version="${CORSIA_MACOS_BUNDLE_VERSION:-1.0.$build_number}"
[[ "$app_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]] || fail "invalid app version: $app_version"
[[ "$macos_short_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "invalid macOS short version: $macos_short_version"
[[ "$macos_bundle_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "invalid macOS bundle version: $macos_bundle_version"
"$ROOT/desktop/scripts/install-rust-toolchain.sh"
export RUSTUP_HOME="$ROOT/desktop/.rust-toolchain/rustup"
export CARGO_HOME="$ROOT/desktop/.rust-toolchain/cargo"
export PATH="$CARGO_HOME/bin:$PATH"
# Every pip below checks package servers with the bundled Python and pip's own certificate list,
# not the build machine's trust settings. A variable, not a flag: when pip compiles a package it
# starts another pip for the build tools, and passes this option on only through the environment.
export PIP_USE_DEPRECATED=legacy-certs
command -v cargo >/dev/null || fail "scoped Rust cargo is required"

rm -rf "$BUILD_ROOT" "$BUNDLE_ROOT"
mkdir -p "$BUILD_ROOT/downloads" "$BUNDLE_ROOT/bin"
bash "$ROOT/desktop/scripts/write-updater-endpoint-resource.sh" \
  "$ROOT/desktop/src-tauri/tauri.conf.json" "$BUNDLE_ROOT/updater-endpoint.json"
mkdir -p "$BUILD_ROOT/downloads/backend-python" "$BUILD_ROOT/downloads/helper-python"
fetch_verified "$PYTHON_URL" "$BUILD_ROOT/downloads/backend-python/$PYTHON_ARCHIVE" "$PYTHON_SHA256"
tar -xzf "$BUILD_ROOT/downloads/backend-python/$PYTHON_ARCHIVE" -C "$BUILD_ROOT/downloads/backend-python"
mv "$BUILD_ROOT/downloads/backend-python/python" "$BUNDLE_ROOT/python314t"
readonly PYTHON="$BUNDLE_ROOT/python314t/bin/python3"
[ -x "$PYTHON" ] || fail "standalone Python did not contain python/bin/python3"
"$PYTHON" -I -c 'import sys, sysconfig; assert sys.version_info[:2] == (3, 14), sys.version; assert sysconfig.get_config_var("Py_GIL_DISABLED") == 1'
mkdir -p "$BUILD_ROOT/helper"
fetch_verified "$HELPER_PYTHON_URL" "$BUILD_ROOT/downloads/helper-python/$HELPER_PYTHON_ARCHIVE" "$HELPER_PYTHON_SHA256"
tar -xzf "$BUILD_ROOT/downloads/helper-python/$HELPER_PYTHON_ARCHIVE" -C "$BUILD_ROOT/helper"
mv "$BUILD_ROOT/helper/python" "$BUNDLE_ROOT/python"
readonly HELPER_PYTHON="$BUNDLE_ROOT/python/bin/python3"
"$HELPER_PYTHON" -I -c 'import sys; assert sys.version_info[:2] == (3, 11), sys.version'
# The server's named interpreter lives outside python/bin: agent shells put that folder on PATH,
# and on a case-insensitive volume a CORSIA there would answer for the corsia command.
mkdir -p "$BUNDLE_ROOT/python314t/libexec"
cp "$PYTHON" "$BUNDLE_ROOT/python314t/libexec/CORSIA"
[ -x "$BUNDLE_ROOT/python314t/libexec/CORSIA" ] || fail "named Python interpreter is not executable"
"$BUNDLE_ROOT/python314t/libexec/CORSIA" -I -c 'import sys; assert sys.prefix.endswith("/python314t"), sys.prefix'

fetch_verified "$OMLX_URL" "$BUILD_ROOT/downloads/$OMLX_WHEEL" "$OMLX_SHA256"
# ONNX Runtime runs in the 3.11 child. The 3.14t backend needs a newer
# tokenizers wheel; the child continues to use the lock's 0.23.1 pin.
# LiteLLM's pinned source declares Python <3.14; its runtime dependencies are
# individually pinned in the lock and are installed with the rest below.
"$PYTHON" "$ROOT/backend/requirements_314t.py" backend > "$BUILD_ROOT/backend-requirements.txt"
"$PYTHON" "$ROOT/backend/requirements_314t.py" litellm > "$BUILD_ROOT/litellm-requirement.txt"
# duckdb, fastuuid, pycrdt and zstandard ship no free-threaded wheel, so they are compiled from
# source. A dev build names a folder of its own earlier copies in CORSIA_DEV_WHEELHOUSE; when
# that is unset, as for a stable release or a local build, the four are compiled every time.
source_packages=(--no-binary "duckdb,fastuuid,pycrdt,zstandard")
if [ -n "${CORSIA_DEV_WHEELHOUSE:-}" ]; then
  "$PYTHON" "$ROOT/backend/requirements_314t.py" source-builds > "$BUILD_ROOT/source-build-requirements.txt"
  source_packages_start="$SECONDS"
  source_packages_result="reused saved copies"
  # The copies count only if all four pinned versions install from the folder alone. A missing,
  # damaged or mismatched copy recompiles all four.
  if ! "$PYTHON" -m pip install --no-cache-dir --no-deps --no-index --only-binary :all: \
      --find-links "$CORSIA_DEV_WHEELHOUSE" --target "$BUILD_ROOT/source-packages-check" \
      --requirement "$BUILD_ROOT/source-build-requirements.txt"; then
    source_packages_result="compiled"
    mkdir -p "$CORSIA_DEV_WHEELHOUSE"
    rm -f "$CORSIA_DEV_WHEELHOUSE"/*.whl
    "$PYTHON" -m pip wheel --no-cache-dir --no-deps --only-binary :all: "${source_packages[@]}" \
      --wheel-dir "$CORSIA_DEV_WHEELHOUSE" --requirement "$BUILD_ROOT/source-build-requirements.txt"
  fi
  echo "source packages: $source_packages_result in $((SECONDS - source_packages_start))s"
  source_packages=(--find-links "$CORSIA_DEV_WHEELHOUSE")
fi
"$PYTHON" -m pip install --no-cache-dir --only-binary :all: "${source_packages[@]}" \
  --target "$BUNDLE_ROOT/python314t/backend-packages" --requirement "$BUILD_ROOT/backend-requirements.txt"
"$PYTHON" -m pip install --no-cache-dir --no-deps --ignore-requires-python \
  --target "$BUNDLE_ROOT/python314t/backend-packages" --requirement "$BUILD_ROOT/litellm-requirement.txt"
"$HELPER_PYTHON" -m pip install --no-cache-dir --target "$BUNDLE_ROOT/python/omlx-packages" \
  --constraint "$ROOT/backend/llm/omlx_requirements.lock" "$BUILD_ROOT/downloads/$OMLX_WHEEL"
# The classifier's direct dependencies are pinned by the same lock as the backend.
grep -E '^(loguru|numpy|onnxruntime|psutil|tokenizers)==' "$ROOT/backend/requirements.lock" > "$BUILD_ROOT/classifier-requirements.txt"
"$HELPER_PYTHON" -m pip install --no-cache-dir --only-binary :all: --target "$BUNDLE_ROOT/python/classifier-packages" \
  --constraint "$ROOT/backend/requirements.lock" --requirement "$BUILD_ROOT/classifier-requirements.txt"
PYTHONPATH="$BUNDLE_ROOT/python314t/backend-packages" "$PYTHON" -m pip check
PYTHONPATH="$BUNDLE_ROOT/python/omlx-packages" "$HELPER_PYTHON" -m pip check
PYTHONPATH="$BUNDLE_ROOT/python/classifier-packages" "$HELPER_PYTHON" -m pip check
build_git_runtime
fetch_agent_browser
fetch_safehouse
fetch_gws
build_ripgrep
# The licence text of every package the app bundles, beside the per-tool licences above.
install -m 0644 "$ROOT/THIRD-PARTY-NOTICES.md" "$BUNDLE_ROOT/licenses/THIRD-PARTY-NOTICES.md"
rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' "$ROOT/backend/" "$BUNDLE_ROOT/backend/"
# Inventory all staged native imports without forcing the GIL. Keep the backend
# import-policy test in sync with the serialization points in the allowlist below.
proof_root="$(mktemp -d /tmp/corsia-bundle-proof.XXXXXX)"
trap 'rm -rf "$proof_root"' EXIT
mkdir -p "$proof_root/workspace" "$proof_root/state"
CORSIA_WORKSPACE="$proof_root/workspace" CORSIA_STATE_DIR="$proof_root/state" \
XDG_CACHE_HOME="$proof_root/cache" HF_HOME="$proof_root/huggingface" HF_XET_CACHE="$proof_root/huggingface/xet" \
CORSIA_TEST_MODE=1 CORSIA_ANALYTICS_DISABLE=1 "$PYTHON" -I -B -v - \
  "$BUNDLE_ROOT/backend" "$BUNDLE_ROOT/python314t/backend-packages" 2>"$proof_root/import-verbose.log" <<'PY'
import importlib
import importlib.machinery
from pathlib import Path
import sys

backend, packages = map(Path, sys.argv[1:])
sys.path[:0] = [str(backend), str(packages)]
# Fail if the backend or its expected LiteLLM dependency does not import.
importlib.import_module("main")
assert "tokenizers" in sys.modules, "LiteLLM did not load tokenizers"
# This SciPy helper imports its private extension during its own initialization.
importlib.import_module("scipy.linalg._matfuncs_sqrtm")
failures = []
for path in sorted(packages.rglob("*.so")):
    relative = path.relative_to(packages)
    # This debugpy library is an ELF Linux attach helper, not a macOS extension.
    if relative.as_posix() == "debugpy/_vendored/pydevd/pydevd_attach_to_process/attach_linux_amd64.so":
        continue
    suffix = next((s for s in importlib.machinery.EXTENSION_SUFFIXES if relative.name.endswith(s)), ".so")
    name = ".".join((*relative.parts[:-1], relative.name[:-len(suffix)]))
    try:
        importlib.import_module(name)  # importlib also accepts numeric-leading mypyc names.
    except Exception as exc:
        failures.append(name)
        print(f"IMPORT_FAILURE {name}: {type(exc).__name__}: {exc}", flush=True)
if failures:
    sys.exit(f"native imports could not be assessed: {', '.join(failures)}")
print(f"backend import: GIL enabled={sys._is_gil_enabled()}")
PY
"$PYTHON" -I -B - "$proof_root/import-verbose.log" <<'PY'
from pathlib import Path
import re
import sys

# Update backend import-policy test whenever these serialization points change.
allowed = {
    "fastuuid.fastuuid",     # reviewed fastuuid source
    "_duckdb",               # infra/analytics_db.py: _connection_lock
    "lxml._elementpath",     # web fetch uses HTML_PARSE_LOCK; all ddgs searches use a GIL-on helper
    "lxml.builder",          # web fetch uses HTML_PARSE_LOCK; all ddgs searches use a GIL-on helper
    "lxml.etree",            # web fetch uses HTML_PARSE_LOCK; all ddgs searches use a GIL-on helper
    "lxml.html._difflib",    # web fetch uses HTML_PARSE_LOCK; all ddgs searches use a GIL-on helper
    "lxml.html.diff",        # web fetch uses HTML_PARSE_LOCK; all ddgs searches use a GIL-on helper
    "lxml.objectify",        # web fetch uses HTML_PARSE_LOCK; all ddgs searches use a GIL-on helper
    "lxml.sax",              # web fetch uses HTML_PARSE_LOCK; all ddgs searches use a GIL-on helper
}
text = Path(sys.argv[1]).read_text(errors="replace")
observed = set(re.findall(r"# loading module '([^']+)', which requires the GIL", text))
print("GIL-requiring modules:", ", ".join(sorted(observed)))
if observed != allowed:
    sys.exit(f"GIL import allowlist mismatch: unexpected={sorted(observed - allowed)}, missing={sorted(allowed - observed)}")
PY
# The published coordination models the System manifest declares. backend/infra/system_package.py
# finds them at docs/coordination-models beside backend/, so they sit there in Resources too.
mkdir -p "$BUNDLE_ROOT/docs"
rsync -a --delete "$ROOT/docs/coordination-models/" "$BUNDLE_ROOT/docs/coordination-models/"
(
  cd "$ROOT/frontend"
  npm ci
  CORSIA_APP_VERSION="$app_version" CORSIA_BUILD_OUTPUT="$BUNDLE_ROOT/frontend/dist" npm run build
)
install -m 0755 "$ROOT/desktop/scripts/corsia" "$BUNDLE_ROOT/bin/corsia"
install -m 0755 "$ROOT/desktop/scripts/corsia-service" "$BUNDLE_ROOT/bin/corsia-service"
install -m 0755 "$ROOT/desktop/scripts/omlx" "$BUNDLE_ROOT/bin/omlx"
# The lifecycle script and its parts, beside backend/, so scripts/corsia runs in
# app mode (corsia.d/app_mode.sh) and Update stages and swaps this app.
mkdir -p "$BUNDLE_ROOT/scripts"
install -m 0755 "$ROOT/scripts/corsia" "$BUNDLE_ROOT/scripts/corsia"
rsync -a --delete "$ROOT/scripts/corsia.d/" "$BUNDLE_ROOT/scripts/corsia.d/"
# Nothing may write bytecode into the signed bundle: an added __pycache__ breaks
# its seal. Compile every packaged source only after every resource is staged,
# using unchecked hashes so a later mtime change cannot make a cache stale.
# The staged-app proof below checks every source on the finished app.
helper_exclude="$("$PYTHON" -I -c 'import re, sys; print("^" + re.escape(sys.argv[1]) + "/python/")' "$BUNDLE_ROOT")"
"$PYTHON" -m compileall -q -f --invalidation-mode unchecked-hash -x "$helper_exclude" "$BUNDLE_ROOT"
"$HELPER_PYTHON" -m compileall -q -f --invalidation-mode unchecked-hash "$BUNDLE_ROOT/python" "$BUNDLE_ROOT/backend" "$BUNDLE_ROOT/scripts"

node "$ROOT/desktop/scripts/gen-shell-tokens.mjs"
node "$ROOT/desktop/scripts/gen-shell-logo.mjs"
node "$ROOT/desktop/scripts/gen-shell-update.mjs"
(
  cd "$ROOT/desktop/src-tauri"
  "$ROOT/frontend/node_modules/.bin/tauri" build --target aarch64-apple-darwin --bundles app --config "{\"version\":\"$app_version\",\"bundle\":{\"macOS\":{\"bundleVersion\":\"$macos_bundle_version\"}}}"
)
readonly APP="$ROOT/desktop/src-tauri/target/aarch64-apple-darwin/release/bundle/macos/CORSIA.app"
readonly DMG_DIR="$ROOT/desktop/src-tauri/target/aarch64-apple-darwin/release/bundle/dmg"
readonly DMG="$DMG_DIR/CORSIA-unsigned-aarch64.dmg"
[ -d "$APP" ] || fail "Tauri did not produce $APP"
# scripts/corsia.d/app_mode.sh runs Contents/MacOS/CORSIA to stage, swap and roll back an update.
[ -x "$APP/Contents/MacOS/CORSIA" ] || fail "$APP has no Contents/MacOS/CORSIA, so Update could never run"
cmp -s "$ROOT/THIRD-PARTY-NOTICES.md" "$APP/Contents/Resources/licenses/THIRD-PARTY-NOTICES.md" \
  || fail "$APP does not carry THIRD-PARTY-NOTICES.md in Resources/licenses"
# Every file the System manifest declares must resolve, byte for byte, from the finished app's own
# backend; a missing one is projected to no workspace and its readers find nothing.
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$APP/Contents/Resources/backend" "$PYTHON" -B -c '
import hashlib, json, sys
from infra.system_package import system_package_dir, system_resource_source
entries = json.loads((system_package_dir() / "MANIFEST.json").read_text())["files"]
bad = [e["path"] for e in entries if not system_resource_source(e["path"]).is_file()
       or hashlib.sha256(system_resource_source(e["path"]).read_bytes()).hexdigest() != e["sha256"]]
sys.exit("System sources missing or changed in the app: " + ", ".join(bad) if bad else 0)
' || fail "$APP does not carry every System manifest source"
"$ROOT/desktop/scripts/stamp-bundle-version.sh" "$APP/Contents/Info.plist" "$macos_short_version" "$app_version"
# SMAppService discovers this static, signed definition inside the app bundle.
# It intentionally contains no per-user environment; the launcher reads the
# service record and constructs its identity itself at every launch.
install -d "$APP/Contents/Library/LaunchAgents"
install -m 0644 "$ROOT/desktop/launchd/ai.corsia.service.plist" \
  "$APP/Contents/Library/LaunchAgents/ai.corsia.service.plist"
"$ROOT/desktop/scripts/check-bundle-launch-agent.sh" "$APP"
"$ROOT/desktop/scripts/test-bundled-python-immutability.sh" "$APP"
# Seal the finished source build so ServiceManagement can register its agent.
# This uses no certificate; release signing replaces the ad-hoc signature later.
"$ROOT/desktop/scripts/sign-macos-bundle.sh" - "$APP"
if ! "$skip_dmg"; then
  mkdir -p "$DMG_DIR"
  rm -f "$DMG"
  diskutil image create from --format UDZO --volumeName CORSIA "$APP" "$DMG"
fi
echo "Built resources at $BUNDLE_ROOT"
