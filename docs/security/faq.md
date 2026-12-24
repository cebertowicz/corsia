# Security FAQ

Short answers to the hard questions. Each links to the page with the detail and the source.

## Blast radius

**1. If an agent goes wrong, what's the worst it can do to my machine?**
Without a lease: read and change its own project and the workspace's shared files (the CORSIA agent is fenced less ([Agent sandbox](agent-sandbox.md#projects))); read a few tool-settings folders; use your loaded SSH keys and, on macOS, your GitHub CLI login if it is kept in a file; and send anything it can read to any address on the internet or your local network. It can't read the rest of your home folder, or write outside the workspace apart from temporary folders, `~/.ssh/known_hosts` and some developer-tool caches. With a lease, a command can reach most of your home folder, checked only by a reviewer model. See [Agent sandbox](agent-sandbox.md) and [Host access](host-access.md).

**2. Can an agent delete my home folder? My git history? My other projects?**
- Home folder: not without a lease. Writes to your home folder are refused by the OS, apart from `~/.ssh/known_hosts` and some developer-tool caches ([Agent sandbox](agent-sandbox.md#whats-allowed)), and `rm -rf ~` is refused by CORSIA code. Under a lease, the action reviewer, a model, is told to block needless destruction; nothing else stops it.
- Other projects: a project agent can't, from its shell or with its file tools (the CORSIA agent is fenced less ([Agent sandbox](agent-sandbox.md#projects))); on macOS a lease opens an ordinary project to leased shell commands and file-tool calls, but not one set to Local models only, and not to another AI agent's command-line tool started under the lease.
- Git history: local history of repositories in the workspace, yes, except the main checkout of a registered repository whose base is protected, which is read-only. The workspace's own history is closed to agents' shells and file tools; they reach it only through the workspace history and commit tools. Remote history: an agent using your SSH keys or GitHub login can force-push wherever you can, unless the remote protects the branch.

**3. Can an agent in one project read another project?**
Not its files without a lease, and not its chats. Its shell is fenced out of other projects' folders and repositories by the OS sandbox and its file tools by CORSIA code, and neither can read the workspace's Git history; the tools that read chats and shared documents are held to the same projects by CORSIA code. The fence doesn't cover everything in the workspace. On macOS a lease opens an ordinary project to leased commands and file-tool calls (question 2). The CORSIA agent is fenced only from projects set to Local models only, and from none while its own chat is Local only. Keep work that must stay apart in separate installs. See [Agent sandbox](agent-sandbox.md#projects).

**4. Agents run as my user. Isn't that the same as no sandbox?**
No. The OS sandbox refuses reads of most of your home folder and writes outside the workspace, apart from a few named exceptions such as temporary folders, whatever the command. But it isn't a separate user or a container: a flaw in the sandbox exposes what your user can reach, and anything agents can read they can send out. See [Agent sandbox](agent-sandbox.md).

**5. What happens if the sandbox fails to start, or isn't installed?**
Shell commands don't run. On macOS a missing or too-old Agent Safehouse gives "Nothing ran"; on Linux the shell refuses without bubblewrap. File tools keep working inside the workspace, because their check is CORSIA code. See [Agent sandbox](agent-sandbox.md).

**6. Why not a container or VM? When should I use one anyway?**
CORSIA has no container or VM mode: agents work on your real files with your own tools, and the sandbox narrows that rather than replacing it. Run CORSIA inside a VM or under a separate user account yourself when the machine holds data you can't afford to expose, or when agents will handle content from strangers.

**7. Can an agent escape the sandbox? What's your evidence? Has it been tested by anyone outside the project?**
We know of no escape. The evidence is the repository's tests and the probes each page lists under "Check it yourself", run for these pages on macOS. Nobody outside the project has tested it.

**8. What are the Safehouse and bubblewrap trust roots, and who maintains them?**
On macOS: [Agent Safehouse](https://github.com/eugene1g/agent-safehouse), an independent open-source project, which generates profiles for Apple's `sandbox-exec`. Apple marks `sandbox-exec` deprecated, but the kernel still enforces it. On Linux: [bubblewrap](https://github.com/containers/bubblewrap), maintained by the containers project, over Linux namespaces. CORSIA trusts both and the OS kernel beneath them.

## Secrets

**9. Can an agent read my API keys, SSH keys, cookies, Keychain, `.env` files?**
- Your Claude Code and Codex sign-ins: not directly, even with a lease. CORSIA keeps them in its protected state folder ([Secrets](secrets.md#where-keys-live)).
- Keys in CORSIA's key store: not directly, even with a lease. A leased command can leave something behind that runs later outside the sandbox and can read them; only the reviewers stand in the way ([Host access](host-access.md#what-no-lease-opens)).
- The agents' GitHub account token, if you set that account up: yes. It is outside the key store and agent shells can read it, so they can use `gh` and `git` as that account ([Secrets](secrets.md#where-keys-live)).
- SSH private keys, Keychains, your browsers' cookies: not without a lease, and a lease reviewer is told to block reading keychain and auth files. It can **use** keys loaded in your SSH agent.
- The shared browser's cookies: same as CORSIA's key store.
- `.env` files: yes, if they are in the workspace. Values the masker recognizes are hidden from the model, but commands can still use them.

See [Secrets](secrets.md).

**10. A key is in a file in my project. What happens?**
Any agent can read the file. The model usually sees `[REDACTED]` in place of a value the masker recognizes, but commands can use the real value and send it anywhere. Move keys CORSIA uses into **Settings → Credentials**. See [Secrets](secrets.md#a-key-in-a-file-in-your-project).

**11. Can a model see a credential at all? What does masking cover and miss?**
Yes, sometimes. Masking covers credential-named values, authorization headers, URL passwords, private key blocks and common key shapes. It misses values with no telling name or shape, transformed output, what you paste into chat, and files read by an isolated worker on Claude Code. See [Secrets](secrets.md#masking-what-a-model-sees).

**12. Where are provider keys stored, and are they encrypted?**
In one file in CORSIA's state folder, readable only by your user and closed to every agent route. It is not encrypted. See [Secrets](secrets.md).

## Data

**13. What leaves my machine, exactly? What goes to the model provider?**
On a cloud model, each turn sends the instructions, the chat and every tool result, including the contents of files and pages the agent read. Other traffic goes to services you connect, websites agents visit, and a few anonymous downloads from GitHub. See [Data and privacy](data-and-privacy.md#what-leaves-your-machine).

**14. Does Local only mean nothing leaves?**
No. Local only means a chat may run only on models served from this machine, or from a server you marked as a trusted device, and its messages to chats on cloud models wait for your approval. Its agent can still use the web, email, connected apps, GitHub and the network, and agents in other projects can still read the chats of a project set to Local models only. See [Data and privacy](data-and-privacy.md#local-only).

**15. Do you collect telemetry? Can I turn it off? Does anything phone home?**
The builds this repository publishes send no product analytics, and no crash reports are collected. The web app can send analytics only if it is built with an analytics key and host, which none of this repository's build and release scripts set. The **Usage sharing** setting uploads nothing at this commit. CORSIA does make anonymous requests to GitHub for update checks, a model price list and the skill library index. See [Data and privacy](data-and-privacy.md#what-leaves-your-machine) for each and how to stop it.

**16. Is my data encrypted at rest?**
Not by CORSIA. Use FileVault or Linux disk encryption. See [Data and privacy](data-and-privacy.md#whats-stored-and-where).

**17. How do I remove everything?**
Stop CORSIA; delete the state folder, the workspace, the checkout or app, and the agents' GitHub account folder if you set that account up; then revoke CORSIA's access in your Google or Microsoft account and that account's GitHub CLI access in GitHub, and switch CORSIA off under Full Disk Access if you turned it on for Messages. See [Data and privacy](data-and-privacy.md#removing-everything).

## Prompt injection

**18. A web page or email tells my agent to upload my files. What stops it?**
Not much, if the files are in the workspace. Web pages and text messages aren't screened; email is screened and labelled, but the agent still sees the text. Outbound network access isn't limited, so an agent that follows the instruction can upload anything it can read. Files outside the workspace need a lease, but **the reviewers won't reliably stop this**: they default to allow, assume the applicant is your own agent on a task you gave it, and can't check that you gave it. They are instructed to block a short list: secret exposure, changes to access controls, needless destruction, and commands plainly outside the approved purpose. A tricked agent that asks to read your ordinary personal files with a plausible reason will usually be allowed. What remains is you reading each lease request. See [Untrusted content](untrusted-content.md) and [Host access](host-access.md).

**19. Can an agent send data to any website?**
Yes. Outbound access is not limited. See [Network](network.md#outbound).

**20. How good is the email screen? What's the false negative rate?**
Unknown. No rate is published, and it depends on your local model. You can measure it on your own model with the synthetic set in the repository. See [Untrusted content](untrusted-content.md#what-is-screened).

**21. Can I trust a skill from the library? What does your review actually check?**
Every file is checked against the hash in the library's index, so you get what the library currently publishes. The library's own items follow its `main` branch, so whoever can push there decides what the next install gets; items from other repositories are pinned to a commit. No review checklist is published, and outside contributions aren't open yet. A skill can tell an agent to do anything that agent can already do. Agents can use the items the library records as written by CORSIA at any time; items anyone else shared stay off until you agree to use community improvements. See [Supply chain](supply-chain.md#shared-skills-and-setups).

## The reviewer

**22. Isn't a model reviewing a model circular?**
Partly, yes. The reviewer is a separate call that sees only the request, not the chat that may have misled the agent. That keeps the chat out, but not injected text: an agent that was misled can repeat that text in its application or commands. The reviewer is told to treat their content as quoted data, not instructions. And it is a model, by default the agent's own, and it is told to let the work proceed; question 18 has what it assumes and blocks. It is **not** a defense against a tricked agent asking for your ordinary personal files. The hard floor and the sandbox are CORSIA code and the OS; the review is not. See [Host access](host-access.md#what-the-reviewers-are-told-to-block-and-what-they-arent).

**23. What happens when the reviewer is down or wrong? How often does it block good work or pass bad work?**
Down: an application is blocked, and a command under an active lease is denied. Wrong: nothing catches it except you. No measurement of wrong approvals or wrong blocks is published; [Host access](host-access.md#how-often-it-says-yes-and-no) gives how often it said yes and no in one week.

**24. Can an agent approve its own access, or talk the reviewer into it?**
Not through CORSIA's API: approval needs a signed-in person session, or the reviewer's own allow when **Auto-approve** is on, and only a person session can change that setting there. A leased command cannot directly open the state database. An agent can also try to talk the reviewer into approval, and the reviewer is built to say yes to a plausible purpose (question 18). It can also miss what it is told to block, so it is **not** a defense against a tricked agent asking for ordinary personal files with a good story. See [Host access](host-access.md).

**25. What does automatic approval change, and what's the safe default?**
The setting is **Auto-approve**, under **Settings → System → Host access review**. With it on, an application the reviewer allows becomes active at once; the model's verdict is the only approval. With it off, every allowed application waits for you. Off is the safe setting. See [Host access](host-access.md#approval-modes).

## Exposure

**26. Is it safe to run on a server, on a shared machine, or on a network I don't control?**
- A server you alone use, reached over a private tailnet: reasonable.
- A shared machine: no. Anyone signed in to your user account can read everything CORSIA stores, and accounts on one install aren't separated.
- Listening on a network you don't control: no. Sign-in is password only, with no second factor.

See [Network](network.md) and [Accounts and access](accounts-and-access.md).

**27. Can someone on my network reach it? What about my phone?**
With the local setup, no: it listens only on this machine. A server setup, or an old install with no setup recorded, listens on every interface behind sign-in. Phones connect through a private tailnet, or through Devices pairing, which you turn on. See [Network](network.md).

**28. Is this multi-user? Can two people share an install?**
No. More than one account can exist, but their agents run as the same user in the same workspace and can read each other's files and chats. One install per person. See [Accounts and access](accounts-and-access.md#more-than-one-account).

**29. How do I report a vulnerability?**
Privately, through GitHub's [private report form](https://github.com/cebertowicz/corsia/security/advisories/new), never in a public issue. [`SECURITY.md`](../../SECURITY.md) says what to include.

**30. Has this had a security audit?**
No. Nobody outside the project has audited or tested it.

## Compliance

**31. Is it suitable for regulated data (HIPAA, SOC 2)?**
CORSIA makes no compliance claim: no HIPAA, SOC 2 or other certification, attestation or agreement. It sends chat content to the model providers you choose, stores data unencrypted, and keeps an audit trail that isn't tamper-evident. Whether you may put regulated data through it depends on your obligations and your providers' terms; it isn't designed for it.
