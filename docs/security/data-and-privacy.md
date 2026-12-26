# Data and privacy

What leaves your machine, to whom and when; what **Local only** does and doesn't do; telemetry; what's stored on disk; and how to remove everything.

## What leaves your machine

CORSIA runs on your computer. Data leaves it in the cases below. "Agent's choice" means an agent decides at run time, and outbound access is not limited ([Network](network.md)).

| Destination | What is sent | When | How to stop it |
|---|---|---|---|
| Cloud model providers you connect (API providers, and the Claude Code and Codex command-line tools, which call their vendors) | Each turn's input: instructions and context files, the chat, tool results (credentials masked, see [Secrets](secrets.md)), and the contents of files and pages the agent read | Every turn on a cloud model | Use local models; turn on **Local only** (below); turn a provider off in **Settings → Providers** |
| A local model server on this machine | The same, but it stays on the machine | Every turn on a local model | — |
| Web search: Brave with your key, otherwise a keyless search library that queries public search engines | The search text | When an agent searches | Don't give agents a reason to search; there is no setting that removes the tool |
| Any website | Whatever the agent puts in the request | Agent's choice, through the `web_fetch` tool, the shared browser or the shell | Not limited |
| Your email, calendar and file providers (Google, including Docs, Sheets and Drive; Microsoft; mail hosts) | Reads, drafts and changes; sends that passed the send gate; and file shares and calendar changes that email guests, made through `google_workspace` without the send gate ([Connected apps](connected-apps.md#sending-email-and-invites)) | When an agent uses those tools | Disconnect the account |
| Apple Messages on this computer | Texts that passed the send gate, sent by the Messages app to their recipients | When an agent sends a text | Switch CORSIA off under Full Disk Access and Automation in **System Settings → Privacy & Security** |
| Connected apps you add | What the agent passes to the tool | When an agent calls the tool | Remove the app |
| GitHub, if you connect it | Pull requests, comments, pushes | When an agent uses it | Disconnect it |
| GitHub, for a lesson an agent proposes for its whole project or the workspace | An issue in the project's registered repository: the lesson reworded as a general rule, and why it belongs there | When the project's lead agent names a backlog label in its notes, GitHub reports the repository as private, the chat isn't set to **Local only**, its project isn't set to **Local models only**, and the chat has never been moved out of such a project. Choosing a local model for the chat doesn't stop it (`backend/core/placement_proposal.py`) | Turn on **Local only** (below), or disconnect GitHub |
| GitHub, for update checks | An anonymous request: `git fetch` of your branch's upstream for a source install; the release manifest for the desktop app | While the app is open, at most once every five minutes | No setting at this commit |
| GitHub, for LiteLLM's model price list | An anonymous download of LiteLLM's public price list, made by the server after it starts | Each time the server starts | Set `LITELLM_LOCAL_MODEL_COST_MAP=true` in the server's environment; the server then uses the price list bundled with LiteLLM |
| GitHub, for the skill library index | An anonymous download of the public index | Daily, and when an agent searches or installs | No setting at this commit |
| GitHub, for the corrections classifier | A one-time download of the pinned classifier files, checked against hashes in the source | First run, and when a new version is pinned | Don't install the classifier |
| models.dev | An anonymous download of a public model catalog | When CORSIA discovers models on an OpenAI-compatible endpoint you added | Set `CORSIA_MODEL_CATALOG_URL` to empty |
| Download hosts for setup | Anonymous downloads of pinned runtimes, command-line tools and local models | When you set them up | Don't set them up |
| A measurement relay, only if one was set up through CORSIA's API; none is built in and no screen offers one | The connection's public key with a signature, and for each batch received, a receipt with the number of records refused. Measurements come in over it; none of yours go out | While connected | Remove the connection (`DELETE /api/relay/connection`) |

**Not sent:**

- **Product analytics.** The server records product events in a local database on your machine (`backend/infra/product_events.py`). The web app includes an analytics library that sends nothing unless both an analytics key and an analytics host are set when the app is built (`frontend/src/lib/product_events.ts`); neither is set by this repository's build and release scripts. `CORSIA_ANALYTICS_DISABLE=1` turns off the local recording too.
- **Live System bulletins.** The code can fetch signed notices from this repository, but only with signing keys shipped in the release. At this commit none ship, so the feed is off (`backend/infra/bulletins.py`).
- **Crash reports.** None are collected.
- **Usage sharing.** **Settings** has a Usage sharing switch, on by default unless this computer's region is in the EU or EEA, and only you can change it. At this commit nothing reads it to upload anything (`backend/infra/settings.py`).

## Local only

**Local only** (a chat setting) and **Local models only** (the same control for a whole project) decide which models may run and hold messages bound for cloud models. Local models only also closes the project's files, shared documents and chats to other agents. It doesn't stop traffic from tools.

| | |
|---|---|
| Where | One chat, in its model settings; or a whole project, where the setting is called **Local models only** |
| Who can change it | Only you, from a signed-in session (`backend/api/thread_mutations.py`); a leased command is a [separate case](host-access.md#approval-modes) |
| What it allows | Models whose every endpoint is a loopback address on this machine, and models on a server you marked **Trusted device** in its provider settings (the mark is yours to set; it isn't checked). An External endpoint counts as local only with that mark, even if it runs on your machine (`backend/llm/locality.py`) |
| Inherited by | Every worker the chat starts, and their workers |
| Messages to other chats | A message from a Local only chat to a chat on a cloud model is held until you approve its exact text in the app; declining delivers nothing (`backend/infra/local_only.py`): CORSIA code |
| Other agents (whole project) | Every other agent's shell and file tools are fenced out of the project and its repositories, and no lease opens it. The exception is the CORSIA agent while its own chat is Local only. On macOS, local connected apps are fenced out of the project too. On Linux, local connected apps [don't start](connected-apps.md#local-and-remote-connected-apps). Its shared documents and chats are closed to the same agents ([Agent sandbox](agent-sandbox.md#projects)) |
| Reviewer | The lease reviewer must also be a model the chat may use |
| Lessons for the whole project or workspace | Not posted to GitHub as an issue, also after the chat is moved out of a **Local models only** project; the agent is told why and keeps the lesson (`backend/core/placement_answer.py`): CORSIA code |

Local only does **not** stop the chat's agent from using the web, email, connected apps, GitHub or the shell's network access. Content those tools send goes where they send it. A Local only chat on a local model with no network-facing tools sends nothing, but nothing in CORSIA enforces that combination.

## What's stored, and where

| What | Where | Encrypted |
|---|---|---|
| Chats, plans, settings, the audit trail | A SQLite database in CORSIA's state folder | No |
| Keys and sign-in tokens | `keys/values.json` in the state folder ([Secrets](secrets.md)) | No |
| Logs | `logs/` in the state folder | No |
| The shared browser profile (cookies, logins of sites agents use) | The state folder | No |
| Claude Code and Codex sign-ins | `runtime/vendor-accounts/` in the state folder ([Secrets](secrets.md#where-keys-live)) | No |
| Your context files, skills, documents, each chat's working files, email attachments agents saved | The workspace folder (default `~/corsia`) | No |

The state folder is `~/Library/Application Support/CORSIA/state` for the desktop app on macOS, `~/Library/Application Support/CORSIA/source-state` for a source install on macOS, and `$XDG_STATE_HOME/corsia/state` on Linux (`~/.local/state/corsia/state` when `XDG_STATE_HOME` isn't set). `CORSIA_STATE_DIR` overrides it on every platform (`backend/infra/platform_paths.py`).

**At rest:** CORSIA adds no encryption of its own. Turn on FileVault (macOS) or disk encryption (Linux) to protect the disk when the machine is off or locked. While you are signed in, anything running as your user can read these files.

**Retention:** chats that are not persistent agents become dormant after 14 idle days, archived after 30 more. CORSIA never deletes a chat's messages because of its age, archived or not. Deleting a chat from the sidebar deletes its messages. A chat you archive yourself leaves the sidebar, and the app can't list, restore or delete it. Each tool result, short or long, is replaced by a note of its size after 30 days once a checkpoint covers it. What agents recorded about a correction is erased with its chat, or 30 days after the file of the document it was made on is gone. Source: `backend/core/thread_lifecycle.py`, `backend/core/correction_erase.py`. Lease and review records are kept; see [Audit](audit.md).

## Removing everything

1. Stop CORSIA: `corsia stop`. For a source install with the background service, also run `corsia service uninstall` (the desktop app refuses this command; it manages its own service).
2. Delete the state folder: the path above for your platform, or `CORSIA_STATE_DIR` if you set it.
3. Delete the workspace folder (default `~/corsia`).
4. Delete the checkout (`~/.corsia`) or the app.
5. If you set up an agents' GitHub account, delete its folder (default `~/.config/corsia-gh-agent`), which holds a live token, and revoke that account's GitHub CLI access in its GitHub settings.
6. Optional: remove local models from the model folder your local model server reports in its settings; uninstall Agent Safehouse and `agent-browser` if nothing else uses them.
7. Revoke CORSIA's access in your Google or Microsoft account settings, and for any connected app you signed in to, revoke CORSIA's access in that service's own settings.
8. If you gave CORSIA Full Disk Access for Messages, switch it off in **System Settings → Privacy & Security → Full Disk Access**.

Data you sent to cloud model providers and other services is held under their policies. Deleting CORSIA doesn't remove it.

## Check it yourself

From a terminal on the machine (run for this page at the commit named in the [overview](README.md)):

```bash
grep -n "^PUBLIC_KEYS" backend/infra/bulletins.py   # PUBLIC_KEYS: tuple[str, ...] = (): no notice keys, feed off
grep -n "^PUBLIC_POSTHOG_HOST=" frontend/.env.example   # empty: the template has no analytics host
grep -rn "PUBLIC_POSTHOG" .github desktop scripts      # no output: release and build scripts set no analytics key
```

The web app sends analytics only when both an analytics key and host are set at build time.
