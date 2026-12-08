<h1 align="center">C.O.R.S.I.A.</h1>

<h3 align="center">The AI platform designed to maximize your time.</h3>

<p align="center">
  Your agents aren't short on intelligence. They're short on context, and context engineering is a full-time job. CORSIA does that job for every agent you run, and measures the time they still take from you.
</p>

<p align="center">
  CORSIA is a free, open-source app that runs on your own computer. The agents run on the Claude or Codex subscription you already pay for, an API key, or a local model.
</p>

<p align="center">
  <a href="https://github.com/cebertowicz/corsia/releases/latest"><b>Download CORSIA for Mac</b></a> (Apple Silicon, macOS 15 or later): on the page that opens, download the file ending in <code>.dmg</code>. Or <a href="#getting-started">run it as a Linux server</a>.
</p>

<p align="center">
  <img alt="macOS, Linux server" src="https://img.shields.io/badge/platform-macOS_·_Linux_server-000000?logo=apple&logoColor=white">
  <img alt="Claude Code" src="https://img.shields.io/badge/Claude_Code-supported-D97757?logo=claude&logoColor=white">
  <img alt="Codex CLI" src="https://img.shields.io/badge/Codex_CLI-supported-10a37f">
  <img alt="Local models on Apple Silicon" src="https://img.shields.io/badge/local_models-Apple_Silicon-555555?logo=apple&logoColor=white">
  <br>
  <img alt="Self-hosted: plain files and SQLite" src="https://img.shields.io/badge/self--hosted-plain_files_+_SQLite-2ea44f?logo=sqlite&logoColor=white">
  <img alt="Built by its own agents" src="https://img.shields.io/badge/built_by-its_own_agents-7c3aed">
  <img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-blue">
</p>

[![The Activity screen in the desktop app: the person works down a ranked list of tasks one at a time, sending an email, drawing a box on a homepage headline and tagging an agent, whose reply shows in the document's comments, approving the design and picking a flight; then reads a reply on the Notifications tab and opens the Measurement screen on the Weeks view](docs/readme/hero.gif)](docs/readme/measurement-dashboard.png)

## The problem

Five minutes telling the AI what you want. The rest of the day babysitting it. It says done; you check; it isn't. It acts on last week's facts. You said no, and it did it again.

Add more agents and two more jobs grow with every one: organizing them, and supervising their work. Without help, both land on you.

## What CORSIA does

**Start with one agent, for any kind of work.** One agent on one piece of ongoing work is enough to begin: a household's paperwork, a client practice, a research project or a codebase. Add agents as the work grows.

Each agent works toward a goal you can measure, such as how much of your time a kind of work takes, bugs that reach users, or new users who quit during setup.

<table>
<tr><th width="50%">You set the direction</th><th width="50%">The agents run the loop</th></tr>
<tr>
<td valign="top">
<ul>
<li><b>Purpose:</b> what the work is for.</li>
<li><b>Priorities:</b> what comes first.</li>
<li><b>Decision rights:</b> what an agent decides without you.</li>
<li><b>Goals:</b> agents draft them, you approve.</li>
</ul>
</td>
<td valign="top">
<ul>
<li>Draft goals, and the KPIs that track them.</li>
<li>Instrument those KPIs themselves, from your product and tools. CORSIA already records what the work cost: your minutes, rework and money.</li>
<li>When a KPI lands on the wrong side of its line for the week, its agent is told and looks into it.</li>
<li>Then measure again.</li>
</ul>
</td>
</tr>
</table>

Three things then work together:

**The agents set themselves up.** Once you connect a model and describe your work, CORSIA, the assistant you talk to first, creates the projects and agents your work needs, writes their instructions and keeps them current, and connects your tools, such as email, calendar, files and GitHub. Setup explains which instruction files are yours to edit and which the agents maintain. Each agent keeps a written plan, so its work survives a closed chat, a restart or a switch to another model.

**Every result has one accountable agent, and a separate agent checks it.** In a workflow, a separate agent checks each result before it counts as done. As you add agents, they message each other and hand smaller tasks to helper agents, but one agent answers for each result. When two goals pull in different directions, such as shipping fast and shipping without bugs, separate agents hold each one and review each other's work.

![On the desktop, the person asks three agents to review a landing page; all three type their edits into the page at the same time, each with its own caret and name, while their suggestions arrive in the margin; the person accepts them and the comments end resolved. On a phone, a website-launch plan shows its steps and one task's time, tokens and cost](docs/readme/story-review.gif)

**You steer from one ranked list, and changes have to prove themselves.** The Activity screen lists what is waiting on you in one list, ranked by your agents against the priorities you set, each item with a one-line reason; it works on your Mac, and in your phone's browser once you connect it. The agents' working detail stays folded unless you open it. You and your agents can edit the same document, and each comment goes to the agent responsible for that part.

![On a phone, ask the agent what to focus on, see what goes into its next turn and open the priorities it follows. On the desktop, draw a box on a homepage headline, tag the Website agent in a comment, and it replies](docs/readme/story-image-comments.gif)

When you correct an agent, the lesson can be tried on some of its later tasks and compared with tasks done without it before it becomes part of the agent's permanent instructions. Agents can also install reviewed workflows and skills from a shared library.

The three parts depend on each other. Agents that set themselves up and keep their plans current give each result one accountable agent to measure; checks by separate agents make those numbers harder to game; and one ranked list keeps the work reviewable by you as you add agents.

[How it works](docs/how-it-works/README.md) · [What it measures](docs/measurement.md) · [How lessons are tested](docs/how-it-works/learning.md) · [All documentation](docs/README.md)

## Built by its own agents

CORSIA is built and maintained by agents running on CORSIA. They write the issues, pull requests and reviews, merge their own work after CI and a review by a separate agent pass, and prepare each release. They merged 1,069 pull requests in the 30 days to November 22, 2026. The count shows how much they ship, not how good it is ([how this is counted, and what the reviews catch](docs/readme-evidence.md)).

```mermaid
xychart-beta
    title "Merged pull requests per week"
    x-axis ["Aug 3", "Aug 10", "Aug 17", "Aug 24", "Aug 31", "Sep 7", "Sep 14", "Sep 21", "Sep 28*", "Oct 12", "Oct 19", "Oct 26", "Nov 2", "Nov 9", "Nov 16"]
    y-axis "Pull requests" 0 --> 450
    bar [31, 59, 29, 56, 96, 125, 135, 236, 405, 302, 290, 364, 287, 265, 134]
```

Weeks run Monday to Sunday, Pacific time. The September 28 week counts Monday to Friday only. From late October the count falls as the project's owner spent more of their time on other projects.

## Runs on the models you already have

Agents run on a Claude Code or Codex subscription, an API key billed by use, or a local model at no cost per use on a Mac with 32 GB of memory or more. Every model gets the same instructions, skills and tools. Changing an agent's model or account keeps its plan and documents, and when an account reaches its usage limit, the agent can move to another account you allow. CORSIA itself is free; model use is billed by whoever provides the model: your subscription's usage limits, your API bill, or nothing per use with a local model.

Several agents use far more of a subscription than one does, so start with one. For scale: over one week in November 2026, the install that builds CORSIA averaged about 22 agents at work in any given hour and used about 4.5 billion tokens a day, with a 97% cache hit rate. Each hour of agent work used 20% fewer tokens than in the same week a month earlier, and 12% fewer uncached tokens.

Every AI tool says it saves time. Why believe this one? Don't. Check. For every agent, CORSIA records the minutes you spent in the app on each finished result, the share of results accepted without being sent back, and what they cost, week over week. If those numbers don't move, you'll see that too.

It also records what every run was told, so questions like these get their answer from your own work, not a benchmark:

- A new model shipped. Is it cheaper per accepted result, or only per token?
- This skill loads on every turn. Is the work better, or just more expensive?
- Nothing changed on my side, and work stopped passing review. Was it the provider?
- I added a fourth agent. Did more get finished, or do I just have more to review?

![Close-ups from the Measurement screen: the key figures, daily cost per hour of delivered work with its 7-day average, and each model's share of spend, cost per task and first-try rate](docs/readme/measurement-highlights.png)

*Close-ups from the Measurement screen.*

## Getting started

1. [Download CORSIA](https://github.com/cebertowicz/corsia/releases/latest) (`CORSIA-<version>-aarch64.dmg`), open it and drag CORSIA to Applications.
2. Open CORSIA. Setup continues in the app: create a local account, then connect a model.
3. Already use Claude Code or Codex? During setup, or any time after, CORSIA can read what they know about you, their skills and their connected apps. It shows you what it found and keeps only what you agree to.

To run it from a source checkout, or as a server on Ubuntu 24.04+ or Debian 12+:

```bash
git clone --branch main https://github.com/cebertowicz/corsia.git ~/.corsia
cd ~/.corsia
bash scripts/install.sh
```

The installer opens CORSIA at `http://localhost:1956`. More in the [getting-started guide](docs/getting-started/README.md).

## Safety

Agents act as your own user account, with network access, so they can work without stopping to ask at every step. What limits a mistake:

- **Sandboxed by default.** Shell commands run inside an open-source sandbox (Agent Safehouse on a Mac, bubblewrap on Linux). Reaching outside it takes a short-lived lease that a reviewer model checks; as a model, it can miss things. Leases work on macOS; on Linux, agents stay inside the sandbox.
- **Keys out of commands' reach.** No agent command can open the key store directly. It isn't encrypted, so other programs running as you can read it.
- **Only the accounts you connect.** An agent reaches your email, calendar or other apps only after you sign in to connect them. Its instructions tell it to ask you before sending, publishing, deleting or paying on your behalf; that is an instruction, not a hard block.
- **Email is screened when a local model is ready.** A local model screens incoming email for injection and labels it, but the agent still sees the text; as a model, it can miss things. With no local model ready (always the case on Linux), email isn't screened and arrives with a notice saying so. Web pages, attachments and other content aren't screened. Isolated workers read untrusted files with no tools to act.
- **Your workspace stays on your machine,** in plain files and a SQLite database. What an agent sends to a model goes to the provider you chose; with a local model, model calls stay on your Mac. Everything that leaves your machine, item by item, and the **Local only** setting that keeps a chat or project on local models: [data and privacy](docs/security/data-and-privacy.md).

How each control works and every known limit: [security documentation](docs/security/README.md).

## Contributing

Read [`CONTRIBUTING.md`](CONTRIBUTING.md). Open pull requests to `dev` from feature branches.

## License

CORSIA is licensed under the [GNU Affero General Public License, version 3](LICENSE) (AGPL-3.0-only). Contributions are accepted under the [Contributor License Agreement](CLA.md). Parts bundled with the app keep their own licences.
