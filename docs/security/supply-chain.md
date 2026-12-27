# Supply chain

Where CORSIA's code and its dependencies come from, what is pinned or signed, how updates arrive, and what agents can install.

**In short:** dependencies are pinned to exact versions but not to hashes. The release workflow builds an unsigned desktop app, and signing is a separate step run by hand, so the repository doesn't show whether a given download is signed. Updates pull the branch you installed from, without signature checks, and run only when you start them or turn on automatic updates. Shared skills are checked file by file against the library's index; the library's own items follow its `main` branch, and items from other repositories are pinned to a commit.

## Dependencies

| | How it's pinned | Source |
|---|---|---|
| Python packages | Exact versions in `backend/requirements.lock`; **no hashes**, so a replaced file on the package index wouldn't be caught. One package, `litellm`, comes from a fixed Git commit. The packages the oMLX local model server needs have their own list of exact versions, also without hashes, used by the desktop app build and the source install; four (`mlx-lm`, `mlx-embeddings`, `mlx-vlm`, `mlx-audio`) come from Git commits fixed in the oMLX wheel | `backend/requirements.lock`, `backend/llm/omlx_requirements.lock` |
| Web app packages | `frontend/package-lock.json`, with integrity hashes. CI uses `npm ci`; the updater uses `npm install --no-save`, which follows the lock file but, unlike `npm ci`, doesn't refuse when it and `package.json` disagree | `scripts/corsia.d/runtime.sh` |
| Desktop app build | `npm ci`. The app's own copies of Python 3.14.11 and 3.11.18, oMLX, Git 2.53.1 (built from kernel.org's source), agent-browser 0.31.2 and Agent Safehouse 0.11.1 are downloaded at build time and each checked against a fixed SHA-256. Four packages (`duckdb`, `fastuuid`, `pycrdt`, `zstandard`) have no free-threaded wheel and are compiled from source. A stable release always compiles them. A build of the `dev` branch may reuse the copies an earlier `dev` build compiled for the same pins, build scripts and compiler; these come from the repository's GitHub Actions cache and have no separate checksum, so a replaced copy wouldn't be caught. A workflow run on `dev` or `main` could save one; a pull request's own run couldn't | `desktop/scripts/build-macos-bundle.sh` |
| Shared browser (source install) | `agent-browser@0.31` from npm, installed globally by the installer. CORSIA runs it only if it is the 0.31.2 release whose digests it pins | `scripts/install.sh`, `backend/host_access/browser_executables.py` |
| Sandbox (macOS, source install) | Agent Safehouse from Homebrew; CORSIA refuses to run shells with a version older than 0.11.1 | `scripts/install.sh`, `backend/tools/shell_guard.py` |
| Linux runtimes | Downloaded by CORSIA (at install time) and checked against fixed checksums | `backend/tools/managed_runtime.py` |
| Google Workspace CLI | `gws` 0.22.5 from the maker's GitHub release, checked against a fixed SHA-256: bundled in the Mac app at build time, installed by `scripts/install.sh` on a Mac source checkout and on Linux, fetched when a source install starts without it, never downloaded when the tool runs | `backend/tools/gws_release.py` (version and Mac digest, shared with the bundle script), `backend/tools/managed_runtime.py` |
| ripgrep (agents' file and knowledge searches) | The Mac app builds ripgrep 16.0.0 from its published source, checked against a fixed SHA-256, with every dependency fixed by checksum in the source's own lock file. The server starts that copy by full path, never an `rg` on the `PATH`. A source install, on a Mac or on Linux, uses the `rg` on the `PATH` if there is one, whatever its version, and otherwise searches in Python | `desktop/scripts/build-macos-bundle.sh`, `backend/tools/ripgrep_program.py` |
| Homebrew (macOS, if missing) | Homebrew's own installer from its `HEAD` | `scripts/install.sh` |

The lock files don't name everything in the Mac app. `desktop/scripts/shipped-components.json` lists the rest: the programs the app ships or downloads for itself, and the packages and libraries inside them and inside Python packages with compiled code. It gives where each version is set, and where to look up advisories if a lookup is known to work. The contents come from a scan of one built app, and for the two Pythons of the archives the build unpacks, for the version text, build paths and function names that libraries, crates and packages leave behind, so an entry can be missing parts that leave little or nothing. It also names the parts whose version the scan couldn't read, and the compiled packages where it found nothing.

No automated dependency-update service (Dependabot or Renovate) is configured.

**Checking for known vulnerabilities** is manual: `scripts/security-audit.sh` runs `pip-audit` on CORSIA's Python environment and other Python environments it finds (pipx, Homebrew), runs `npm audit fix --omit=dev` on the web app (this **changes** `frontend/` packages), lists outdated Homebrew packages, and writes a dated report to the state folder's `security` folder, deleting reports older than 30 days. An audit that couldn't run, for example with no network, counts as an error, and the app shows a notice until a run finds nothing and has no errors, or you dismiss it. `pip-audit` needs installing into CORSIA's environment first. Nothing runs it on a schedule or in CI.

## The desktop app and releases

- The release workflow (`.github/workflows/release-macos.yml`) builds an **unsigned** app. Signing and notarization happen in a separate script run by hand (`desktop/scripts/sign-macos-bundle.sh`).
- Nothing in the repository records whether a published download (such as the GitHub pre-release named `dev-channel`) was signed and notarized before upload. Check a download yourself before trusting it (below), or build from source.
- Release tags `v0.1.0` to `v0.4.2`, other than the `-dev` tags, are annotated tags with no signature (`git verify-tag` answers "no signature found"). The `v0.4.1-dev.*` tags are lightweight: they name a commit and carry no signature of their own. Commits merged through GitHub's website carry GitHub's own signature; other commits aren't signed (checked for this page).

## Updates

Updates run when you start one, or at a time you choose if you turn on automatic updates (off by default; `backend/infra/settings.py`). What an update checks depends on how you installed CORSIA.

**Source install** (`scripts/corsia.d/runtime.sh`):

1. Runs `git pull --ff-only` on the branch the checkout tracks, from the GitHub repository it was cloned from. It refuses if the branch has diverged. It checks no signatures.
2. Runs `pip install -r backend/requirements.lock` and `npm install` as above.
3. Rebuilds and restarts.

Anyone who can push to the branch you track can change what a source install runs on its next update.

**Desktop app** (`desktop/src-tauri/src/update_stage.rs`): the app reads the release manifest from GitHub and downloads the archive it names. Before replacing the installed app, it:

1. Checks the archive's minisign signature against the updater public key built into the app (`desktop/src-tauri/tauri.conf.json`).
2. Refuses a version that isn't newer than the installed one, or that doesn't match the manifest.
3. Verifies the new app's code signature, refuses one with no Developer ID, and requires the same signing identifier, Team ID and designated requirement as the installed app.

Changing what the desktop app runs on its next update takes both the updater signing key and the Developer ID signing identity.

## Shared skills and setups

The skill library is a separate public repository. Agents can use the items the library's index records as written by CORSIA at any time; items anyone else shared stay off until you agree to use community improvements in your profile (`backend/tools/skill_library.py`, `backend/library/items.py`). CORSIA downloads the public index at startup and daily, and no setting stops that (`backend/library/producer.py`). For the items an agent can use:

- Agents can search it and install a skill into their own chat without asking you. A project's conductor can also install one for every agent in the project.
- The library's own items are read from its `main` branch, and each file is checked against the SHA-256 recorded in the library's index, which is read from `main` too. The check catches a file that doesn't match the index, not a change by someone who can push to the library. Items the index lists from other repositories are pinned to a Git commit (`backend/library/items.py`, `backend/library/index.py`).
- Agents are told of newer versions, but CORSIA never updates an installed copy on its own.
- Contributions from outside the project aren't open yet, and no review checklist for library items is published.

A skill is instructions, and its bundle can include scripts. An installed skill can tell an agent to do anything that agent can already do.

**System bulletins**, notices that tell agents about changes to CORSIA's own instructions, are fetched only if signed by a release key. No keys ship yet, so the live feed is off (`backend/infra/bulletins.py`).

## What agents can install

| | In the agent shell | Under a host-access lease |
|---|---|---|
| Packages into a project's own environment in the workspace (`pip install` into a venv, `npm install` in a project folder) | Yes, with per-chat package caches | Yes |
| Global installs (`brew install`, `npm install -g`, `/usr/local`) | No: those folders aren't writable (checked for this page) | Yes, if the reviewers allow it ([Host access](host-access.md)) |
| A connected app | Only by proposing one, which waits for your approval ([Connected apps](connected-apps.md)) | Same |

Package installs inside the workspace run the package's own install scripts with the agent's access, and the network isn't limited ([Network](network.md)).

## Check it yourself

In your CORSIA checkout:

```bash
grep -c "hash=sha256" backend/requirements.lock
```

`0` means the Python lock has no hashes (checked for this page).

In your CORSIA checkout (`~/.corsia` for an install from source):

```bash
git verify-tag v0.4.2
```

`error: no signature found` means the tag carries no signature of any kind (checked for this page). For a tag that `git cat-file -t` reports as `commit` rather than `tag`, there is no tag object to sign; this command then checks nothing.

On macOS, for a downloaded desktop app:

```bash
spctl --assess --type execute --verbose /Applications/CORSIA.app
```

`accepted` with `source=Notarized Developer ID` means the app is signed and notarized; `rejected` means macOS doesn't accept it (checked for this page on an installed app). Use the path where you put the app.
