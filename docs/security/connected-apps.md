# Connected apps

What CORSIA can do in the accounts and tools you connect: connected apps, Google, Microsoft and other mail hosts, Messages, GitHub, sending, and the shared browser.

**In short:** a connected account lets agents read and change what its sign-in allows, inside the projects you give it. CORSIA's mail, calendar and Messages tools send only the chat's saved draft, unchanged, but they don't wait for you: an agent can send its own draft without asking. The `google_workspace` tool can share a file or email a calendar event's guests without asking. Most other actions in a connected account don't wait for you either. A local connected app (a program CORSIA starts on your computer) runs as your own program with wide access to your home folder.

## Local and remote connected apps

A **connected app** (an MCP server) gives agents extra tools. You add it in **Settings → Connected apps**, either as a program CORSIA starts on your computer or as a web address.

| Kind | How it runs | What it can reach |
|---|---|---|
| Local (a command CORSIA starts) | Inside a macOS sandbox profile that allows by default, in its own working and cache folder (`backend/tools/mcp_local_transport.py`, `backend/tools/safehouse_launch.py`) | Your home folder, **including** the places the agent shell can't read (Documents, `~/.ssh`, cloud credential folders). Refused: CORSIA's state folder (database, key store, the shared browser profile), the folders CORSIA keeps backups and an earlier install's files in (`~/CORSIA backups`, `~/backups/corsia`, `source-state`, `adopted`, `earlier-app-folder` and `state.discarded` in `~/Library/Application Support/CORSIA`, and the state folder early versions used before that one), CORSIA's private files and the sandbox's own files. A folder that holds one of these, such as your own `~/backups`, can be read and filled, but the app can't move or delete that folder itself, or put a link in its place. CORSIA's built-in Google Workspace tool runs under the same refusals. Network: not limited |
| Remote (a web address) | CORSIA connects to it; nothing runs on your computer | Only what agents send it in tool calls, plus its own service |

Treat a local connected app like any program you install: it can do what you can, apart from the refusals above. Add only ones you trust. Its keys come from the key store and are passed in its environment when CORSIA starts it ([Secrets](secrets.md)).

On Linux, CORSIA starts local connected apps and Google Workspace only through Agent Safehouse, which is macOS only, so they refuse to start.

**Results from any connected app reach the agent unscreened.** See [Untrusted content](untrusted-content.md).

### Who can use a connected app

| Setting | Effect |
|---|---|
| **All projects** | Every agent in every project, and outside projects |
| **Selected** | Only agents in the projects you pick (and outside projects, if you include them) |

A delegated worker never gets an app its parent can't use. An agent can propose a new app, but it stays **awaiting approval** until you approve it in Settings; an unapproved proposal expires after 7 days (`backend/connections/app_reach.py`). Only a signed-in person can approve an app or change its reach; an agent's attempt is refused and recorded (`backend/api/connected_apps.py`, `connected_app_access.py`). That check is on the API; a leased command is a [separate case](host-access.md#approval-modes).

## Google

Signing in to Google asks for these permissions (`backend/connections/google/oauth.py`):

| | Using CORSIA's published sign-in app | Using your own Google Cloud app |
|---|---|---|
| Gmail (required) | `gmail.modify`: read, compose, send, label and move mail to the trash; not permanent deletion | Same, plus `gmail.send` |
| Calendar (required) | `calendar`: read and change all your calendars | Same |
| Drive and Docs (optional; you can decline them and still connect) | `drive`, `documents`: read and change all your files and documents | Same, plus `spreadsheets` |

The sign-in grants more than CORSIA's tools use. Labelling, trashing and calendar changes don't go through the send gate.

### Docs, Sheets, Drive and Calendar

The `google_workspace` tool runs one command of Google's Workspace CLI (`gws`) on a connected account (`backend/tools/google_workspace.py`). CORSIA previews each command without the sign-in, checks the one request it would make, then runs it with the account's access token handed only to that `gws` process ([Secrets](secrets.md#where-keys-live)). The check, in CORSIA code (`backend/tools/gws_check.py`):

- refuses mail (that goes through the email tools) except archiving messages or marking them read: a Gmail `messages.modify` or `batchModify` that only removes the `INBOX` or `UNREAD` label
- refuses sign-in commands, any address outside Google's APIs, emptying the trash, and any delete that can't be put back
- turns a Drive delete into a move to the trash, and saves a calendar event before a change that would remove it
- reads and writes local files only inside the workspace

It doesn't ask you first. An agent can create, edit and share files, change calendar events, including ones that email their guests, and archive mail or mark it read. Edits appear as yours. On Linux the tool refuses to run, because `gws` starts only under the macOS sandbox.

## Microsoft

Signing in to Microsoft grants `Mail.ReadWrite`, `Mail.Send`, `Calendars.ReadWrite`, `Files.ReadWrite`, `User.Read` and `offline_access` (stay signed in). Agents can read and search mail, read and list OneDrive files, and **upload** files to OneDrive without asking you first.

## Other mail hosts

iCloud, Yahoo and similar hosts connect with an app password you create at the host. It is stored in the key store and grants whatever the host gives app passwords, usually full mail access. If the host's certificate comes from your own authority, a Mac has to be told to trust it: see [Certificate authorities](network.md#outbound).

## Messages

On a Mac, agents can read, search and send your texts (iMessage and SMS) through the Messages app (`backend/tools/messages_tools.py`, `messages_send.py`).

- The CORSIA agent adds Messages to **Settings → Connected apps**; it stays off until you press **Enable** there, and reaches only the projects you choose, like any app.
- Reading needs **Full Disk Access** for CORSIA (**System Settings → Privacy & Security → Full Disk Access**). That grant is for the whole app: once it is on, local connected apps and leased commands can also read every file macOS protects, such as Mail, Messages and Photos ([Host access](host-access.md#what-no-lease-opens)).
- Sending needs macOS's permission for CORSIA to control Messages (**Automation → Messages**), and goes through the send gate below.
- Texts reach the agent unscreened ([Untrusted content](untrusted-content.md)).

To stop it, switch CORSIA off under Full Disk Access and Automation.

## GitHub

You can give agents their own GitHub account, separate from yours. Its GitHub CLI login sits in its own folder, which agent shells can read. CORSIA checks that it isn't the GitHub CLI login of yours on this computer; when this computer has no such login to compare, CORSIA can't make that check, so the agent tells you which login your agents now act as and signs it out if you say it's yours. Once the account is ready, agent shells' `git push` and `gh` run as that account, and your own GitHub CLI login is hidden from them (`backend/connections/github_agent.py`, [Agent sandbox](agent-sandbox.md)). Without one, agent shells use your SSH agent and, on macOS, your GitHub CLI login if it is kept in a file; a script approved to use GitHub, by you or, with Auto-approve on, by the reviewer model alone, uses that login wherever it is kept ([Limits](limits.md)).

## Sending email and invites

CORSIA's email, invite and text-message tools send only the chat's open draft, exactly as it was saved. The send is refused by CORSIA code, not a model, unless both of these hold (`backend/tools/action_gate.py`):

1. The draft is this chat's own open draft, not already sent or discarded.
2. Its text is exactly what the draft tool saved, and the call names that saved version.

An email is also refused when the draft isn't tied to one of your email accounts, when its From line doesn't match that account, and, for a reply, when a newer message arrived in that conversation or from that sender. When the agent sends, "newer" means at or after the moment the draft was saved, and a refusal tells the agent to save a new draft (`backend/tools/google_email.py`, `backend/tools/mail_guard_runtime.py`). When you press Send now, it means at or after the later of that moment and the moment the draft view last showed you the conversation. The draft view shows only that conversation, so a message from the same sender in another conversation that arrived between those two moments is neither shown to you nor refused. A newer message is answered to you only, asking you to review it again, while an account or From refusal also tells the agent the send failed and why (`backend/tools/email_send_approved.py`, `backend/api/email_drafts.py`).

**What it doesn't check:** whether you asked for the send. An agent can send its own saved draft without you writing in the chat, including in a turn started by arriving mail or a schedule. The agent is told to send only when you want it sent, but that is an instruction, not a check. Limiting sends from turns started by outside content is tracked in [issue 3335](https://github.com/cebertowicz/corsia/issues/3335).

**What it doesn't cover:**

- Connected apps you add (a Slack or Gmail connected app sends without this gate)
- The `google_workspace` tool: sharing a file, or a calendar change that emails its guests
- The shared browser, if it is signed in to your mail
- Agent shells, which can reach any web service ([Network](network.md))
- Other changes in connected accounts: deleting or labelling mail, changing calendar events you own, uploading files

## The shared browser

Agents can drive a headless Chrome. Each CORSIA account has one saved browser profile, shared by all of that account's agents (`backend/host_access/browser_launch.py`).

- If you sign in to a site in it, every agent of yours can use that sign-in.
- The profile, which holds its cookies, is in the hard floor: no agent shell can read it directly, leased or not ([the indirect route](host-access.md#what-no-lease-opens)).
- Pages it visits are not screened.
- It doesn't open an address that could lead to this CORSIA when you or an agent enters one: any address on a port this CORSIA uses, this computer's own Tailscale addresses, and the **Outside address** saved under **Let other devices connect** in **Settings → System**. Another name for this computer on your private network, such as a Tailscale name, is refused only if it is that **Outside address**. On a Mac, CORSIA also starts the browser with these addresses turned off, so links to them normally don't open either; on Linux, only an entered address is checked. Another CORSIA on other ports, such as one you run for testing, still opens (`backend/host_access/browser_own_address.py`).
- It identifies as an ordinary Chrome browser to sites.
- In this browser, CORSIA doesn't fill in a [saved login](../reference/glossary.md) for, or a saved item (another secret you saved, such as an API key) on, a page at `localhost` on the ports CORSIA uses, or at the **Outside address** saved under **Let other devices connect** in **Settings → System** (`backend/infra/own_sites.py`).
- Some things stop CORSIA from filling in your saved logins and saved items for an agent in this browser. After the agent attaches a file to a page, and sometimes after an attempt that failed, your saved logins and saved items aren't filled in for that agent on any site until its browser is closed. On Linux, agents can run their own scripts in this browser until CORSIA starts to fill in a saved login or saved item there, and a script stops those fills too, on the site it ran on or on every site. On a Mac, agents normally can't run scripts in it. CORSIA also doesn't fill in saved logins or saved items on a page that is linked to another open window, such as a sign-in window the site opened (`backend/host_access/browser_fill_marks.py`, `backend/host_access/browser_login_ready.py`). You may be asked to approve a fill before CORSIA finds one of these. For a saved login, you get a task to sign in yourself; for a saved item, the refusal gives you no task, and the chat shows that it wasn't filled in. An agent normally can't close its browser while a task for you is open in it. On Linux, and sometimes on a Mac, closing it also ends the sign-ins made in it.

Sign out of anything agents shouldn't use, or don't sign in from the shared browser.

## Check it yourself

- **Settings → Connected apps** lists each app, its reach and any awaiting approval.
- For Google, [myaccount.google.com/permissions](https://myaccount.google.com/permissions) lists what you granted; remove CORSIA there to revoke it.
- For Microsoft, [myapps.microsoft.com](https://myapps.microsoft.com) (work or school) or [account.live.com/consent/Manage](https://account.live.com/consent/Manage) (personal) does the same.
