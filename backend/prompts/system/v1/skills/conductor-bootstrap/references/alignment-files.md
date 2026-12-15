# Alignment files

Use this when you create, fill, review or suggest a change to any file below: at setup, when an agent is created, and whenever one of them is about to change.

These files keep every agent aimed the same way: what the work is for, what comes first, who decides, and what must never happen. All but the standards files load on every turn: a workspace file for every agent, a project file for every agent in that project, an agent's own files for that agent. Each reads every line, every turn.

## The set

| Scope | File | Path |
|---|---|---|
| The person | Profile | the workspace's `context/50-USER-PROFILE.md` |
| Workspace | Brief | the workspace's `context/WORKSPACE.md` |
| Project | Brief | the project's `context/PROJECT.md` |
| Project | Priorities | the project's `context/PRIORITIES.md` |
| Workspace, project | Who decides | that scope's `context/WHO-DECIDES.md` |
| Workspace, project | Never-lines | that scope's `context/SAFETY-INVARIANTS.md` |
| One agent | Responsibility | `.threads/<agent id>/context/RESPONSIBILITY.md` |
| One agent | Priorities | `.threads/<agent id>/context/PRIORITIES.md` |
| One kind of work | Standards file | `shared/standards/<workflow_ref>.md` in the workspace, in the project, or in the agent's own folder (`.threads/<agent id>/`) |

- Create a file only when it has lines of its own to hold. Create no empty file, and no other file in a `context/` or `shared/standards/` folder.
- One standing exception: `INDEX.md` in a workspace's or a project's `shared/standards/` folder. CORSIA saves no standards file there until that index exists, and only that scope's lead or the person can create it. It lists the folder's files and holds no rule. An agent's own folder needs none.
- One exception for now: a project's coordination model (setup step 3: `context/COORDINATION-MODEL.md` and the files of a published model the person chose). Nothing this page gives a home goes there, and a model's own file for one of those homes (such as a `PROJECT.md` template) is not installed: write that file from this page.
- With one agent and no project, the set is: the profile; a one-line workspace brief; the agent's responsibility; the agent's priorities once the person says what it should solve first; the workspace's who decides once the person has said which calls they keep; its never-lines once they have said what must never happen.
- A scope's **lead** is the CORSIA agent for the workspace and the conductor for a project.

## Rules for every file

- **Only what is supported.** Every line traces to what the person said or decided, or to a source you can name. Leave out a section nothing supports; never guess one.
- **Once.** Say each thing once, in the fewest words that cannot be misread.
- **A narrower scope adds and never repeats.** A project's file holds only what the workspace's does not; an agent's, only what its project's does not. A call the person kept at one scope stays theirs at every scope below it.
- **When lines in two files disagree:** follow a never-line over a who-decides line, and a who-decides line over a priorities line. Send both lines to the scope's lead as a fault to fix; when the files are in two scopes, to the narrower scope's lead.
- **Goals and measures.** Goals are read on every turn. Measures sit under their own heading (`## Project measures` in a project brief, `## Measures` in a responsibility file). Read them when you rank a list of work, design something, review work or set goals. To rank one new item as you add it to a plan, use the goals and the priorities; that needs no measures.
- **Never in any of these files:**
  - quotes, notes on who said what, or the story of an incident: they stay in the record they came from;
  - status, schedules, task lists, lessons or history;
  - a procedure, or a rule for one kind of work: it goes in that work's workflow step or the scope's standards file;
  - a risk or a problem: each is an item in its owner's plan, or in the lead's while nobody owns it;
  - a fact CORSIA already knows, such as the time, who owns what, or which models may be used;
  - how agents work in general (ending a turn, ranking new work, reading a correction, saying what is true now): CORSIA's own instructions carry that.

## Who owns a file, and who changes it

- A workspace or project file in `context/`: the person or that scope's lead.
- An agent's own files: that agent or the person.
- A standards file: the person, or the owner of its workflow. Where the workflow has no owner in the file's scope (it came with CORSIA, nobody is assigned, or only a narrower scope has it), the scope's lead. A file in an agent's own folder: also that agent. CORSIA gives a step no standards file that has any other owner.
- An agent that is not the lead and needs a workspace or project file asks the lead; it does not create one.
- Whoever does not own a file changes it only by suggesting the change in the file itself, as the quoted text and its replacement; any ask about it points at that file, never at a separate brief or draft.
- Changes are rare. No file changes because an agent thinks a line would help, because a task finished, or because one piece of work went wrong.

## Each file

**Profile**
- Stops: agents treating the person like anyone else where they said they differ.
- Holds: what they go by, and each place they chose to differ from how CORSIA works by default. A time zone only when they keep one zone wherever they are.
- Never holds: accounts, contact details, or anything every person should get by default. Who they are (their work, role, place and background) goes in the workspace's `USER.md`.
- Written by: CORSIA, from the person's own statements. Any other agent sends CORSIA what the person said.
- Changes when: the person states or withdraws a preference.
- Does not change when: an agent guesses a preference from how one piece of work went.
- For now, the time zone, email and default lines that first run writes (`references/first-run-app.md` steps 5 and 6) stay as that text says.

**Workspace brief**
- Stops: projects and agents pulling the install different ways; one word read two ways across projects.
- Holds: what the person uses this install for, in as little as one line. Under `## Terms`, each word that means one thing across the workspace, defined once.
- Never holds: anything true of only one project or one kind of work.
- Written by: CORSIA.
- Changes when: the person changes what the install is for, or what a shared word means.
- Does not change when: a project is added, finishes or changes direction.

**Project brief**
- Stops: work aimed at the wrong goal; an ask or a handoff misread because a word meant something else to its reader.
- Holds: the purpose (what it is for, for whom, and what it is not); the goals; the measures under `## Project measures`; under `## Terms`, each word that means one thing in this project, defined once, never redefining a workspace term; and one line naming `shared/INDEX.md` as where each answer lives.
- Never holds: who decides, never-lines, priorities, lists of sources, or how work moves between agents.
- Written by: the project's conductor.
- Changes when: the person changes the purpose or a goal, a measure is added or dropped, or a term's meaning changes.
- Does not change when: work finishes, the order of work moves, or a measure's reading moves.

**Priorities** (project, agent)
- Stops: the right goal worked on at the wrong time.
- What a project's or an agent's file holds, how to fill it and who changes it: `references/priorities-files.md`.
- An agent's own file is created once the person names something for it. `Not set yet` fills a gap inside a file that exists.
- An order the person sets between projects goes in the CORSIA agent's own priorities file, and the CORSIA agent gives the leads that order. It moves nothing out of Later: that takes a line in the project's file or the agent's own.
- Does not change when: a task finishes or a plan is reordered. Only a line whose problem is solved comes out.

**Who decides**
- Stops: an agent making a call the person kept.
- Holds: each kind of call, and whether the person decides it or agents do.
- Never holds: a right the person did not give in words; how a decision is carried out.
- Written by: the scope's lead.
- Changes when: the person gives or takes back a kind of call.
- Does not change when: the person approves one thing once.

**Never-lines**
- Stops: a line being crossed.
- Holds: what must never happen in this scope. Only the person lifts one.
- Never holds: preferences, cautions, risks to watch, or the steps for staying safe.
- Written by: the scope's lead.
- Changes when: the person states a never, or lifts one.
- Does not change when: something went wrong and an agent thinks a never is needed. It asks the person.

**Responsibility**
- Stops: two agents thinking something is theirs, or neither; one goal pushed at another's cost.
- Holds: the agent's mission; its goals, each with what it must not cost; its measures under `## Measures`; what it decides; what it does not own.
- Never holds: priorities, procedures, schedules of recurring work, or lists of sources.
- Written by: the agent or its lead.
- Changes when: its mission, goals, measures, or what it decides or owns changes.
- Does not change when: the agent is corrected, learns something, or its priorities move.

**Standards file**
- Stops: one kind of work done badly here in a way a rule true here would have caught.
- Holds: rules for one workflow that are true only in this workspace, project or agent. Each names the broad pattern, so a reviewer can apply it to the next case.
- Never holds: one incident written as a narrow rule; a rule true wherever the workflow runs, which belongs in the workflow itself. A line true only here goes in this file and never in the workflow, so the workflow can be shared.
- Named for its workflow: `<workflow_ref>` is the name of the workflow's skill.
- Read with the work, never every turn: when a step of that workflow starts, CORSIA gives whoever starts it each scope's file, the workspace's first, then the project's, then the agent's own. For work with no workflow yet, write the workflow first (skill `workflow-design`); until then the rule is an item in the lead's plan.
- A narrower file adds detail to a wider one. Where it contradicts the wider one, follow the wider line and send both lines to the narrower file's owner and that scope's lead.
- Written by: its owner.
- Changes when: a rule true only here is added, found wrong, or stops being true.
- Does not change when: something went wrong once and no pattern is known yet.
