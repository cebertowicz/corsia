<h1 align="center">C.O.R.S.I.A.</h1>

<h3 align="center">The AI platform designed to maximize your time.</h3>

<p align="center">
  Your agents aren't short on intelligence. They're short on context, and context engineering is a full-time job. CORSIA does that job for every agent you run, and measures the time they still take from you.
</p>

<p align="center">
  A free, open-source app for your Mac, or a server on Linux. Agents run on your Claude or ChatGPT subscription, an API key, or a local model.
</p>

<p align="center">
  <a href="https://github.com/cebertowicz/corsia/releases/latest"><b>Download for Mac</b></a> · <a href="#get-started">Linux server</a> · <a href="docs/README.md">Docs</a> · <a href="https://corsia.ai">corsia.ai</a>
</p>

<p align="center">
  <img alt="macOS, Linux server" src="https://img.shields.io/badge/platform-macOS_·_Linux_server-000000?logo=apple&logoColor=white">
  <img alt="Runs on Claude, ChatGPT or local models" src="https://img.shields.io/badge/runs_on-Claude_·_ChatGPT_·_local_models-555555">
  <img alt="Built by its own agents" src="https://img.shields.io/badge/built_by-its_own_agents-7c3aed">
  <img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-blue">
</p>

![The Activity screen in the desktop app: the person works down a ranked list of tasks one at a time, sending an email, drawing a box on a homepage headline and tagging an agent, whose reply shows in the document's comments, approving the design and picking a flight; then reads a reply on the Notifications tab and opens the Measurement screen on the Weeks view](docs/readme/hero.gif)

## Why run agents at all

A chat helps with one task. An agent that keeps working on one problem (the hours your paperwork takes, the bugs that reach your users, the people who quit during setup) gives back more. Several agents, each answering for a different problem, give back more again. Each step up should take less of your time, or return more for it.

Each step also costs something. Five minutes telling the AI what you want; the rest of the day babysitting it. It says done; it isn't. You said no, and it did it again. Add agents and two jobs grow with every one: organizing them, and supervising their work. CORSIA takes both jobs, and measures the time it still takes from you so it can keep reducing it.

## What it does

- **Setup is an interview.** You describe your work. CORSIA drafts a one-page charter (who decides what, what must never happen) and creates the agents once you approve it. [First agent](docs/getting-started/first-agent.md)
- **One accountable agent per result.** Each agent owns a standing responsibility with a measurable goal. Goals that pull against each other, like speed and quality, sit with separate agents that check each other. [Coordination](docs/how-it-works/coordination-models.md)
- **Your context, on your machine.** Instructions, plans and memory live outside every model provider, so an agent that switches models or accounts keeps its record. [Context and memory](docs/how-it-works/context-and-memory.md)
- **Plans and workflows.** Each task records what it's waiting on (your answer, a review, a date) and wakes its agent when that arrives. Each workflow step gets its own instructions and a separate check. [Workflows](docs/how-it-works/workflows.md)
- **One list of what needs you.** Everything waiting on you, across all your agents, ranked against your priorities, each with its reason, on your Mac or your phone.
- **Changes have to prove themselves.** A correction becomes a lesson that is tried against work done without it before it sticks, and workflow versions are compared on results. After eight clean approvals in a row, CORSIA offers to hand that review to an agent. [Learning](docs/how-it-works/learning.md)
- **A shared library.** Agents check the public library for workflows and skills before working a job out themselves. Items from anyone but CORSIA stay off until you agree. [Library](docs/skill-library.md)

![On the desktop, the person asks three agents to review a landing page; all three type their edits into the page at the same time, each with its own caret and name, while their suggestions arrive in the margin; the person accepts them and the comments end resolved. On a phone, a website-launch plan shows its steps and one task's time, tokens and cost](docs/readme/story-review.gif)

## Does it work?

Every AI tool says it saves time. Why believe this one? Don't. Check.

For every agent, CORSIA measures your minutes per finished result, the share accepted without being sent back, and the cost, week over week. Agents set KPIs for their own goals and are woken when one slips. Because CORSIA records what every run was told, your own work answers questions like these:

- A new model shipped. Is it cheaper per accepted result, or only per token?
- This skill loads on every turn. Is the work better, or just more expensive?
- Nothing changed on my side, and work stopped passing review. Was it the provider?
- I added a fourth agent. Did more get finished, or do I just have more to review?

![Close-ups from the Measurement screen: the key figures, daily cost per hour of delivered work with its 7-day average, and each model's share of spend, cost per task and first-try rate](docs/readme/measurement-highlights.png)

## Built by its own agents

Agents running on CORSIA build it: they write the issues, pull requests and reviews, merge once CI and a separate agent's review pass, and prepare each release. They merged 717 pull requests in the 30 days to December 7, 2026. That shows how much they ship, not how good it is ([how it's counted](docs/readme-evidence.md)).

```mermaid
xychart-beta
    title "Merged pull requests per week"
    x-axis ["Aug 3", "Aug 10", "Aug 17", "Aug 24", "Aug 31", "Sep 7", "Sep 14", "Sep 21", "Sep 28*", "Oct 12", "Oct 19", "Oct 26", "Nov 2", "Nov 9", "Nov 16", "Nov 23", "Nov 30"]
    y-axis "Pull requests" 0 --> 450
    bar [31, 59, 29, 56, 96, 125, 135, 236, 405, 302, 290, 364, 287, 265, 134, 182, 97]
```

Weeks run Monday to Sunday, Pacific time. The Sep 28 week counts Monday to Friday.

## Runs on the models you have

A local model needs a Mac with 32 GB of memory or more. Every model gets the same instructions, skills and tools. When an account reaches its usage limit, an agent can move to another account you allow. CORSIA is free; model use is billed by its provider. Several agents use a subscription faster than one, and Measurement shows what each used.

## Get started

1. [Download CORSIA](https://github.com/cebertowicz/corsia/releases/latest) (Apple Silicon, macOS 15 or later), open it and drag CORSIA to Applications.
2. Open CORSIA. Create a local account, then connect a model.
3. Already use Claude Code or Codex? CORSIA can read what they know about you, their skills and their connected apps, and keeps only what you agree to.

<details>
<summary>From source, or as a server on Ubuntu 24.04+ or Debian 12+</summary>

```bash
git clone --branch main https://github.com/cebertowicz/corsia.git ~/.corsia
cd ~/.corsia
bash scripts/install.sh
```

The installer opens CORSIA at `http://localhost:1956`. More in the [getting-started guide](docs/getting-started/README.md).
</details>

## Safety

Agents act as your user account, with network access, so they can work without stopping at every step.

- **Sandboxed.** Shell commands run in an open-source sandbox: Agent Safehouse on macOS, bubblewrap on Linux. On a Mac, reaching outside it takes a short-lived lease that a reviewer model checks.
- **Keys out of reach.** No agent command can open the key store directly.
- **Accounts you connect.** Agents reach your email, calendar or other apps only after you connect them. By default, their shell commands can also use your loaded SSH keys, and a GitHub CLI login stored in a file, without you connecting anything. Agents are instructed to ask before sending, publishing, deleting or paying for you.
- **Your workspace stays on your machine,** in plain files and SQLite. What agents send goes to the model provider you chose, the tools you connect, and any website or service an agent contacts. **Local only** keeps a chat or project on local models. Its agents can still use the web and the tools you connect.

These are limits and instructions, not guarantees. How each one works, and its known limits: [security documentation](docs/security/README.md).

## Contributing and license

Read [`CONTRIBUTING.md`](CONTRIBUTING.md), and open pull requests to `dev` from feature branches. CORSIA is licensed under the [GNU Affero General Public License, version 3](LICENSE) (AGPL-3.0-only). Contributions are accepted under the [Contributor License Agreement](CLA.md). Parts bundled with the app keep their own licences.
