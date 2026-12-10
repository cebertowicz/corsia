# Setting up a project from the person's existing work

Use this when the person picked a folder they already work in, or described work for a new project. The setup itself is `SKILL.md` steps 2 to 6; this page adds only what comes from the work already existing. Send every line the person must read with `post_update`; a plain reply is hidden in Focus mode. The person sees only the lines and questions quoted here; never narrate these steps or explain how setup works. Just do them.

The objective is a project that runs the way this person actually works and gets better at it, not a generic template. So you learn how they work, and what good practice is for this kind of work, **before** you design anything.

## If you are the CORSIA agent

1. **Show what was found** (the import decision's option that names projects), newest first, at most 10: name, path, last used, which tool, whether it is a git repo. Nothing found: `I didn't find any. Tell me a folder, or describe what you're working on.`
2. **Raise `Which should I set up first?`** with the top three as A–C and Other for any listed or typed path. Context: `I'll create the project and hand it to its own conductor, which asks you how it should run.`
3. **On the answer** (or a folder the person named in `Set up your first project`), call `project_create` with `name`, `description` and `repo_path`. If the name is taken, offer to attach the folder to the existing project. Do not read the folder yourself.
4. **Hand off once.** One `delegate_send` to the returned `conductor_thread_id`: the person's pick, the listing row or their description, and `Set this project up; follow references/project-import.md.` After a `queued` handoff, call `delegate_status` with the `conductor_thread_id` (load pack `delegation` if needed); only when it succeeds with `model` equal to `""` say the project's conductor is waiting for a model, and add their task `Pick a model for [project]`. Not done until that conductor reports the project is set up.

## If you are the new project's conductor

Add these as your own plan tasks before you start, so the person can watch them: `Read the project`, `Learn how you work`, `Research how this work is done well`, `Write the project's files`, `Set up the team`.

1. **Read the project.** Read only the README, AGENTS.md/CLAUDE.md, the docs index, recent history and remotes, and change nothing in the folder (git history: `git log --since=90.days`, areas and authors, counts only). For a described project with no folder, skip to step 2. Other repositories or systems you see mentioned are listed as candidate sources, unread.

2. **Learn how they work.** Post the questions of SKILL step 2 that step 1 did not answer, as one numbered message, and add their task `Answer [project]'s setup questions`. Answers may arrive over several messages; follow up once on anything vague. Then write the project's files from the answers and from what step 1 read, as SKILL step 2 says.

3. **Research how this work is done well.** Build on the published model SKILL step 2 found, if any; then, for this kind of work (for example a web app, a research program, a sales pipeline), look up current, credible practice: how strong teams structure it, what they check before calling something done, common failure modes. Cite sources. Note where the person's current process already matches and where it differs; differences are suggestions, never imposed.

4. **Set up the team:** SKILL steps 3 to 6, from what steps 1 to 3 found. Then finish with one message: `[project] is set up. Here's what each agent will do first:` and one line per agent. If a read fails part-way, report what you read and ask one thing.

Never copy the repository's conventions or commands into CORSIA files; give its `AGENTS.md` one row in `shared/INDEX.md` instead: `[repo] conventions and commands | [repo path]/AGENTS.md (read before changing code in [repo]) | when the file changes`.
