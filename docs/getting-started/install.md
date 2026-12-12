# Install CORSIA

How to put CORSIA on your Mac, and what to know before you start.

## Download

On a Mac with Apple Silicon, download `CORSIA-<version>-aarch64.dmg` from the [latest release](https://github.com/cebertowicz/corsia/releases/latest), open it, copy CORSIA to Applications and open it. The app walks you through setup: an account, then one working model, then the rest in chat. [Your first project](first-project.md) says what to expect. To verify the download before you open it, see [Supply chain](../security/supply-chain.md#check-it-yourself).

## Know before you start

- **A Mac with Apple Silicon (M1 or later) and macOS 15 or later**, or a Linux server running Ubuntu 24.04 or later or Debian 12 or later, on x86_64 or arm64. Agent Safehouse, which sandboxes agent shell commands on a Mac, is built on macOS `sandbox-exec`. Linux has no local model and runs protected commands with bubblewrap; see [Install on Linux](install-from-source.md#install-on-linux).
- **Macs with less than 32 GB of memory need a cloud model provider for agent work.** Connect Claude Code, Codex or an API provider. The corrections classifier still runs locally.
- **Corrections are recorded once the local corrections classifier is installed.** Setup starts that download in the background and never waits for it. Corrections you make before it finishes are recorded once it is installed.
- **Agents run as your own user account, with unrestricted network access.** Read [Security](../security/README.md) first.
- **Keep the workspace out of Documents, Desktop, Downloads and iCloud Drive.** CORSIA's sandbox refuses those folders, and macOS privacy prompts can keep interrupting background agents there. The default, `~/corsia`, avoids both; agents still reach files there through a reviewed request (see [Security](../security/README.md)).
- **Agents use a lot of tokens.** Watch usage as you add agents, and set spending limits on any API key.

To run CORSIA from a source checkout, or as a server on Linux, see [Install from source](install-from-source.md).

Checked against the code at `0c56132e6`.
