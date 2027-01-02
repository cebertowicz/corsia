# Network

What CORSIA listens on, who can reach it, how phones and other devices connect, and what agents can reach going out.

## What listens

| Listener | Address | Port | Who can use it | Source |
|---|---|---|---|---|
| CORSIA server (web app and API) | `127.0.0.1` in a local setup; all interfaces (`0.0.0.0`) in a server setup | 1956 by default for a source install; the desktop app uses 47895 or another free port | Anyone who can reach the address; API calls need a signed-in session or token, except the routes listed below | `backend/infra/bind_host.py`, `backend/infra/auth.py` |
| Local model server (oMLX), when CORSIA manages one | `127.0.0.1`, unless oMLX's own settings name another address | Its own port | Requests other than its health check need oMLX's own key. If oMLX was already set to answer model requests without a key, those requests, `/v1/models`, and its tool (`/v1/mcp`) and web search (`/v1/web`) routes need none; its status, loading or unloading a model, and its admin routes still do | `backend/llm/providers/omlx_supervisor_config.py` |
| Devices listener, off unless you turn it on | All interfaces | 47901, or the next free one up to 47910 | Signed-in person sessions only, from private network addresses unless you configure an outside address | `backend/infra/devices_listener.py` |
| Connected app sign-in callback | `127.0.0.1` | Chosen at sign-in | The sign-in flow that opened it | `backend/tools/mcp_oauth_listener.py` |
| Measurement intake (OpenTelemetry logs over HTTP) | `127.0.0.1` | 47921, or the next free one up to 47930; `CORSIA_OTLP_PORT` sets one port | Programs on this computer that send a measure key (a key that lets an outside tool send measurements for one agent); anything else is refused before the body is read | `backend/infra/otlp_listener.py`, `backend/infra/otlp_receiver.py` |

**Local or server.** `corsia setup local` binds to `127.0.0.1`, so only programs on the same machine can connect. `corsia setup server` binds to all interfaces, so any device that can reach the machine can reach the sign-in page. The installer chooses local. The desktop app always binds to `127.0.0.1`.

**An install with no machine setup file** (`~/.corsia/config.json`) binds to all interfaces. This takes an install started with `CORSIA_WORKSPACE` set; otherwise `corsia` runs first-time setup and writes the file. `corsia setup local` refuses when the file is missing, and `corsia start` doesn't write one. To get the file, unset `CORSIA_WORKSPACE` and run `~/.corsia/scripts/corsia`; first-time setup asks for the workspace and the setup choice. A setup file with no bind choice is rewritten once with the all-interface bind it already had, and `corsia setup local` changes that. An inconsistent file fails closed and names the fix. If you run from source and aren't sure, check with the command below.

**Routes that take no session or token.** Checked in code at this commit:

| Who can call it | Routes |
|---|---|
| Anyone who can reach the server | `/api/health`, `/api/version`, `/api/auth/status`, `/api/auth/login`, `/api/upload/limits`, `/api/models` (the model list, with account ids and usage, and how busy your local models are), `/api/models/{id}/profile`, `/api/devices/outside-address`, `/api/devices/identity` (signs a caller's challenge to prove this server's certificate key), and the web app's own files |
| Anyone, with a check of its own | Webhooks (`/webhooks/…`): the sender's signature. Device pairing (`/api/devices/pair/…`): only while you have pairing open, with its pairing code. Sign-in callbacks: a matching sign-in you started. The Claude Code tool bridge (`/api/cc/_tool-bridge/{id}`), which lists and runs agent tools: a direct loopback connection plus the token CORSIA issues for that session (`backend/api/cc_attach.py`) |
| Only programs on this machine, through a direct loopback connection | First-run setup routes, which close once an account exists. Also, at any time: whether an update or restart is running (`/api/system/operation-active`), stopping the local model servers CORSIA manages (`/api/system/stop-local-model`), and the corrections classifier's status and download (`/api/setup/classifier…`) |

**Loopback is not a trust boundary for agents.** Agent shells run on the same machine, so they can reach CORSIA's local port (1956 by default for a source install; for the desktop app see [Desktop app](../how-it-works/desktop-app.md#data-and-code)). They have no token, so every other route refuses them. The machine-only routes above don't need one: an agent shell can call them, including stopping CORSIA's local model servers (`backend/api/setup.py`, `backend/api/system.py`, `backend/infra/local_connection.py`).

## Other devices and remote access

| Way | What it does | What to know |
|---|---|---|
| A private tailnet (for example, for a source install on the default port: `tailscale serve --bg http://127.0.0.1:1956`) | Gives your devices an HTTPS address that reaches the local server | Only devices on your tailnet can reach it. Agents can walk you through it (`backend/prompts/system/v1/skills/conductor-bootstrap/references/remote-access.md`); CORSIA doesn't check how your tailnet is configured |
| **Devices** pairing | A separate TLS listener with a certificate CORSIA generates (`backend/infra/devices_identity.py`); it announces itself on the local network | Only signed-in person sessions; only private addresses unless you set an outside address; managed only from the main computer |
| A server setup on a network you don't control | Anyone on that network can reach the sign-in page | Sign-in is password only, with growing delays after failures and no second factor. Don't do this |

## Outbound

Outbound network access is **not limited**. Agent shells, the `web_fetch` tool, the shared browser and connected apps can connect to any address: the internet, your local network (printers, routers, other machines' admin pages) and services on the same machine. Nothing inspects or filters what is sent. There are two exceptions. `web_fetch` refuses the few ports CORSIA keeps for its shared browser (`backend/host_access/browser_ports.py`), on any address. The shared browser refuses addresses that could lead to CORSIA itself ([The shared browser](connected-apps.md#the-shared-browser)).

On Linux the sandbox has no network namespace, so the same is true there.

**Certificate authorities.** On a Mac, CORSIA checks some servers' certificates against Mozilla's list of authorities, which ships with CORSIA, plus any you add to `/etc/ssl/certs`. Among them are mail and calendar hosts other than Google and Microsoft, its update check, the skill library, and the Git servers it fetches from itself (`backend/infra/https_context.py`). It doesn't read your keychain or `/etc/ssl/cert.pem` for these. Git is the exception: if you chose a certificate list or the keychain in Git's own settings, that still applies. On Linux, the same connections use the list your distribution maintains.

To add an authority of your own on a Mac, such as the one that signs your company's mail server, you need an administrator account and the authority's certificate in PEM format, in a file whose name ends in `.pem`. Run both commands in Terminal, with your file in place of `~/Downloads/company-ca.pem`. The first copies the certificate into the folder; until you run the second, CORSIA doesn't find it:

```bash
sudo /usr/bin/install -m 644 ~/Downloads/company-ca.pem /etc/ssl/certs/
sudo /usr/bin/openssl certhash /etc/ssl/certs
```

Some connections use neither that folder nor a Linux distribution's list. Those to Google and Microsoft accounts, and CORSIA's check of an API provider you add, trust only the list that ships with CORSIA, unless you [name another](../reference/configuration.md) in `SSL_CERT_FILE` or `SSL_CERT_DIR`. Commands agents run on Google Docs, Sheets, Drive and Calendar use the shipped list even then (`backend/tools/gws_run.py`). When the desktop app downloads an update of itself, macOS checks the certificate instead. If your network uses its own authority, that authority must also be trusted in your Mac's keychain, or the update can't download.

CORSIA itself can hold one connection open to a measurement relay, only if one was set up through its API. Measurements for one agent come in over that connection, and it opens no port (`backend/infra/relay_client.py`). See [Data and privacy](data-and-privacy.md) for what it sends.

This is the main reason an agent that has been tricked is dangerous: anything it can read, it can send. See [Untrusted content](untrusted-content.md) and [Known limits](limits.md).

## Check it yourself

On macOS, in Terminal (run for this page):

```bash
netstat -an -p tcp | grep LISTEN
```

Look for your port: 1956 for a source install, or the desktop app's port otherwise ([Desktop app](../how-it-works/desktop-app.md#data-and-code)). For port 1956, `127.0.0.1.1956` means only this machine can connect; `*.1956` means every interface. A `*.47901` line means the Devices listener is on.

```bash
curl -s http://127.0.0.1:1956/api/health
```

Answers `{"status":"ok"}` without sign-in, and nothing else.
