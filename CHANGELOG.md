# Changelog

Shipped behavior, releases newest first. When a later entry changes an earlier
design, the later entry describes the current behavior.

## Unreleased

_Changes merged since the last release. Some or all of them may still be separate files in the repository's `changelog.d/` folder; they join this list when a release is made. To add one, see Pull requests in `CONTRIBUTING.md`._

## v0.5.9 — A fix for an agent's browser command that could wait without finishing on some pages

Released 2027-01-02.

### Highlights

- Fixed a wait that could keep an agent's browser command from finishing on some pages.

### The shared browser

- Fixed a wait that could keep an agent's browser command from finishing on some pages.

## v0.5.8 — Stop that works while a chat is starting, and Activity that keeps updating after a review closes

Released 2027-01-01.

### Highlights

- Stopping a chat just as it starts now keeps its message from being sent.
- Activity keeps updating when a review closes while another document from the same chat is open.

### Chat

- Stopping a chat just as it starts now keeps its message from being sent to Claude Code, Codex or the model. Before, pressing Stop could be missed, and the message could still go out after the chat was stopped. (Checked by tests; an installed app and a real provider were not tried.)

### Activity

- Activity keeps working when a review closes while another document from the same chat is open. Before, switching projects with that review open, or approving the last review in the list, could stop Activity from updating until you left it and came back (thanks @dealcoach).

## v0.5.7 — Messages kept when a starting chat reaches its plan limit, files kept when a pull request merges, and tool output you can open in the chat

Released 2026-12-30.

### Highlights

- A message sent to a chat that reaches its plan limit while it is still starting is no longer lost. It goes back in the queue and runs once the limit lifts.
- A document you have open now stays open when an agent tries to move it into a shared folder that can't take it.
- When a pull request merges, CORSIA no longer deletes the folder its agent worked in (its worktree) right away if that folder holds files that were never added to Git. Those files get the usual seven days.
- When an agent runs several tools in a row, you can now open any of them in the chat to see its output.
- You can now add a local model from the chat's model picker with a mouse or by touch.

### Security

- On a Mac, when a repository has a pinned branch or a protected main checkout, an agent's shell without a lease can't rename or remove its `.git` folder, the repository folder or the folders above it. Files and other folders beside them aren't affected.
- A connected app that runs on your Mac, and the built-in Google Workspace tool, start in a sandbox that refuses `~/CORSIA backups`, `~/backups/corsia` and the folders that hold an earlier install's files, as it refuses CORSIA's own data folder.
- In what an agent reads, a password or key is hidden also when it comes straight after a line break or tab written as `\n` or `\t`, as in JSON text.

### Chat

- A message sent to a chat that reaches its plan limit while it is still starting is no longer lost. It goes back in the queue and runs once the limit lifts. Before, it could be cancelled without ever being sent, or an agent that sent it could be told it had failed although it was still going to run. When you stop a chat yourself while it is starting and the message is cancelled, an agent that sent it is now told so instead of getting an internal error. A message caught by a restart of CORSIA before any of it was sent to Claude Code or Codex now runs when CORSIA is back; at some points of the start it was left unanswered.
- When an agent runs several tools in a row, you can now open any of them in the chat to see its output. Before, only the first one's output loaded. The others showed what the tool was given and nothing else, with no error.

### Models and providers

- You can now add a local model from the chat's model picker with a mouse or by touch. Before, the Add model window closed at the first press inside it, and nothing was downloaded.
- The count of chats using a local model, which agents read before they send work to one, now covers each chat with a reply running on it, whoever started the reply. Before, it kept counting a chat you had open after its reply ended, and left out helpers and scheduled work, so agents could pass over a free local model or crowd a busy one.
- When a local model server run by CORSIA can no longer read the prompts it saved on disk while another program is using it, CORSIA now waits until the server is idle and then restarts it, once. In 0.5.6 the restart was dropped in that case, and replies stayed slow to start. New replies that use that server can take longer to start while CORSIA checks whether it is free to restart.

### The shared browser

- On Linux, after an agent has run a script in its browser, you may now be asked to sign in yourself more often, even to a site whose saved login you've approved; saved logins can be filled in again once the agent's browser has been closed.

### Files

- When a pull request merges, CORSIA no longer deletes its worktree right away if the worktree holds files that were never added to Git. Those files now get the usual seven days. Before, they were deleted with the worktree.
- The files of a helper that was made a standing agent and later stopped being one are no longer cleaned up as a finished helper's. Before, after it finished or was stopped and was then archived, the nightly cleanup and the older 7-day cleanup of working folders counted it as a finished helper.
- CORSIA puts together a chat's Files list faster when it holds many files. In a test with 10,000 files from other chats, that step took 0.3 seconds instead of 0.5.

### Documents

- A document you have open now stays open when an agent tries to move it into a shared folder that can't take it, for example because a file with that name is already there. Before, the move was refused but your document had already been closed: what you typed next didn't reach the file, and the page said it wasn't saved.

### Comments and suggestions

- Accepting several suggestions that each add text or a table row after the same words now keeps them in the order they were suggested, also after the document was edited outside CORSIA in between. Before, such an edit could put the next accepted text before the earlier one.

### Agents and connected tools

- On a Mac that stays on for more than three days, an agent's package installs no longer fail because macOS cleared out packages that agents had downloaded earlier. Before, `uv` stopped with "failed to open file", and a program run through `npx` could be missing, until the agent worked around it. Agents now start a new download folder each day, so the first install of a day downloads its packages again.
- When you correct work in which an agent sent an email or a calendar invite from a Microsoft account, CORSIA now proposes treating the correction as Serious, as it already did for Gmail, Google Calendar and text messages.

### Plans and priorities

- When you resume a paused agent, the agent that has to check its finished work carries on too, instead of staying idle until someone sends it a message.

### Projects

- When one project's folder can't be used, for example because it was replaced by a link, starting CORSIA still gives the other projects' instruction and priorities files their owners and finishes their interrupted saves. Before, that one folder could hold up every project.

### Setup and updates

- Pressing Ctrl-C while `corsia stop` or `corsia restart` waits for agents' running turns is now much less likely to be ignored. On a source install without the background service, the same is true of pressing Ctrl-C while `corsia stop` waits for the server to exit. Before, in that case, `corsia stop` now and then carried on and, if the server took more than 15 seconds, forced it to quit. If a key press is ever ignored, press it again.

### For developers

- The evaluation route, `POST /api/eval/turn`, is served only by a backend started with `CORSIA_TEST_MODE=1`. `scripts/eval-local` starts one for you.

## v0.5.6 — A nightly cleanup of finished helpers' files, approvals that stay on their document, and Send now that sends the email draft you pressed it on

Released 2026-12-29.

### Highlights

- Security: Send now on an email draft always sends the draft that was on screen when you pressed it. If you send email drafts from CORSIA, update.
- Security: an agent using your connected Google account can no longer upload a file from outside your workspace to Google Drive.
- Approving a document that has open suggestions now always approves the document you pressed Approve on, even if you switch to another one while its suggestions are being accepted.
- A document with Windows line endings keeps them, and what you type in it lands where you see it.
- Files a helper agent leaves behind when it has finished now start to be cleaned up each night. A file leaves no sooner than 7 days after it last changed. Files says what stays, and for how long.
- A chat on Claude Code whose account's sign-in ends while it is working goes on by itself on another ready account, when account rollover is on.
- A document you open from Activity now opens in the tabs of the chat it came from.

### Upgrading

- On a Mac, a mail or calendar account, or a Git server CORSIA itself fetches from, stops connecting if its server's certificate comes from an authority that isn't on Mozilla's current list of trusted ones. It connects again once the server has a new certificate. If the authority is your own, save its certificate in PEM format in `/etc/ssl/certs`, with a name ending in `.pem`, and run `sudo /usr/bin/openssl certhash /etc/ssl/certs` in Terminal. For Git, a certificate list you chose in its settings still applies, and so does the keychain if you chose that there (`http.sslBackend`).
- Each night, CORSIA now cleans up the files a helper agent left behind when it finished. A file can leave 7 days after it last changed, and nothing leaves before this cleanup has been running for 7 days. What stays, and for how long, is under Files. What has left can't be brought back.

### Security

- Send now on an email draft now always sends the draft that was on screen when you pressed it. In versions 0.5.1 to 0.5.5, if you pressed Send now and opened another email draft before the first one had gone out, the other draft could be sent instead, without your approval, or be marked as sent when it wasn't. If you may have done that, check the Sent folder of your mail account. If you send email drafts from CORSIA, update to 0.5.6.
- An agent using your connected Google account can no longer upload a file from outside your workspace to Google Drive. In versions 0.5.1 to 0.5.5, an agent that misbehaved, or was steered by text it read from outside, could do that, even with a file its own tools can't open. If you've connected a Google account, update to 0.5.6.
- The uv and the two Pythons that come with the Mac app have the published fixes for two flaws in how certificates are checked, CVE-2026-119327 and CVE-2026-115557. They got them in 0.5.5. From this version, CORSIA's own Git commands on a Mac also check servers against the certificate list CORSIA ships, unless you chose another certificate list or the keychain yourself.
- Only you, signed in to CORSIA, can now turn an account's "Spend past usage limit" switch on or off. A script that changes it with an API token is told to open CORSIA and make the change there.
- In what an agent reads, a password or key is hidden whole also when it is written in triple quotes, as a template string, as several strings joined together or in a list, or as a block of indented lines in YAML.

### Chat

- When you stop a chat before a message has reached its model, the agent that sent the message is now told it wasn't delivered, and carries on with its own work. Before, that agent's turn ended too, although you hadn't stopped it.
- Switching a chat's model and then sending another message no longer changes which model an earlier, still waiting message runs on. Before, the earlier message could fail or run on the new model, and the new one could be reported as failed because the earlier one had. A message that is stuck because its model is unavailable or its account is at a limit still moves to the new model when you switch.
- A checkpoint on Claude Code or Codex no longer fails because the agent writing it looked up more than the space left could hold, such as a long list of its saved notes. CORSIA now holds that answer back and tells the agent to finish. Before, CORSIA stopped the agent, and the checkpoint failed or was cut short.
- A message you send to an agent on Codex just as it finishes no longer leaves the chat stuck as working with your message waiting. Before, if your message was joining the agent's work while the end of that work, or the last thing it wrote, was still being saved, CORSIA could throw that away. The next turn now starts and takes your message, and what the agent wrote is kept.
- A chat on Claude Code whose working folder has a very long path can start again from its saved messages. Before, CORSIA gave the rebuilt chat's folder a name longer than the disk allows, so the chat couldn't be saved and the message failed.
- The last messages in a chat now stay still when you scroll to the end. Before, they dropped a little as the scroll-to-bottom arrow went, so a press at that moment could miss. If you stopped just short of the end, the chat moved you the rest of the way.
- A first message to an agent on Claude Code that its session refuses because CORSIA is shutting down is now kept for the next start, since nothing of it was sent. Before, it ended as failed. This was checked by tests, not on a running app.

### Activity

- A document you open from Activity now opens in the tabs of the chat it came from, as it does in that chat. A link in it opens beside it, and a change made to the file outside CORSIA is marked. When you move on, what you opened there closes and the chat is as you left it. Before, Activity kept its own separate tabs, and a link pressed there could fail with "Open a chat before opening a linked document".

### Models and providers

- A chat on Claude Code whose account's sign-in ends while it is working now goes on with that work by itself on another ready account, when Roll over when an account hits its limit is on, as it does for a usage limit. Before, the work stayed stopped until the chat got a new message.
- A chat whose switch to another model failed now still moves to another account when its account hits its limit and account rollover is on, and an account you pick for it is used from its next message. Before, its messages waited for the limit to reset, or until you switched its model again.
- A local model on oMLX no longer stops in the middle of its work because its server missed one check. Before each reply, CORSIA asks the server whether the model is loaded. If no answer comes, CORSIA now tries again, up to three times in all, as it already did for the reply itself. Before, the first missed answer ended the task, often with an error that didn't say why. If the server never answers, the error now says so.
- Signing a Codex account in again now lets the chats waiting on that account continue. Before, they could stay waiting after you signed in, and CORSIA kept asking you to sign in again. A chat already waiting this way continues after this update, with no new sign-in.
- A local model server run by CORSIA that can no longer read the prompts it saved on disk now restarts by itself, once, after the replies it is writing finish. Before, replies were slow to start until someone restarted it.

### The shared browser

- A saved login for CORSIA's address on this computer, or for the outside address you set under "Let other devices connect" in Settings › System, isn't filled in for an agent or used by a script, and a saved item isn't filled into a page at either one. The agent is told that only you sign in to CORSIA and enter saved items there.
- In the shared browser, a site that asks for a passkey no longer leaves the page dead. Your taps and clicks keep working while it waits, and when its request ends the site can offer another way to sign in. Before, the page ignored every tap for as long as it waited. Passkeys and security keys aren't supported in the shared browser.
- An agent's browser setup steps, such as connecting Google, now show as a failed call when they stop at a step they couldn't finish, at a sign-in page where the agent can use a login you saved, at a step you declined, or on an error. A step handed to you to finish still shows as done. Before, every stop showed as done, so the agent could believe the setup had worked. A step that waits for something to appear on the page also no longer counts as finished when its time runs out. If the browser itself fails partway, the agent is told which steps ran and which one to go on from.
- When part of a page in the shared browser has crashed, such as a sign-in form that comes from another site, an agent is told that the page couldn't be checked, and can close the browser and open the page again.
- After an agent's browser takes a long time to close, the agent can use a new one as soon as the old one is gone. Before, every step it tried in the browser was refused until it asked to close the browser again.
- When the shared browser can't open the address you typed, the message now gives only the reason. Before, the reason came wrapped in code, such as `{"detail":"Browser URL must be http or https"}`. If the failure was CORSIA's own, a short reference you can quote is shown below it.

### Files

- Files a helper agent leaves behind when it has finished are now cleaned up each night. A file or folder in its folder leaves 7 days after it last changed, and not before this cleanup has been running for 7 days, unless it is kept; a kept one leaves 90 days after it was last changed or kept. An active agent that can keep the file is told that it is about to leave, normally on each of the two nights before and always at least once two or more days before; while there is no such agent, the file stays. So does a folder that holds a Git repository, unless the repository is inside a package cache, which can be downloaded again. When a helper's folder, or the working or scratch folder in it, is itself a Git repository, everything in it stays. What a shared document, a skill or an agent's instructions points to is kept from the first day, and a helper's context and skills folders are never cleaned up. The files of agents that haven't finished, shared folders and your own files are not part of this cleanup. What has left can't be brought back.
- A picture you sent in a chat now opens as a picture when you click it, even with ".pdf" in its name. Before, one with a name such as `photo.pdf.gif` opened in the PDF viewer.
- Opening a chat attachment in a browser tab of its own now shows it only if it is a picture, a PDF or a common type of video. Any other file is downloaded instead.
- A very large HEIC photo stored as one piece, such as one saved with almost no compression, now opens. Before, CORSIA said it was corrupt or unreadable. The library that opens HEIC photos is updated to pillow-heif 1.9.0.

### Documents

- Approving a document that has open suggestions now always approves the document you pressed Approve on, even if you switch to another document while its suggestions are being accepted. Before, the approval could go to the other document, and the accepted text could replace the other document's own text.
- A document with Windows line endings now keeps them, and what you type, delete, undo or comment on in it lands where you see it. Before, opening one could rewrite the whole file with nobody typing, and with live editing your changes were saved a little earlier in the text than where you made them.
- When live editing can’t start again after the connection drops, the document now says so and lets you copy its text or try again. It does the same when setting up live editing fails as you open a document. Before, it showed only “Disconnected”, or an error page.

### Comments and suggestions

- When an agent moves a comment or a suggestion to other words in a document you have open, it now stays there. Before, the next look at the comments or the next save put it back on the old words, and a moved suggestion couldn't be accepted.

### Email drafts

- An email draft whose send couldn't be confirmed keeps saying so when you come back to it. Before, it could offer Send now again.

### Agents and connected tools

- A connected app you approved now keeps working after a restart while a change to it waits for your approval. Before, it stayed off.
- A knowledge entry an agent saves with a tag such as `#decision` or `re: launch` now keeps its ID, tags and dates. Before, such a tag could make them unreadable, so the entry was listed without them and got a new ID and creation date the next time it was saved. Entries already saved that way get theirs back when CORSIA next starts, unless they were saved again since. Where the knowledge folder is itself a link, or an entry or category folder is a link that leads out of it, they are left as they are.
- An update to an installed skill that fails while its files are being saved, such as on a full disk, now leaves every file of the skill as it was. Before, some files could already be new, and one could be cut short. The same now holds when CORSIA saves a lesson into an agent's instructions.
- A command an agent left running in the background is now recorded as finished even when CORSIA couldn't save an earlier change to it, such as that it had gone quiet. Before, its agent was never told that it had finished, and you couldn't delete its chat until you restarted CORSIA.
- An agent with nothing running no longer starts new work while CORSIA is waiting to restart or update. Before, news for that agent, or a usage limit resetting, could start it at that moment. The work now starts once CORSIA is running again, or as soon as the restart is cancelled. After CORSIA stops unexpectedly, an agent that wrote a comment still waiting to be posted now carries on by itself at the next start. Before, after some of these stops, it could sit idle until something else reached it.
- When an agent finishes and that starts several other agents, one that can't start, for example because its program isn't installed, no longer keeps the rest from starting. Before, the others waited until something else started them, and if the agent that had finished was on Claude Code, its Claude Code process was closed too.
- On Linux, when the agents' GitHub account needs GitHub CLI and it isn't installed, the agent is now told to ask you to install it. Before, CORSIA downloaded the Mac version, which can't run there, and said it was installed.
- A lesson an agent proposes for its whole project or the workspace now comes back to the agent with the reason when no issue tracker is set up to put it in. Before, it came back with no reason, so the agent couldn't tell what was missing.
- An agent that another agent started for one job, and that later became a persistent agent, now goes over what it has noted whenever CORSIA summarizes its chat, as other agents do. Before, it never did, so lessons it had noted weren't written down where they would be used.
- Removing a context file in Settings or in a chat's settings now takes only that file off the list. Before, it also dropped files that had been added elsewhere, such as in another window, since the page was opened.
- The skills list in a chat's settings no longer shows another chat's skills. Before, after you switched chats, the first chat's skills stayed until the new list arrived, and for good if it couldn't be loaded.
- A blueprint pack an agent fetched from the skill library no longer counts as changed because its folder was opened in Finder. Before, the next fetch told the agent to remove the folder.
- An agent's search of the skill library no longer fails when the library's list was fetched but CORSIA couldn't save its copy for offline use, such as on a full disk. Before, the agent got an error instead of the results.
- An agent that moves another agent to a different model is now told at once when the move fails, and why, unless the reason could quote messages it isn't allowed to read. A script of yours that runs `corsia delegate set-model` gets a failed exit then. Before, the reply said the move was accepted and to check on it later, although it had already ended.
- A webhook delivery with a malformed signature is now always refused and logged. Before, some caused a server error instead.

### Plans and priorities

- An agent you stop is no longer started again by reminders to continue its own plan. Before, with a task still open, it could start again by itself a few minutes after you stopped it, or 1, 2 and 4 hours after it began the task. Once someone writes to it again, the reminders work as before.
- When a check script passes or fails a workflow's review step, or gives no result, the agent that asked for the review now starts on that right away. Before, an agent that wasn't busy waited until something else reached it. The agent is now also told when the review doesn't count because the work changed after the reviewer read it, and how to restart it. Before, it was told nothing. If the review step was paused or blocked while the script ran, the agent is told that the pass was refused and why. Before, it was told the script had stopped, or nothing at all.
- An agent told overnight whether to keep or undo a change to one of its workflows or lessons now starts on it right away. So does an agent told that a script schedule was cancelled because the agent it belonged to is gone. Before, if the agent wasn't working, the message waited until something else started it.
- A new task made from your comments on a document now reads "Not started" in its agent's plan until the agent picks it up. Before, it read "Set aside" from the moment it was made, although nobody had set it aside.

### Projects

- **One project with a broken folder no longer stops the rest.** A project whose folder CORSIA can't use, for example because a link was put in its place, no longer stops the whole project list from loading, you from creating other projects, or agents from saving versions of the other projects' files. That project is in the list too, but its settings still don't open until its folder is put right. Before, the app said it couldn't load projects and showed none of them, and creating projects and saving versions failed until that folder was put right.
- The Repositories list in a project's settings now shows the branch of a linked worktree or a submodule. Before, it showed none.

### Setup and updates

- A local model that is still downloading when CORSIA restarts now goes on downloading, and you see its progress. Before, setup said the download had failed although it was still running, and so could Settings. CORSIA also follows a download however long it takes. Before, it stopped after 24 hours, and a model that finished later wasn't ready until CORSIA restarted; the installer gave up after 4 hours.
- Stopping the local model download during setup now deletes the files it had downloaded, and tells you when the download didn't stop. The files stay if the model's folder already held something, such as part of an earlier download, or if they can't be deleted. Before, files that had finished downloading stayed on the disk, and when a stop failed the download carried on and setup said nothing.
- Interrupting `corsia restart`, `corsia stop` or a `corsia service` command while it waits for agents' running turns no longer leaves CORSIA running but taking no new work. Before, it stayed that way until another restart or stop. On a Mac, an interrupted restart could also make every later stop, start, restart and update refuse to run, until you removed the background service by hand.
- When CORSIA can't read its own record of which folder your data is in, it now stops right away and opens no other folder. Before, the app waited and then said the CORSIA service did not become ready in time, while the service kept running in the background. If your data was in a folder other than the usual one, that service was using a new, empty folder.

### Measurement

- Measurement's Mistakes you corrected now works out which project a file belongs to the way the rest of CORSIA does, linked repositories included.
- The daily learning report now counts how many of the lessons recorded that day were also given to an agent that day, at the start of a task. Before, it never counted any, so you could be told that none of the day's lessons had reached an agent when some had.
- Measurement's Work per hour of your attention panel no longer leaves a gap where the dates belong when it has finished work to count but no rate to show, for example because none of that work has a size rating. Before, two of its sentences were missing their dates.
- If the disk fills while CORSIA downloads the check that counts your corrections, the download now goes on from where it stopped once there is room. Before, it could end and not start again.
- In Measurement's Mistakes you corrected, the rows you are reading now stay where they are when a deleted chat's row or the line of corrections still waiting leaves the page, and a scroll you make after coming back from a link is kept.

### Interface

- In a narrow side panel with several files open, the open file's tab keeps a readable name, and the other tabs shrink, then scroll. Before, every tab shrank alike, so the open file's name could be cut to a letter or two. On a phone, the list of open files now shortens a long name in the middle, so its ending still shows.

## v0.5.5 — A list of the mistakes you corrected, faster search by agents, and documents that keep their last saved text when a save fails

Released 2026-12-28.

### Highlights

- Security: a file attached to a chat now opens in place only if it is a picture, a PDF or a video. Anything else is saved.
- Measurement has a new section, Mistakes you corrected, where you can see each correction you gave and how it ended.
- An agent's search through your files is now fast on every Mac with the CORSIA app, with nothing to install.
- A document save that fails partway, for example on a full disk, now keeps the last saved text and tells you.
- A local model on oMLX that takes more than 10 minutes to write a long file no longer loses its turn while it is still writing.
- Calls you make with your own Anthropic or OpenAI key now show their cost.

### Upgrading

- The first start after this update takes longer than usual, once, while CORSIA upgrades your data. The more messages you have, the longer it takes.
- A tool of your own that used CORSIA's built-in local model server without a key stops working after this update, and CORSIA has no way to give you the key. For now, point that tool at an oMLX server you install and run yourself; it needs memory of its own. If you had already let oMLX answer model requests without a key, your tool's model requests keep working.
- On a Mac, a mail or calendar account stops connecting if its server's certificate comes from an authority that isn't on Mozilla's current list. See Agents and connected tools.
- Equations written with `<math>` tags, and video and audio players in chat text, no longer show. See Interface.

### Security

- A file attached to a chat is now shown in place only when its contents prove it is a picture, a PDF or a video. Anything else, such as a web page, is sent as a file to save.
- In the shared browser, a command an agent sends while a saved login or saved item is being filled is now checked when its turn comes, under the limits that apply after a fill.
- On a Mac, CORSIA now goes by the name macOS gives a file when it decides whether an agent may read or change it. A search an agent runs with host access also leaves out CORSIA's own state folder, wherever the search starts.
- Text that CORSIA draws in a chat, a comment, a task's instructions or a document's table is now held to one fixed list of formatting. What looks different is listed under Interface.

### Chat

- An image you send to an agent on Claude Code now still reaches it when Claude Code can't find its earlier session and CORSIA has to start a new one. Before, the agent could get your words without the image, and nothing said so.
- Messages held until a usage limit resets now get all five tries to start again. Before, a try that failed before its message reached the agent counted twice, so the held messages could be marked failed after three tries.
- A chat whose generated title has words such as "let me" or "analyze the" in it now gets that title. Before, CORSIA threw such a title away, so the chat could stay New Chat, and a model was asked again after the next turn.
- The message box shows its hint text again after you delete everything you typed. Before, it stayed blank until you sent a message or opened another chat.
- Pressing Checkpoint just as another checkpoint of the same chat ends now says that it couldn't start and to try again. Before, it could say that something went wrong in CORSIA.

### Activity

- An agent you paused is now also told, when it next runs, that an agent it gave work to stopped during the pause. The news still doesn't start a paused agent.
- In Activity, the grey line under each title now starts exactly under the title. Before, it started slightly to the left of it.
- In Activity on a phone, a long question from an agent about a document rests on one line again, and a tap opens it. Before, it always showed in full, covering more of the document, and a tap didn't shorten it.

### Models and providers

- The built-in local model server now asks other programs for its key, also on an install set up before this version. CORSIA sends the key by itself, so your chats and agents work as before. A tool of your own that uses this server without a key stops working until it sends one, unless you had already let oMLX answer model requests without a key. CORSIA has no place to copy the key from. The server's own settings page, where sampling is set, asks for that key too, so a model's details still say that sampling is set in oMLX but no longer link there. A server you run yourself keeps the link.
- **Long writes by a local model on oMLX are no longer cut off.** A local model on oMLX that takes more than 10 minutes to write a long file no longer loses its turn while it is still writing. A call that oMLX has stopped writing still ends after 10 minutes.
- An agent in a project set to Local models only, or in a chat set to Local only, is now told so when it tries to use a Claude Code or Codex model, and is offered only the local models that are ready. Before, it could be shown those models as a choice and then get an error that didn't say why.
- Agents can now change only some settings of the built-in local model server: caching (not the cache folder), requests, memory and default sampling. Its other settings, and letting a model run its own code on any local model server, are no longer open to agents, and CORSIA has no screen to change them. On an oMLX server you run yourself, you can still let a model run its own code in oMLX's own settings.
- **Removing the built-in model server now stops it.** Removing CORSIA's built-in local model server in Settings › Providers now stops it first. If it can't be stopped, it stays in the list and you're asked to try again. Before, it kept running and using memory after it was removed, and setting it up again failed. One removed before this update is stopped when CORSIA next starts. A server you run yourself is never stopped.
- Deleting a downloaded local model no longer shows an error when the model was in fact deleted. Before, removing a large model could keep the local model server from answering for a moment, and CORSIA took that as a failure and asked you to try again. If CORSIA can't tell whether the model was deleted, it now says so. If it can't sign in to its local model server, it now says that and what to do, and stopping and starting that server also fixes a missing sign-in key.
- Agents can load most models on a local model server; a few kinds are loaded by you, in Settings › Providers. An agent no longer downloads a model again while it is already on this computer, or loads one that is still downloading. It also can't download a model under a name that another model here already has, or one deleted since the server and CORSIA last started, and it can't delete one of two models that share a name or change the type a model runs as. These limits are for agents only.

### The shared browser

- When agents' use of a saved login ends, the shared browser's open tabs that had shown that site now forget their history and stay on the page they are on. Back and Forward do nothing in those tabs until you or an agent opens another page there. If CORSIA can't tell which tabs had shown the site, every open tab forgets.
- When agents' use of a saved login ends, clearing the site can now take up to 1 second longer, because the browser gives work the site's scripts had already started time to finish before it deletes the site's cookies and saved data.
- When a saved login or saved item isn't filled in, because its saved value is missing or the agent's approval ended just before, that no longer limits what the agent can do in the shared browser. Before, CORSIA limited the agent as if it had been filled in, until that browser closed.
- While you type or paste in the shared browser, CORSIA now also looks for a visible password field. If it finds one, agents are limited on that page until it reloads or they open another.

### Files

- A file attached to a chat now opens in place only when it is a picture, a PDF or a video. Any other file, such as a web page, is saved to your computer when you open it. A video opened by its address now waits for you to press play.
- **Agents can keep files again when a repository can't be read.** Agents can keep a file from cleanup again when a project's repository can't be read, because its folder was deleted or its disk isn't connected. Before, one such repository made CORSIA refuse every file an agent tried to keep, stopped the 7-day cleanup of working folders everywhere, and left the day a file leaves out of each chat's Files list. While a repository can't be read, cleanup leaves every folder that holds a linked working copy, since it may belong to that repository.
- **Agents' file search is fast on every Mac with the app.** An agent's search through your files needs nothing installed: the CORSIA app brings its own copy of the search program ripgrep. Before, a Mac without ripgrep used a much slower search. On those Macs, a search now also skips the files Git is set to ignore.

### Documents

- **A failed save no longer damages a document.** When writing to the disk fails partway, for example because the disk is full, the save is refused, you're told, and the file keeps its last saved text. Before, the file could be left empty or cut short.
- **Reloading now asks first about unsaved text in some documents.** Reloading the page, or closing its browser tab, now asks first while a document without live editing, such as a skill or context file, holds text that isn't saved yet. Before, the text was lost without a question, for example when the file couldn't be saved.
- **Fewer documents fail to open.** A document is now less likely to say it couldn't be opened while CORSIA is still saving to its editing history. Before, that happened whenever the save took more than a second. It can still happen, for example when the save is just finishing or the file was changed outside CORSIA while it was closed; Retry opens it once the save is done.
- **History shows when it should.** A skill or context file with no saved versions yet no longer shows History. Before, History opened an empty list. For any file CORSIA keeps versions of, History now also appears after the first save, without opening the file again. A file in a chat's folder that shows in Files now gets History wherever the line that makes Git ignore the chat's folder is written, such as in a project's own `.gitignore`. Before, only a line in the ignore file at the top of your workspace counted, so the file's versions weren't saved and History didn't show.
- **The Owner list on a document you own offers agents on every install.** Before, on some installs it offered only you. It also left out the CORSIA agent or a project's conductor when that chat wasn't separately set up as an agent, so you couldn't give an instruction file back to it.

### Comments and suggestions

- **A comment stays on your new words.** A comment on a document now stays on your new words after a reload when you select exactly the words it was on and type others, even if the page saves while you are still typing or you correct them later. Before, the comment followed your words until you opened the document again, and then said its text was gone. If you put the original words back, the comment returns to them. It still says its text is gone when you leave only a space or a line break, or when an agent or another program replaced the words.
- **Comments wait less when a busy agent's chat is almost full.** A comment you leave on a document while its agent is busy with other work, in a chat that is almost full, is now answered soon after CORSIA has summarized that chat. Before, your comment waited until the agent finished or changed its task, or its turn ended.
- When a larger task is sent back for changes, a new comment on a document made for a finished task inside it now goes with the new version, as it already did for a document made for the task itself.

### Agents and connected tools

- On a Mac, a mail or calendar account stops connecting if its server's certificate comes from an authority that isn't on Mozilla's current list of trusted ones. It connects again once the server has a new certificate. If the authority is your own, save its certificate in PEM format in `/etc/ssl/certs`, with a name ending in `.pem`, and run `sudo /usr/bin/openssl certhash /etc/ssl/certs` in Terminal. If you had added your network's own authority to `/etc/ssl/cert.pem`, add it to `/etc/ssl/certs` the same way, or CORSIA's update check and skill library stop connecting too.
- When an agent sets up a project, it no longer offers you your home folder itself, CORSIA's own folders, or the folders where keys and sign-ins are kept, and it can't use any of them as the project's folder. Your other folders, such as Documents, work as before.
- In what an agent reads, a password or key is hidden also when its label comes straight after another label, as in a YAML file that groups them under `credentials`.
- An agent's command that ends in the word `authorization:` with nothing after it is no longer refused as if it held a password. Anything after that word, on the next line too, still counts as a password.
- CORSIA's check of a pull request from someone outside your project now reads the full name of every changed file.
- **A skill file in the wrong text format no longer stops agents answering.** A skill file that isn't saved as UTF-8 text is now left out and reported as a skill error, and the agent's other skills still load. Before, one such file could keep every agent that uses skills from its folder from answering at all.
- **Resuming a paused agent restarts more of its work.** An agent you paused while it still had to check work another agent had finished for it now carries on when you resume it. Before, it stayed idle, and the finished work waited until someone sent the agent a message. Resuming a paused agent now also restarts an agent it gave work to if that agent was messaged during the pause and still has work it can do. Before, if that agent was idle when the pause began, it stayed stopped after you resumed, and nobody was told.
- **Agents' knowledge searches match words as they are written.** An agent's search of what CORSIA has saved in its knowledge base now matches the words as they are written on every install, such as `--files`, `cost (2026)` or `$5`. It also finds an entry by its tag, and entries in a hidden folder or one Git is set to ignore. Before, some of these searches missed them on an install that had the search program ripgrep. There, characters such as `.*` and `|` no longer act as a pattern.
- **Agents' saves hold up CORSIA less.** An agent's search, list or save in its knowledge base no longer holds up the rest of CORSIA while it runs. Other saves also no longer wait while CORSIA checks where a lesson will be saved, counts the lessons already waiting, or reads back through a chat when an agent notes what went wrong after your correction. Before, each count read every entry every agent had ever saved, so the more there were, the longer other saves could wait. Before, after a correction, the more that agent had done since you last wrote to it, the longer other saves could wait.
- A save over a knowledge entry that has older comments on it now keeps the text those comments were made on.
- **Agents get tool instructions whole.** An agent that loads a group of CORSIA's tools now gets each tool's instructions in full. When the group is too big for one reply, the reply names the tools it left out and how to load them. Before, the middle of the reply could be cut, so an agent setting up an automation, for example, might not see a tool's name or that a script stops after 60 seconds unless it is given longer.
- Creating a skill no longer replaces another one with the same name that was created at the same moment. The second is now told that the skill already exists. Before, both looked created and only the second was kept.
- An agent's search of its knowledge base now applies CORSIA's hiding of passwords and keys to everything it shows.

### Plans and priorities

- **A completed workflow run now frees the work waiting on it.** Work in a plan that waits on a workflow run is now free to start as soon as the run completes, also when an agent had started the run's own row. Before, that work stayed blocked until someone marked the run done by hand. If the work is in another agent's plan, that agent is now told once, when the run ends, and not again when the run is marked done.
- **Agents close finished work in one step.** An agent can now mark a piece of work done in one step once every workflow run under it has finished, and is told which tasks are in the way when something isn't. Before, it was refused without being told why until it had marked each finished run done by hand, so finished work could stay open in its plan.
- **Decisions in a chat's plan stay current.** A decision's row now appears when the decision is raised and leaves when it is answered, without a press. Before, a decision raised while the plan was open showed only its count, and one answered somewhere else kept its row until you pressed it. When you press a decision that no longer needs you, the count of your other waiting decisions now stays in view. Before, the count could go while a decision from another chat's work still waited on you.
- When you archive a chat, or an agent stops another agent it gave work to, CORSIA no longer tries to remind that chat of tasks it left open or overdue. Before, the try failed, and the agent that had given it the work got a message about it.

### Setup and updates

- **CORSIA starts even with a half-saved checkpoint.** When a chat's checkpoint, left half saved when CORSIA last closed, can't be finished, it is marked as failed and the chat goes on without it. Before, CORSIA didn't start, and every later try stopped at the same checkpoint.
- Setup no longer forgets a model that works when one check of your model sources fails. Before, a subscription you were signed in to stopped showing as Ready, and unless you had another working model you couldn't start using CORSIA until a check succeeded.
- Stopping, restarting or updating CORSIA on a Mac without Apple's developer tools now gives running work time to reach a safe point first, as it does on other Macs. Before, CORSIA closed without waiting.
- On Linux, turning on "Let other devices connect" now gives you a pairing code right away, and it stays on after CORSIA restarts. Before, it came on with no code and was off again after a restart.
- When your computer isn't visible on the network, Settings → System now keeps showing the address to type on your other computer while a pairing code is on screen. Before, the address disappeared until the code ended.
- In setup, Start using CORSIA now shows its whole label at the Mac app's smallest window size, and the Providers & models screen tells you when a report couldn't be saved. Before, the label was cut off, and a report that didn't save said nothing.
- Stopping the local model download during setup now tells you when it didn't stop. Before, the download carried on and setup said nothing.
- The Node and uv that CORSIA downloads to run connected apps and agents' commands are now Node 26.15.1 and uv 0.13.17 (up from 26.12.0 and 0.13.2).
- The vulnerability check you run by hand (`scripts/security-audit.sh`) now counts an audit that couldn't run, for example with no network, as a problem to look at.
- The two Pythons built into the Mac app are updated to 3.14.11 and 3.11.18.

### Measurement

- Measurement has a new section, Mistakes you corrected. It counts the corrections you gave that are waiting for their agent to work out what to change, the points agents sorted, and those they set aside as not a correction. Press a count to see each one: what went wrong, the work it was about and how it ended, with links to where you said it, to that work in its agent's plan, and to the instruction file the agent changed.
- Calls you make with your own Anthropic or OpenAI key now show their cost, and earlier ones gain a cost at today's list price in Measurement's API-equivalent figures and in the cost of the task and plan they belong to; Measurement's Actual figures and the Cost tab in a provider's settings still show earlier calls as unpriced. Stored Codex calls to gpt-5.4 and gpt-5.3-codex with cache writes, unknown until now, also gain a price in those places, so totals that include them rise, and a cost that said "at least" only because of them loses those words.
- Measurement's Workflows table now names an owner for a workflow that has no measures file (`measures.yaml`): the agent its workflow file belongs to, or You when it's yours. Before, the Owner column showed a dash for these workflows. Who is told when a comparison reaches a result hasn't changed.
- The daily learning report now counts each day from its own midnight to the next, including around a clock change. Before, a day on the other side of a change was an hour off, so an hour of corrections could be left out or counted on the wrong day.
- **KPIs and the Workflows table now load with less work.** An agent's KPIs load with less work when the agent has many recorded events, and the Workflows table reads less to match your corrections to workflows. On a large install that table can still time out.

### Interface

- Text in a chat, a comment, a task's instructions or a document's table now keeps one set of plain formatting, such as headings, lists, tables, checklists, code, links, pictures, colored labels and simple drawings. A colored label in or around a link now shows as a plain link. A drawing that relies on a pattern, a filter, a mask or its own styles may look different. Equations written with `<math>` tags, and video and audio players, no longer show.
- **Two fixes for pressing Enter: Jump to and the low-memory question.** In the search window that Jump to opens, pressing Enter on a button now does what that button says: Close search closes the window, and a result you moved to with Tab opens. Before, Enter always ran the highlighted result, whichever button you were on. When memory is short and CORSIA asks before loading a local model, pressing Enter on Cancel now cancels. Before, the model loaded anyway.
- **Long approval requests and comment threads can be read from the keyboard.** In a long request waiting for your approval, or a long comment thread open in a panel over the page, Tab now reaches the text, and the usual scrolling keys move it. Before, anything past the first screen needed a mouse or a touch.
- **Settings loads on a slow connection.** Settings now shows your settings even when CORSIA takes more than 30 seconds to answer, as it can on a slow connection. If they can't be read, Check for maintainer bulletins says so and offers Retry. Before, it kept saying that it was loading, however long you waited, and Focus mode and Share usage counts couldn't be changed.
- On a phone with Reduce Motion on, a notice that stays at the top of the window now holds still, and its button works on the first tap. Before, it could keep jumping between two sizes, and a tap on its button could miss.

## v0.5.4 — Fewer stuck chats and slow-disk freezes, archived chats that keep their messages, and Won't do on tasks in Activity

Released 2026-12-27.

### Highlights

- Security: two faults in the tools agents use to search and save knowledge are fixed. Both are in every earlier release, so update.
- A chat no longer stays stuck as working when its agent stops while CORSIA is slow to save.
- A slow disk freezes the app in fewer places, such as when CORSIA starts an agent or opens a browser.
- An agent can no longer save over changes you made to a draft email, invite or text.
- Archived chats now keep their messages, however old they get.
- A task an agent gives you in Activity can now be closed with Won't do.

### Upgrading

- The first start after this update takes longer than usual, once, while CORSIA upgrades your data. The more messages you have, the longer it takes.
- CORSIA no longer upgrades data from before version 0.4.1. It leaves that data unchanged and doesn't start; install 0.5.3, start it once, then update.

### Security

- Two faults in the tools agents use to search and save their knowledge entries are fixed. Both are in every earlier release, so update to 0.5.4. The first matters only on a computer where ripgrep is installed: an agent that misbehaved, or was steered by text it read from outside, could start a program outside its sandbox. The second: such an agent could read text from files outside the knowledge folder, or replace or create files there.

### Chat

- A chat no longer stays stuck as working, with nothing running, when its agent stops while CORSIA is slow to save. Before, the chat showed as working until you stopped it or restarted CORSIA. That happened if Claude Code closed while one of the agent's tool calls was waiting on a save, if the start of a reply or of another agent was cut off during one, or if a tool call's result couldn't be saved as the agent stopped.
- A chat set to a Claude model by its full name, such as `claude-opus-5-6`, no longer stops getting answers because Claude Code was slow to respond, or stopped before answering, when CORSIA checked your account's models. Before, CORSIA took the missing reply as a no, and messages to that chat waited until you chose another model or account. A chat already stopped this way starts again by itself once CORSIA next checks that account's models.
- A message an agent was still getting ready to answer when you quit or restarted CORSIA now waits and is sent when CORSIA starts again. Before, if the agent finished getting ready while CORSIA was closing, the message was sent too late to be answered, ended in an error after the restart, and was not sent again. A message already on its way to the agent's model when CORSIA closes may still go unanswered, so look for one after a restart.
- An archived chat now keeps its messages, however old it gets. Before, CORSIA deleted an archived chat's messages, along with the chat's folder, 180 days after the chat was archived, unless the chat was pinned or belonged to a persistent agent. As before, a tool result older than 30 days is replaced by a note of its size once CORSIA has summarized that part of the chat, and the cleanup of working files follows its own rules.
- After you send a message, the chat now stays at the newest message. Before, it could stop short, with your message or the reply partly behind the message box and the scroll-to-bottom arrow showing though you hadn't scrolled. On a phone, a message sent just after opening a chat from the sidebar could also leave empty space below it.
- A restart or update that is cancelled, or that fails before CORSIA closes, no longer ends tasks running on a local model or an API model. Before, each of those tasks ended in an error at its next step, although CORSIA had kept running. A task you stopped after such a restart also no longer starts again by itself the next time CORSIA starts.
- An agent on Claude Code now carries on by itself, once, in two more cases where its turn ended because CORSIA's database was briefly too busy: when Claude Code had also printed a message of its own, and when a tool had finished but its result couldn't be saved right away. Before, it did so only when a message from you was still unanswered; otherwise it stopped until someone wrote to it. If the result still isn't saved when the turn ends, nothing changes, because the agent could run the same tool twice.
- An agent on Claude Code now keeps working when a new checkpoint is saved just as it is moving onto an earlier one. Before, its turn ended with an error in the middle of the work, and the agent sat idle until something else started it.
- A task on a local model or an API model now keeps an error in its chat when something fails just as the task is ending. Before, that error was gone once you reloaded the chat, or never showed at all, and an agent waiting for the task was not told that it had failed.
- If Claude Code closes just after CORSIA starts it for a message, before it has read the message, CORSIA now starts it again and the agent goes on to answer. Before, that second start could be refused, and the message failed with a note to send it again.
- When several chats start or resume together right after CORSIA starts, their first replies no longer fail because CORSIA was still setting up how it reads model answers. Before, a chat on a local model, or on a model used through an API key, could end in an error then, and CORSIA didn't try again.
- An agent on Codex that you stop and then give more work no longer ends that next turn in an error, or comes back after a restart without its earlier conversation.
- Only you and the CORSIA agent can now move a chat from one project to another. If you ask any other agent to move a chat, it tells you how: right-click the chat in the sidebar (on a phone, press and hold it) and choose Move to project, or ask the CORSIA agent, which can also move an agent's own chat. For a project set to Local models only, the CORSIA agent can do this only while its own chat is Local only.
- Pressing "1 new" just as an agent's reply finishes now takes you to the new answer. Before, the press could do nothing.

### Activity

- A task an agent gave you in Activity now offers Won't do beside Done. Won't do closes the task as no longer wanted. The agent is now told whether you marked the task done or chose Won't do; before, it was told only that the task was closed by another actor.
- A question waiting on you now stays in Activity when the agent sends the task it was about back for changes, and your answer still reaches the agent. Before, the question was withdrawn although nobody had chosen to, and the work that needed your answer could stay stopped. If an agent lost a question this way and was never told, it is told the next time CORSIA starts, so it can ask you again.
- An item waiting on you no longer disappears from Activity when its agent sets its own work aside. It waits in Later, marked "Set aside by" with the agent's name, and you can still answer it or move it back to Today.
- An agent you paused now gets your answers in full when it next runs, even after you resume it. If you approve a document or ask for changes while the agent is paused, it is told which one you chose and everything you wrote. Before, it was told only that you had answered, so you had to say it again. It is also told what else happened during the pause, such as an agent it gave work to getting stuck or a task it was waiting on being closed; before, most of that was lost. The news still doesn't start a paused agent.
- A task or question that waits on you now has the same menu in Activity and in its chat's plan (right-click its row, or press and hold it on a phone): set it aside, then finish it, with Won't do last. In Activity you can now finish one from its row, and in the plan you can set one aside. Moving a task up or down stays in the plan's menu, and Mark done there now reads Done, as in Activity. A task or question that waits on you no longer offers Pause, because Later does that job and keeps it in Activity; one you already paused still offers Resume. A menu taller than the window now scrolls. After a press and hold, Escape now closes the menu; before, it often did nothing.
- An answer you type to an agent's question, or a note you add to your pick, can now be any length. Before, it was refused past 2,000 characters. A long comment on a page an agent is working on now also reaches that agent whole. Before, the note telling the agent about it could leave out the end without saying so.
- An agent whose decision leaves your queue because the task it came from was closed is now told so, and raises it again from an open task if it still needs your answer. Before, the agent wasn't told and could wait for days on an answer you could no longer see.
- A long folder path or web address in a question, task or message waiting on you in Activity now wraps onto the next line. Before, it was cut off at the edge, and typing a long one as your answer slid the whole question sideways.

### Reliability

- CORSIA no longer freezes while a program it is starting is slow to open. Before, when the disk was slow to answer, starting an agent, a command or a browser could stop the whole app until that program had opened: chats didn't load and messages waited.
- CORSIA no longer freezes when the disk is slow to answer during these common steps: saving the output of a command an agent waited for and cleaning up after it, preparing the `corsia` command for a script, cleaning up when an agent on Claude Code stops or finishes a checkpoint, adding a line to CORSIA's log, telling your open windows that a file changed, and passing something new to an agent that is already working. Before, each one used the disk in the place where every click and page waits, so a slow disk could stop the whole app for several seconds.
- When a tool result arrives after a Claude Code agent has moved on to its next step, CORSIA no longer freezes while it finds the step the result belongs to. It still reads every tool result in the chat to find it, but the rest of the app keeps working in the meantime.
- The first message after CORSIA starts to a local model, or to a model you use with an OpenAI or Anthropic API key, no longer freezes the app when the disk is slow. Before, CORSIA loaded part of its model code at that moment, in the place where every click and page waits.
- When a model provider refuses an agent's call for the first time after CORSIA starts, the whole app no longer stops for several seconds. Before, CORSIA loaded Anthropic's software at that moment, whichever provider had refused, just to read the error, and nothing else could run until it had.
- A script that is given an event's details no longer freezes the app while CORSIA saves them to a file on a slow disk. Before, no chat or page was answered until the disk finished creating it.
- In a chat where an agent has worked for a long time without a message to you, starting a turn no longer holds up other saves while CORSIA reads back through the chat. Before, it read the chat's whole history each time to look for an old error to mark, and after a checkpoint every message ever sent to the agent, so the longer the chat, the longer other saves could wait.
- Starting a turn in a very long chat no longer holds up other saves for a second or more on an install updated to v0.5.2 or later. That update rebuilt some of the database's indexes, and since then CORSIA read the whole chat, while other saves waited, each time it recorded what the agent had been given. Nothing was lost.
- Starting a task in an agent's plan no longer holds up other saves when that agent has worked for a long time. Before, each time an agent took up a task during a reply, CORSIA read the record of every model call the agent had ever made while other saves waited, which on a slow disk could take long enough to stop other agents' work.
- Noting that a model call's usage couldn't be recorded no longer holds up every other save in CORSIA. Before, CORSIA first searched the agent's whole chat for an earlier copy of the note, and in a long chat that could block other saves for long enough to stop other agents' turns.
- A connected app's state change is now recorded once, instead of once for every chat the app can reach. Before, each change wrote a line for every chat — including finished and archived ones — so the more chats there were, the longer other saves waited while those lines were written, and CORSIA's database kept growing by all of them.
- An event that reaches no agent, such as a new email that no agent takes, no longer holds up other saves while CORSIA checks whether it has already kept that event. Before, CORSIA read through every event it had ever kept this way, so the more there were, the longer other saves could wait.
- When an agent gets a message or an event, CORSIA now reads only the changes made since that agent last heard from it, and for a chat that has been quiet for weeks, only those that concern it. Before, it went through every file and plan change it had ever recorded, and other saves waited while it did, so the wait grew the longer you used CORSIA.
- When an agent looks up the notes it keeps across checkpoints, the look-up no longer waits for other saves or holds them up. Before, CORSIA treated it as a save, so it waited behind any slow one and could fail.
- When an agent asks how many hours agents worked, or what each kind of work used, over the last hour or two, CORSIA now goes straight to the calls made in that time. Before, it checked every chat you have ever had for them, so the more chats you had, the more work each answer took.
- CORSIA no longer takes long to quit, restart or update when your connection stalls while it is checking the skill library. Before, it stayed open until that check gave up or the system forced CORSIA to close. CORSIA checks the library when it starts and once a day.
- When the files on disk are newer than the CORSIA that is running, `corsia restart` and `corsia stop` now wait for agents' running turns, up to the usual limit. Before, they could skip that wait and cut the turns off. If CORSIA can't be asked to wait, the command now says why.
- When a rule starts a separate agent just as CORSIA is closing or waiting to restart, the start is no longer reported as failed. The agent does its work once CORSIA is running again, and its result reaches the rule's agent. Before, the rule's agent was told the start had failed, but the work still ran later.
- When you stop an agent on Codex in the moment its program is starting, nothing of that program keeps running. Before, programs it had already started could live on unseen, still holding what they held, like a file lock. An agent on Claude Code stopped at that moment can still leave programs running.
- A Codex program that Stop couldn't end in time is now tracked until it has exited, so quitting or restarting CORSIA stops it or reports that it couldn't. Before, it could keep running unnoticed.
- CORSIA now still recognizes and stops a command an agent left running in the background, and the shared browser, when this computer's clock is corrected. Before, if the clock moved by a second or more, a background command could not be stopped and was shown as ended while it kept running, and the browser was reported gone while its helper ran.
- CORSIA can now stop an agent's Codex program after this computer's clock is corrected. Before, stopping it failed.
- CORSIA no longer loses track of a local model server it started when this computer's clock is corrected. Before, if the clock moved by a second or more while the server ran, Stop could say the server was stopped while it kept running and kept its memory, Start could say its port was already in use, and quitting CORSIA could leave it running.
- When a command an agent ran couldn't save its output, for example because the disk was full, the command is now still marked finished and any programs it left running are stopped. Before, the command stayed marked as running, and the programs it left behind kept running until CORSIA restarted.
- After a restart, every chat that is still due for its idle checkpoint now gets it, not just 20. That can mean more model calls right after a restart.

### Models and providers

- Agents on Claude Code and Codex now run Claude Code 2.1.358 and Codex 0.180.0 (up from 2.1.356 and 0.179.0). CORSIA keeps off a new Codex setting that asks OpenAI which Codex features to switch on or off.
- The built-in local model server is now oMLX 0.8.9. For some models, Qwen3.5 and gpt-oss among them, the first reply in an existing chat can take longer once after the update, because oMLX no longer reuses what it had saved for them.
- When your Claude plan resets one model's weekly limit early, that model is available again on the account as soon as CORSIA next reads its usage. Opening the model picker now starts that read. Before, CORSIA kept showing the model as used up, and kept its work off that account, until the original reset time.
- A read-only agent on Codex now starts only when Codex confirms the features and settings CORSIA checks for. Otherwise the agent doesn't start, and the agent that asked for it is told why and to choose another model. With Focus mode off, its chat tells you the same. This can happen when your ChatGPT organization changes Codex's features or settings. Your other agents on Codex are not affected.
- If an agent's change of model failed, CORSIA now goes by the model the agent is still using when a chat set to Local only, or a chat in a project set to Local models only, sends it something. If that is a local model, a message, comment or review request is delivered. If it is a cloud model, a message waits for your approval, and a comment or review request is refused. If an agent's model changes, or a change of model fails, while a message from such a chat is still in the agent's queue, that message now also waits for your approval if the agent would read it on a cloud model and you haven't already approved it.
- An agent that is changing models no longer sees document comments written by an agent set to Local only, unless the model it is leaving and the one it is moving to are both local. When an agent answers a comment while busy with other work, what it sees now goes by the model writing that answer.
- Changes to provider keys and to where models run are now written to CORSIA's log.

### The shared browser

- Web pages in the shared browser on a Mac can again use web workers and service workers, the background scripts many sites run part of their work in. In 0.5.2 and 0.5.3 a page's own workers never started and its service worker mostly didn't, so whatever a page left to one, such as reading a file or drawing a map, could wait forever without an error.
- An embedded part of a web page that comes from another site, such as a sign-in or payment form, no longer stays blank in the shared browser. Before, it could stay blank until the page was reloaded if CORSIA was slow to respond while the page opened.
- When an agent clicks a link whose text wraps onto a second line, the link now opens even if the middle of the area it covers is blank. Before, the click landed on that blank spot: the agent was told it had clicked and nothing opened, or, while you had the browser open beside the chat, the click was refused. With the browser open beside the chat, clicks and typing also work now on pages that hold a hidden frame; before, they were refused.
- When an agent uses a saved login or saved item in the shared browser and it isn't filled in, or a login's form can't be sent, the call now shows as failed. So does a wait for something on a page that runs out of time. Before, these showed as done. Asking for your approval, handing you the sign-in, and sending a login's form when the page then doesn't show whether it worked still show as done.
- An agent on a Mac can now open a browser right after many others have opened and closed. Before, the next one could fail to start, although none was open.
- The shared browser on a Mac now starts sooner when it first has to delete a site's saved data, as it does after agents' use of a saved login ended while the browser was closed. Before, that first delete also waited for Chrome to open one of its own files, at times for so long that the browser didn't start.
- Signing in again, in the shared browser, to a site whose saved login is marked out of date now offers to update that login even if your password hasn't changed. Before, nothing was offered when the password was the one already saved, so a login marked out of date by mistake stayed that way, and agents couldn't use it, until you changed your password on the site or removed the login in Settings and saved it again.
- An agent you've approved to use your saved login is now also told to sign in with it when it only lists the browser's tabs on that site's password page. Before, it was told to ask you to sign in.
- On a page where a password or saved item was filled in, the browser's read-text command is refused for areas people type in, and for anything that holds one. Other text on the page still reads.
- When a sign-in step in the shared browser ends because the page moved on, the page it was on now stays restricted for the agent. If that same page is shown again, the agent can't read field values, run scripts or take a screenshot there until it opens another page or reloads that one. The page you moved on to is the agent's as usual.
- In the shared browser, a tap or click on a page button that lies under the "Enter your password to continue" notice now presses the button. Before, the notice took the press and nothing happened.
- In the shared browser, a password box in a frame from the same site (a smaller page shown inside the page) is recognized like any other.
- In the shared browser on a phone, a touch that the phone never reports as finished no longer blocks the taps and drags after it. Before, the page ignored them until the browser view reconnected.
- On a phone or tablet, a tap in the shared browser before it shows a page no longer opens the keyboard. Before, the keyboard could come up with nothing to type into.
- When agents' use of a saved login ends, CORSIA now clears more of what that site saved in the shared browser.
- On a Mac, when agents' use of a saved login ends and the shared browser is running without a window, CORSIA now asks Chrome for its list of what that site has saved, and deletes what is on it.
- When agents' use of a saved login ends, a tab of that site that has already closed no longer makes the shared browser close too.
- The shared browser's record of the pages it had open is now also deleted when CORSIA closes the browser.
- An unfinished Chrome download no longer stays on your disk for good. When your computer has no Chrome that the shared browser can use, CORSIA downloads a copy. Before, if CORSIA stopped suddenly during that download, what it left behind, hundreds of megabytes, was never deleted. Now it is deleted when CORSIA next starts, or at a later start if the download is still running then.

### Files

- A project with no folder, such as an old archived one, no longer makes CORSIA refuse every file an agent tries to keep, stop the 7-day cleanup of working folders everywhere, and leave the day a file leaves out of each chat's Files list.
- Keeping something in an agent's scratch folder now keeps just that item (the file, or the folder at the top of scratch that it is in), and each item there gets its own Keep and leave day in the chat's Files list. Before, keeping one thing kept the agent's whole scratch folder. The folder of a script registered to run is now kept while the script is active, and for 90 days after it is paused. Before, the 7-day cleanup of working folders could remove it. Files in an agent's shared and workers folders no longer show a leave day, because no cleanup takes them while the agent is in use.
- The nightly cleanup that removes finished agent code copies no longer waits for the night's reports to finish before it starts. Before, if CORSIA restarted while those reports were still running, that night's cleanup didn't start, and the finished copies stayed until the next night.

### Documents

- Text in a document you have open now stays on screen when the document's file is deleted or moved outside CORSIA, as the message beside it says. Before, when CORSIA next checked the file, or when you left the chat and came back, the page could be replaced by a note that the document is unavailable, and typing that wasn't saved went out of sight with it. Once that message has been in front of you, you can close the document, which lets go of the typing it couldn't save. Before, the document couldn't be closed until you undid that typing.
- Looking at an open document no longer holds up the rest of CORSIA, and a change another program makes to that document now shows even when macOS doesn't report it. Before, CORSIA asked macOS to watch the document's folder: on a busy Mac everything could stop for seconds while that was set up, and a change macOS never reported stayed hidden until you left the document and came back.
- A document CORSIA reports as unavailable while its text is still loading now stays that way until its file is found again. Before, its tab could flicker between the text and the message, loading the file over and over until you closed the tab.
- A document you opened but didn't change no longer says "Saving…" when you leave it and come back to it. Before, leaving it right after it opened saved it again although nothing had changed.
- When a document's file has been deleted, saving it now says so in plain words. Before, the message was the system's own error text with the file's full path on your computer.
- On a Mac, saving a script whose name has an accent no longer adds a version by an unknown editor to its History when nobody else changed it. Before, that could happen if the script was marked as a program that can be run and its accent was stored as a separate character, as some apps do. The saved version also lost that mark; the file itself kept it.
- Agents can now find, comment on and re-describe only the shared documents of their own project and those in your workspace's top `shared` folder. An agent can still review a document it was asked to review, and answer a comment it was sent. The CORSIA agent still covers every project, but in a project set to Local models only, it does so only while its own chat is set to Local only.
- An agent's document and artifact tools now refuse a file in another project. The workspace's own shared folder, a document the agent was asked to review, and a comment thread it started or was tagged in stay open to it. The CORSIA agent still covers every project, except one set to Local models only while it is on a cloud model.

### Comments and suggestions

- A comment you leave on a document while its agent on Claude Code is in the middle of a step that runs several tools is now answered right away even if CORSIA hadn't saved the step's newest tool call yet. Before, the side run that answers the comment could fail to start at that moment, and your comment waited until the agent finished or changed its task, or its turn ended.
- Comments on images now go as soon as they are posted when Deliver immediately is on. Before, they waited until you left the image, pressed Send or paused for two minutes.
- When a task in an agent's plan is sent back for changes, a new comment on the document made for it now goes with the new version of that task. The comment's own task sits right after it in the plan, and an agent already working on the new version answers the comment itself. Before, CORSIA no longer knew which work the document belonged to, so the comment's task could land beside something else, and a separate run of the agent could answer.
- When a comment thread on a document is too long to send to an agent whole, the agent can now read the rest with the step it is given. Before, that step was refused, so the agent had to find the document itself or answer without the missing comments.
- An agent answering your comments is now asked to wrap up as it nears its 30-minute limit, and the agent you work with is told if it runs out of time.

### Email drafts

- An agent can no longer save over changes you made to a draft email, invite or text. It is told the draft changed and has to read your version first. Before, its save could replace your changes.
- When an agent saves a new version of an email draft, the files attached to it now stay attached unless the agent replaces or removes them. Before, they were dropped whenever the agent didn't list them again.
- A calendar invite sent from a mail account other than Google or Microsoft now gives its start and end as an exact moment. Before, it named a time zone that calendar apps couldn't look up, so guests in another time zone, and your own calendar, could show the wrong hour.

### Agents and connected tools

- Connecting an app in Settings › Connected apps works again after a try that failed: Retry, or going back to correct the app's details, now makes a new try. Before, the failed app stayed saved and kept its name, so every later try was refused. An app whose try failed also shows in the list at once, and if another app already has the name, the dialog now tells you to choose a different one. An app you have just connected also shows its name and its Sign in button at once. Before, both could be missing until you reloaded the page.
- A sign-in to a connected app that fails now always shows that it failed. Before, if CORSIA was slow to save its record of the attempt, the app could go back to offering Sign in without saying anything had gone wrong.
- Connecting the agents' GitHub account no longer tells the agent to sign it out when the account may be fine: while CORSIA is still checking it with GitHub, when GitHub can't be reached, when CORSIA doesn't know your own GitHub login yet, or when the GitHub CLI is missing. Before, an agent that followed that advice ended a good sign-in, and you had to enter a new code. It is now told to check again, to ask you to sign in to GitHub on this computer with your own account, or to install the GitHub CLI.
- When a Google sign-in that an agent started fails, the agent is now told the kind of failure: you cancelled, Google refused it, a problem at Google or in CORSIA stopped it, or the account was a different one, already connected or removed. Before, nearly all of these reached the agent marked as cancelled, so it could tell you that you had cancelled when you hadn't.
- When a connected app's tool answers in a format CORSIA can't accept, such as a different one than the tool declared, the agent is now told that the app answered and that the call may already have taken effect. Before, it was told the app was unavailable, so it could repeat a call that had already done its work, or send you to check an app that was running.
- When Agent Safehouse, the program that confines local apps, is missing, too old or can't run, a local app in Settings › Connected apps now says "app didn't start". Before, the app was called "not compatible" and you were told to ask its maker for an update, though it had never run. The same goes for an app whose confinement CORSIA couldn't set up. The reason agents and the log get also no longer says Agent Safehouse wasn't found when it was there but couldn't run.
- A source install that is missing the Google Workspace program its version uses, for example after an update, now downloads it in the background when CORSIA starts, so agents can keep working in Google Docs, Sheets, Drive and Calendar. Before, only the installer got it, and after an update agents could be told the program was missing with no way to fix it. If it is still missing, the agent is now told that restarting CORSIA downloads it.
- When a bot, such as a merge queue, merges or closes a pull request an agent is responsible for, the agent is now told, as it is when a person does it, and an event rule that waits for a merge or a close now sees it too. Before, CORSIA dropped the event, so an agent waiting for the merge went on waiting until its own deadline. Accounts you listed as CORSIA's own are still left out, and a bot's comments, reviews and pushes still wake nobody.
- An event rule that tells an agent when a pull request is closed now does so each time it is closed. Before, if the pull request was reopened and closed again, the rule took the second close for the first one and did nothing.
- An agent whose pull request passed its checks is no longer told that they have no result, and to run them again, because GitHub started the same check twice and cancelled the newer copy.
- When a check script passes or fails a workflow's review step, or gives no result, the agent that asked for the review now starts on that right away. Before, an agent that wasn't busy waited until something else reached it. The agent is now also told when the review doesn't count because the work changed after the reviewer read it, and how to restart it. Before, it was told nothing.
- A review that its check script couldn't settle can now be given back to the same reviewer. The reviewer's next answer is checked again. Before, giving it back did nothing, and the usual way on was a whole new review.
- A script that an event rule starts is no longer skipped when many of its rule's runs are waiting. Each match now waits for its turn. Before, once 50 runs were waiting, later events were never handled.
- An agent that gives work to another agent on Claude Code is now told, with the reason, when that agent fails to start. Before, it could be told nothing and could wait on work that had already stopped.
- When an agent stops another agent it gave work to, CORSIA now looks again for agents that one started while the stop was under way, and stops those too. Before, it looked only once, at the start, so an agent started after that kept working, with nobody waiting for its result.
- An agent that checks on another agent, or stops one, is no longer told that messages are queued for it when only background updates are waiting. Those never start work by themselves, so an agent with nothing to do could look stuck.
- An agent's call that was refused or didn't do what it was asked now shows as a failed call, and a script of yours that makes it gets a failed exit, for these: reading a chat's history or checkpoints when the agent may not read that chat; searching one chat in another project that the agent may not read; a checkpoint that isn't there; moving a chat that isn't there, or to a project that isn't there; a lessons report that couldn't be made; a responsibility file, priorities file or skill that was saved but not delivered to its agent; and bringing over what your other tools know, when that was refused or couldn't start, nothing could be read, or none of the skills you picked was brought over or already here. Before, they showed as done, so the agent could believe they had worked.
- Feedback an agent sends on a document now shows as a failed call when it still can't reach the document's owner. So does an agent's attempt to open a document for you when the file isn't found, isn't the agent's to open, or isn't a document. Before, both showed as done, so the agent could believe they had worked. When a document can't be opened only because you aren't looking at that chat, the agent still gets a link to give you, and the call still shows as done.
- An agent's browser setup steps, such as connecting Google, now show as a failed call when they stop at a step they couldn't finish, at a sign-in page where the agent can use a login you saved, at a step you declined, or on an error. A step handed to you to finish still shows as done. Before, every stop showed as done, so the agent could believe the setup had worked.
- An agent's request to run a command with one of your saved items is no longer refused as if another agent had made it. Before, a valid request could be refused this way, and the same request could work a moment later.
- An agent whose access to your computer is approved while it is busy is now told as soon as it is free. Before, CORSIA tried once more 30 seconds later and then gave up.
- An agent's web fetch refuses the ports CORSIA keeps for controlling its shared browser.
- A workflow step's script, such as one that posts a finished review, now runs ahead of waiting scheduled and event-rule scripts, which can wait a little longer.
- When a script fails or its file changes, the agent that owns it is now told which event rules start that script, and how to keep them working if it registers the script again. Before, the agent was told to register the script again but not that its rules would no longer start it. An agent whose rules already stopped working this way is told once, the next time CORSIA starts.
- When a rule starts a separate agent for a chat's workflow, that agent now starts even if you have switched off the Claude Code or Codex model the chat uses, because the chat itself keeps working on that model. Before, the start was refused and the chat was told its model couldn't be found. For any other kind of model you turned off, the chat can't run on it either, and the message now says the model is turned off. Any other start that names a model you switched off is still refused.
- A correction an agent is saving as a lesson is no longer lost on a busy Mac. Before, CORSIA could run out of time searching its history and drop it.
- An agent's search of chat history now reads and sorts in short steps, instead of one long database read that lasted as long as the search.
- A project's conductor can read chats, and read or change instruction files, skills and agents' responsibilities, except in other projects. It can still see other projects' names and whether their agents are working. The CORSIA agent still covers every project, but in a project set to Local models only, it does so only while its own chat is set to Local only.
- An agent that sits outside any project now sees the CORSIA agent in its list of agents as soon as you have one, and you can tag the CORSIA agent in a comment from that agent's chat. Before, the CORSIA agent was listed there only once it had been given a responsibility, so an agent told to write to the CORSIA agent could find no one to write to.
- An agent's context file or skill that is a link to another file now loads only when that agent may open the other file. Otherwise nothing from that file is loaded, and the link shows as Omitted in the agent's context sheet.
- An agent's knowledge base now follows links by one rule. An entry or a category folder that is a link shows in that agent's searches and lists only when the agent may open what it leads to. A save through a link that leads out of the knowledge folder, or to an entry whose file has a second name elsewhere (a hard link), is refused, and the agent is told how else to save it. If you moved the whole knowledge folder (`memory/kb`) out of your workspace and left a link in its place, these tools now say it can't be used until you move the folder back. Nothing is moved or deleted.
- An agent's search of its knowledge base no longer fails when a matching entry isn't UTF-8 text, and no longer comes back empty when the workspace's path holds a colon.
- A skill CORSIA brings over from another tool now keeps its whole description, which tells agents when to use it. Before, a description longer than 500 characters was cut.
- When an agent looks up what is running on your Mac, your programs whose location macOS keeps hidden now show in the answer. Before, they were left out, and looking one up by its number answered that nothing was running. So do programs whose file was removed, for example by an update; an agent still can't stop those.
- When a notice from CORSIA to one of your agents fails, for example because the agent's model wasn't ready yet just after a restart, the agent now gets it once it is running again. This covers a change to CORSIA's own instructions, a model download that ends after setup, and a new version of the check that counts your corrections. Before, every later try repeated the first failure, so the agent never got the notice.

### Plans and priorities

- The count of decisions waiting on you in an agent's plan no longer includes one whose item the agent has set aside in Later. Before, the plan could say "1 decision" and list none. The decision counts again when its item comes back, and you can still answer it meanwhile.
- When an agent adds a task in front of another one in its plan, or splits a task in two, the new task now lands right beside it. Before, it landed lower down whenever something above had already finished.
- When an agent opens a task from its plan's full history, one that was sent back for changes now opens too, with the feedback it got, how long it took and what it used. So does any task inside it. Before, the agent was told the task wasn't in the plan.
- An agent splitting a task in its plan, or adding a follow-up or a correction to one, is now told beforehand what it may fill in and how long the task's intent may be. Before, it often learned this only from a refused try, and each refusal cost another one.
- When the CORSIA agent, on a cloud model, reads Activity to put it in order, items from a project set to Local models only, or from a chat set to Local only, now come without their title, chat name, project name or the reason given for their place. It orders them by kind, age and place in the list. A project's lead agent on a cloud model reads items from that project's Local only chats the same way. The same words are left out when an agent on a cloud model looks up Activity, a plan or Measurement through CORSIA's API, or asks for the report on agents' lessons; in Measurement that includes the names of workflows, steps, lessons and KPIs. What you see in Activity, in plans and in Measurement doesn't change.

### Setup and updates

- An update that brings a newer Claude Code or Codex no longer takes your accounts away when the download is slow or fails. CORSIA keeps using the version you already had until the new one is ready. Before, every account for that tool showed as unavailable until a download succeeded.
- An update of a large database no longer takes CORSIA for stuck while it deletes an old safety backup. Before, CORSIA reported nothing until the whole backup was gone, which could take over a minute. An update that had worked could then end by saying that the service did not become healthy, and one that deleted a backup to make room could go back to the version you had.
- An update no longer spends minutes checking disk space on a Mac with a large database when its new backup already fits. Before, CORSIA always asked macOS first how much room deleting each older safety backup would free. That could take several minutes, twice in one update, while the notice said the restart was waiting for running work.
- If a restart cannot start CORSIA with its new background-service settings, it puts the previous settings back, and now tries up to 15 times, a second apart, to start CORSIA with them while macOS is still closing the old copy. Before, it tried only once, so CORSIA could stay down until you ran the recovery command it printed. If CORSIA still cannot start, the restart reports the failure as before.
- Start fresh now also moves the data of an earlier install you set up from source into the backup folder when that data is inside CORSIA's own folder, and lists it with the rest before you choose. Before, that data stayed where it was.
- Take over now also stops, before it changes anything, when a provider key written as `export NAME=value` in your earlier install's `.env` file isn't stored in CORSIA yet, and names it. Before, it noticed only keys written without `export`, so you could lose that provider without a warning.
- Running the installer again on Linux no longer asks for your password or downloads the browser when the right one is already installed. If a browser install fails or you stop it, the browser you had stays in place and the next run starts clean. The first run after this update downloads the browser once more.
- When you let CORSIA look for the projects you already work on, the list no longer stops at the 50 most recent folders, and no longer leaves out a folder because you last used it with Codex more than 180 days ago.

### Measurement

- Measurement now prices the part of Claude's prompt cache that is kept for an hour at Anthropic's published one-hour rate. Before, all of it was priced at the lower five-minute rate, so cost read too low. Calls made before CORSIA recorded the two parts keep their old price. A dotted line on the Cost chart marks where the calculation changed, and while that line falls inside the weeks being compared, cost shows "calculation changed" instead of a percentage.
- Usage from model calls that CORSIA hadn't finished recording when it stopped is now all added shortly after it starts again. Before, each start added at most 256 calls, and the rest stayed out of your cost and usage figures until a later start.
- The Models table on the Measurement screen now fits its card at every window width. Before, in a window between phone and desktop size, its last columns could be cut off, and model names beside the chart could break in the middle of a word. Where the table doesn't fit, each model is now a block with one line per task size, as on a phone. The lines between rows are gone from the table and from the list beside the chart.
- The Biggest changes list on the Measurement screen, which agents can also ask for, now takes less work to put together. Before, CORSIA looked up evidence for every finished task, though only a task with a size rating needs it. With many finished tasks on a busy computer, the list could take too long and fail.
- An agent's measures file (`measures.yaml`) can now declare any number of events, attributes and allowed values, a KPI in it can filter on any number of conditions and use any number of keys in `latest` or `first`, and its events can carry any past date. Before, a file was refused over 64 events, 16 attributes on an event, 20 allowed values, two conditions or two keys, and an event dated more than 400 days back was dropped unless the file set `keep_days`, up to 800. `keep_days` no longer does anything, so the next sync of a file that sets it asks for the line to be removed; what is already synced keeps working.
- An agent's measures file (`measures.yaml`) that declares KPIs only is now accepted when its `events:` line is left empty. Before, it was refused unless that line was taken out.
- Renaming or deleting a workflow's folder no longer leaves its agent unable to read any of its KPIs, and the nightly check that sends alerts about them keeps working. Before, one KPI that counts the workflow's runs was enough to stop them, and syncing the measures file from its new folder didn't always help. Now only that KPI reads as not tracked, with the reason, and a sync from the new folder brings it back. A KPI with an empty `den:` could stop them the same way; it now reads as not tracked, and a sync refuses it and says which line that KPI is on.
- A coordinating agent can now read a short form of another agent's KPIs, each with its current and last complete period, when the full answer is too big for it.

### Interface

- Clicking or tapping close to either end of a full-width row now works, for example the arrow at the end of a row in Settings, or a row in Activity, the sidebar, a plan or an email conversation. Before, the row shrank under the press, so a press that close to its end missed it and did nothing, and the arrow on most Settings rows was not part of what you could press.
- Connection, restart and security-audit notices are now compact capsules under the header, in plain words, instead of a full-width coloured bar. What you are reading in a chat stays where it is when one comes or goes, except that a document open at its very start moves down to make room, as before. A long reply you are writing over an image in a low window can still move, also as before. When a security notice follows another notice, its Dismiss comes in a second later, so a double press on Retry can't dismiss the alert.
- Menus, notices, drawers, comment panels and rows in lists now open and close at the pace they were designed for. Before, in the installed app many of them appeared and vanished at once, because CORSIA misread how long each movement should take.
- When a sheet above the message box is open, such as the model list, Escape now closes it and Tab moves through its controls. Before, Escape did nothing and Tab went past the sheet.
- A short message that appears at the top of the window for a moment, such as a confirmation, is now centred over the file you are looking at when the Workspace panel covers part of the space. Before, it sat too far to the right.
- In a project with a pale colour, "Do →" on a task in a chat and "Choose a different supervisor" under a document's owner are now easy to read. Before, they took the project's colour as it is, which could be nearly invisible against the background.
- Dialogs, such as New project, Add model and the ones that ask you to confirm, now give screen readers their title, so you can hear which one opened. Before, most of them had no name.
- The folder list you pick from when you link a repository or choose a project's folder now shows every folder. Before, it stopped at 500 without saying so.

## v0.5.3 — Steadier updates for large databases, fixes for several slow-disk freezes, and a shorter model list

Released 2026-12-23.

### Highlights

- Updating a large database is no longer taken for stuck while CORSIA reads through a large index.
- In several places where a slow disk could freeze the whole app, it now keeps working.
- A chat no longer fails every new message when the end of a checkpoint can’t be saved.
- Only the newest Claude Code and Codex model of each kind stays on; older ones remain in Settings.
- Quitting or restarting no longer waits for a tool a Claude Code agent is still running.
- Two cases where a comment on a document could wait several minutes or longer are fixed.

### Upgrading

- If you are updating from 0.5.1, the first start after this update takes longer than usual, once, while CORSIA upgrades your data. Updating from 0.5.2 has no data upgrade.

### Setup and updates

- An update that upgrades a large database now sees that CORSIA is still working while it reads through a large index. Before, CORSIA reported nothing during that step, so after a minute the update could take it for stuck and go back to the version you had.
- When the disk is too full for an update's safety backup, the update is now refused before it starts and your older safety backups are kept. Before, on a disk where a backup can share space with your data, as on a Mac, CORSIA could count those backups at their full size, delete them, find it had gained almost no room, and still not start. Take over now counts those backups the same way, so it can ask for more free space than before. When older backups do have to be deleted to make room, any that isn't needed for that is kept.
- If Take over fails after CORSIA has started on your earlier install's data, putting that install back no longer needs disk space for one more full copy of its database, on a disk that can clone files, as Macs normally can. Before, it could run out of space and leave no CORSIA running, with the data only in its backup.
- CORSIA now starts on a Mac account whose numeric user ID is 100000 or higher, which accounts managed by a company or school can have. Before, the app couldn't start there at all.
- On the Mac app, the `corsia` command no longer prints “Checkout” and “Dirty state” lines with CORSIA's status. They describe a source checkout, which the app doesn't have.
- Command-line setup with no terminal to answer in now stops with one line that says so. Before, it ended in a Python error.

### Chat

- A chat no longer fails every new message until you restart CORSIA when the end of a checkpoint can't be saved, for example because the database is busy or the disk is full. CORSIA keeps trying until it is saved, and the chat carries on. Stopping a reply just as its checkpoint starts no longer leaves the chat in that state either. A message that is waiting for a checkpoint when CORSIA restarts is now sent after the restart instead of failing.
- Quitting or restarting CORSIA no longer waits for a tool that an agent on Claude Code is still running. Before, CORSIA could stay open until that tool finished. The tool is stopped, the agent picks the work up again when CORSIA next starts, and messages you had queued behind it are still sent.

### Reliability

- Checking which account a request belongs to no longer holds up the rest of the app while the disk is slow. Before, when one request checked its sign-in, every other request, chat update and streamed reply waited for that check, so on a slow disk a single check could freeze everything for seconds. The check now runs in the background, and requests keep working while it runs.
- When your disk is slow to write, CORSIA no longer freezes while it writes a line of its own log. Before, the whole app waited for that line, sometimes for several seconds. If CORSIA crashes or is force-quit, the last lines from just before that can be missing from the log.
- While a reply is being written, CORSIA no longer holds up the rest of the app to read the Focus setting. Before, a slow disk at the start of a reply could freeze every open chat until that read finished.
- Saving a checkpoint in a long chat no longer holds up other saves while CORSIA reads that chat's plan. The plan is now read before the save begins. If the plan changes in between, it is read again before the save, and during the save only if it changes a second time.

### Models and providers

- Only the newest model of each kind from Claude Code and Codex is now switched on, and each is listed once. Before, every version was switched on, and some were listed under two names. The older ones stay in Settings, where you can switch them on, and a model you switch on or off from now on stays that way when a newer one comes out. This applies to your current install too: models you had switched off stay off, and older ones go off even if you had once switched them back on, because CORSIA did not record that. Chats and agents already using an older model keep working.
- A local model on oMLX with a context window above 262,144 tokens now uses all of it, as far as your computer's memory allows. Before, CORSIA condensed the chat as if the model stopped at 262,144 tokens. A model CORSIA installed earlier changes too, the next time CORSIA reads its list of local models. A window you saved for the model still applies. If you had set exactly 262,144 in oMLX for a model CORSIA installed, set it once more after the update.
- An answer from a Claude model you use through an Anthropic API key can now be as long as the maximum listed for that model in the LiteLLM price list CORSIA uses. Before, CORSIA cut it off at 32,000 tokens, thinking included, even on models that allow more.
- Checking that an account's sign-in still works, or reading which models it offers, no longer holds up other saves for as long when you have several accounts of one provider with Roll over when an account hits its limit on, and one of them is at its limit. Before, CORSIA counted every chat's account again for each mix of project, model and account in use, while other changes waited to save. It now counts once.
- An Anthropic API key no longer adds models named only "latest", such as Claude Opus Latest, to your model list. They had no context window or price of their own, so they showed as unavailable and a chat couldn't run on them. The numbered models they stand for, such as Claude Opus 5.6, are listed as before.
- Agents on Claude Code now run Claude Code 2.1.356, its newest final release (up from 2.1.354).

### Comments and suggestions

- A comment you leave on a document while its agent on Claude Code is busy with other work is now answered right away when the agent's last finished step ran two or more tools at once. The v0.5.2 notes said this already worked, but on Claude Code it didn't: the side run that answers the comment couldn't start then, and your comment waited until the agent finished or changed its task, or its turn ended.
- A second comment on a document whose agent is idle is now answered as quickly as the first. Before, the agent wasn't started for a comment that joined a document task it already had, so the comment could wait several minutes, or longer when that task was waiting for a later date.

### Documents

- A save to a file that has History is now recorded while CORSIA is still looking for changes made outside it. Before, on a large, busy workspace, the save could wait 30 seconds for that search and be left out of History, or show later as made by an unknown editor with no reason.

### Activity

- In Activity, what you've chosen or typed on a decision now stays when your answer to an earlier one finishes saving. Before, if you moved on while an answer was still being saved, it could clear the decision you had moved to.

### The shared browser

- An agent you've approved to use your saved login for a site is now told to sign in with it when it meets the site's password page. Before, if it looked at the page first, you got a task to enter the password yourself. You still get that task if the sign-in doesn't go through, or if you have more than one login saved for that site.

### Agents and connected tools

- A call an agent made that was refused or didn't do all it was asked now shows as a failed call, and a script of yours that makes it gets a failed exit, for these: a CORSIA API call answered with an error, or refused because the agent may not read that chat; a status check on a chat the agent may not read; a stop that left an agent still working; a handoff of work to a Claude Code agent that could not start; a refused event rule; a failed check of whether you're in the chat; and a project creation that was refused or failed. Before, they showed as done, so the agent could believe they had worked.
- The skill list agents get no longer cuts the description of a skill you or your agents added. Before, it stopped at 500 characters without saying so, which lost the end of a longer one, where a description often says when not to use the skill. Past the first 40 added skills, the rest are still listed by name only, and a skill brought over from another tool still has its description shortened to 500 characters when it is added. A chat already running gets the full text at its next checkpoint.
- The library CORSIA uses to talk to connected apps is updated to 1.30.0. A tool that declares its result format by pointing to a document outside itself now returns an error to the agent when a result uses that part, though the app has done the work; the fix is on the app's side.

### Plans and priorities

- A workflow step settled by a check script (`settle:`) now settles while the lead agent that registered the script is paused. The check waits only while the plan that holds the step is paused, and runs when that plan resumes. Before, pausing the lead agent held every such step, so a finished review of another agent's work wasn't posted until the lead agent resumed.
- When an agent hands back a review, CORSIA now looks only at the work under review to check that the reviewer had no part in it. Before, it read every task in every plan while other saves waited, which could take seconds on an install with many tasks.
- Plan task dollar figures no longer say "at least" because of a usage-recording failure, a call not recorded yet, or a turn with no measurement on a model with no public API price, such as a local one. Before, any such gap hedged the dollars although the figure was exact. Dollars on a priced or unknown model still say "at least", and the token line is unchanged.

### Measurement

- Measurement's Decisions and tasks for you per outcome no longer counts a task you paused yourself. It counts the decisions agents raise with you and the tasks they block on you. Before, each task you paused raised the figure, for all agents together and for the agent whose task it was. Past periods are corrected too.
- Measurement's Workflows section now counts work sent back as your correction only when you sent it back, and counts each time you asked for changes once, whether or not an agent then recorded a rejection. Before, an agent's own review that sent work back was counted under Your corrections per run, a run's line could say you sent it back, and a request for changes that no rejection followed was not counted.

### Interface

- In the light theme, error messages and other red words are now a darker red that is easier to read. Before, they were pale enough to be hard to make out on a white background.

## v0.5.2 — Set work aside for later, comments answered while agents are busy, and a shared browser that handles sign-in codes and files

Released 2026-12-22.

### Highlights

- Move something in Activity to Later, and a dated item comes back to Today on its day.
- Comments on an agent’s document are answered even while it’s busy with other work.
- After you approve a saved login, agents can fill in the code sent to your connected email or texts.
- Choose file now works in the shared browser, and agents can attach files to websites.
- Use Keep in a chat’s Files list to stop cleanup from removing a file early.
- Agents set to Opus or Sonnet move to Claude Opus 5.6 and Sonnet 5.6.
- Agents challenge what you hand them, unless you called it final or approved it.
- With account rollover on, a chat can switch accounts when a login ends or a model hits its limit.

### Upgrading

- The first start after this update takes longer than usual, once, while CORSIA upgrades your data.
- At its first start after the update, CORSIA replaces the built-in local model server with the new version if the server is idle. If a model is answering at that moment, the old version keeps running until you restart CORSIA.
- After updating, reload any CORSIA browser or phone tab that was open during the update, or it may stop showing some changes as they happen.

### Activity

- Activity's Your tasks now has two parts: Today, and under it Later, which starts closed. The clock button on an item (on a phone, press and hold its row) sets it aside until tomorrow, next week or a day you pick, or with no day, and offers Undo. A dated item comes back to Today on its day; Back to Today in the same menu brings any item back sooner. An agent can give what it asks of you a due day; each item in Later says who put it there or the day it is due. Before, everything waiting on you sat in one list.
- A task in Activity that opens the shared browser now keeps its steps out of the way: the browser fills the pane, and the task sits in a bar at the bottom with Done, its steps hidden until you open them. Before, the steps and Done sat in a large block above the browser.
- A task in Activity whose document you're working through now keeps that document open, with the task's Done, when an agent replies to your comments on it. Before, the reply's own reminder to read the comments took the document, and the task was left as a card with nothing to open.
- In Activity, when a press on a button fails or is refused, keyboard focus now stays in the open item. Before, it went back to the top of the page.

### Comments and suggestions

- Comments you leave on a document an agent owns are now answered even while that agent is busy with unrelated work: the same agent answers them on the page right away, and the document's task shows Working while it does. The short extra run that answers them, a side run, starts even when the agent's last step ran several tools at once and some haven't finished, right after an agent on Codex has saved its memory, or when an agent on Codex with a long session has just been sent something new. The agent can't mark that task done while a comment on it is unanswered, and another agent's comments and reviews now reach it as they're written instead of after a two-minute pause.
- A comment on a line of an open document that is rewritten to unrelated words, by an agent or by a change to its file, now reads as text gone, with its words and the comment kept. Before, it could be stretched across the new sentence or saved on it. A comment you are writing when that happens stays in its box with a note that the text you selected changed. When the old words are still in the new line, in order, the comment stays on them.
- Comments, replies and suggestions on a document now join the agent's one open task for that document instead of each opening a new task, and a new document task goes right after the work it belongs to rather than at the end of the plan. Before, a comment that arrived after the agent had started on the document got a task of its own.
- Accepting or rejecting a suggestion in a document while another suggestion is still being decided now keeps the document read-only until every one of them has finished. Before, the document became editable again as soon as the first one finished, while the other was still being applied.
- An agent that suggested a change to a document can now withdraw its own suggestion by rejecting it, for example when the line it quoted has since been changed, so the suggestion no longer waits for you to reject it. It still can't accept its own suggestion or reject anyone else's. When an agent is refused, the message now names only who can decide: on a document you own, only you. Before, it also named the conductor, which was then refused too.

### Files

- Each chat's Files list now shows the day a file will leave it (for example, Leaves Dec 22) when the file isn't kept or pinned, and lists the files leaving soonest at the bottom. Keep, in a file's right-click or press-and-hold menu, stops the file itself from being cleaned up, while Pin only keeps its row listed after the task finishes. A file or folder that you or an agent kept stays until its Keep period ends, through the 7-day cleanup of working folders and when an archived chat is permanently removed. Nothing else is removed on the day shown yet; the cleanup that does that comes in a later release. A file named in a message you were shown is kept as soon as that message is written, so you don't have to mark it yourself.
- When an archived chat is permanently removed, the files you attached in it, anything in its folder that is yours and any working copy of a registered repository now stay. Before, the chat's whole folder was removed. While a registered repository can't be read, neither that removal nor the 7-day cleanup of working folders removes anything.
- Agents can now keep a file or folder from cleanup with the new keep_file tool, the same Keep you set from a chat's Files list. An agent can keep its own work, the work of agents it started, and any file it is allowed to change in a project's or the workspace's working/ folder, whoever made it. It can't keep what is in the folder of an agent it didn't start. Keeping something inside a folder keeps the whole top-level folder, and the reply names what was kept and the date cleanup could remove it. Before, agents couldn't set Keep themselves.
- A pull request that GitHub no longer has now leaves the file list of the chat that opened it once GitHub has answered not found for it twice in a row, while another pull request in the same repository still reads. Before, it stayed in the list as open, and was asked about again at ever longer intervals, for weeks. When no pull request in a repository reads, none of them leaves the list, since that can't be told apart from GitHub failing or access to the repository being lost.

### Models and providers

- Agents on Claude Code and Codex now run Claude Code 2.1.354 and Codex 0.179.0, the newest final releases (up from 2.1.325 and 0.169.0). Agents set to Opus or Sonnet move from Opus 5.5 and Sonnet 5.5 to Opus 5.6 and Sonnet 5.6. Read-only agents on Codex, such as reviewers of outside content, now start on that version; before, they refused to start on the Codex version CORSIA installs.
- A chat on an account whose login has ended, or that you signed out, now moves to another ready account of the same provider when Roll over when an account hits its limit is on, with the usual "Moved to" line, as it does for a usage limit. Before, it waited until that account was signed in again. With no other ready account, it still waits for the sign-in.
- A chat that hits a Claude Code limit for one model, such as "You've hit your Fable limit", now moves to another account, or waits for that model's reset, as it does for other usage limits, and other models on the same account keep working. Before, each new message started a turn that failed on the same limit until the reset.
- A review an agent runs alongside its work, such as a review of a document, now moves to your next account when the agent's account has hit its limit and Roll over when an account hits its limit is on, the same way the agent's own turns do. Before, the review stayed on the limited account and failed.
- Adding oMLX on another Mac now has an optional API key field, so a Mac running oMLX with a key can be added there and keep oMLX's own model controls, instead of going through the other-provider-by-address form. The key is stored on this computer and is not shown again. A Mac that refuses the add with a 401 or 403 now says oMLX needs an API key (or that the one typed didn’t work) instead of showing the raw status. Once added, the server's settings (Advanced) let you add, replace or delete its key at any time; Save checks a new key with the server first and keeps the saved one if it is refused. When no key is saved or the saved one is refused, its row now says so, with Add key or Replace key, instead of looking like a server that is off or unreachable. A server added this way shows its download progress and cache status.
- Loading a model on oMLX running on another Mac now uses oMLX's own load command with the access you gave CORSIA for that server, which can be a sub key from oMLX's settings, the same way unloading already did. Before, a load needed oMLX's main admin key and failed with a sign-in error otherwise. Loading and unloading now work only when that server offers oMLX's load and unload commands and accepts that access; otherwise the load or unload fails.
- The built-in local model server is now oMLX 0.8.8. It adds Qwen4 support (oMLX loads a Qwen4 model only with its Trust Remote Code setting on, which is set in oMLX, not in CORSIA), several models decode faster, and long prompts that fit in memory are no longer refused. It also fixes three security advisories in the model server. DFlash draft models now load as 4-bit unless you change that in oMLX, and model recommendations now include oMLX's mlx-community builds.
- Your agents can download any model for CORSIA's built-in local model server and adjust its settings, so you don't have to do it by hand.
- Unloading a local oMLX model while it is answering a request no longer says the unload failed. The answer it was writing is cut off, as before, and the model then shows as unloaded. Before, CORSIA reported an error although oMLX went on to unload the model.
- Switching a chat's model, or a turn ending while a switch is waiting, no longer reads through every reply and tool step in the chat to find the messages the switch affects. Before, in a long chat that search could hold up saving in every other chat until it finished. The new model still gets the same conversation as before.
- A model you use through an OpenAI API key now keeps the price, context window and abilities CORSIA already knew for it when the public price list can't be downloaded or doesn't list it. Before, that refresh reset its price to $0 and its context window to unknown until a later refresh found it.
- A project conductor can no longer load or unload a local model through CORSIA's API tool; it is told to ask the CORSIA agent, by the name it goes by on your install. Loading and unloading from Settings is unchanged, and a project conductor can still stop or start a local model server.
- Agents can now see how busy each local model server is — the requests it is working on and those waiting — in the model list they read before starting work, so they can tell whether it has room. A listed server whose status leaves out one of those numbers says so instead of guessing. Nothing changes on screen.
- Agents can read back a local model's saved oMLX settings, such as its reply limit (max tokens) or idle unload time, from the same address they already use to change them. Before, they could change these settings but not check what was saved. Nothing changes on screen.

### Chat

- A decision you open from a chat's plan now opens as a tab beside that chat, and you answer it there; on a phone the plan sheet closes so the decision shows whole, and once you answer, its row leaves the plan. Before, it switched you to Activity. A decision raised by work two or more levels below that chat's own steps still opens in Activity.
- A message an agent had picked up when CORSIA shut down, but that CORSIA had not yet begun handing to the agent's model, now runs when CORSIA starts again. Before, the shutdown could cancel it, and it was never answered. A message caught while it was being handed to Claude Code or Codex may still not be sent again, so look for an unanswered message after a restart. Stopping the agent yourself still cancels the message.
- A message or event waiting for an agent on Claude Code or Codex when CORSIA starts, for example after an update, now waits while CORSIA downloads a new version of that program, then runs. Before, it could fail in those few seconds and not be tried again. If the download fails, it still shows as failed.
- A chat on Claude Code no longer stops with an error when CORSIA saves a checkpoint while its own tools are still connecting. It now waits for them, within the same 30 seconds a checkpoint already allowed, and stops only if they fail or that time runs out.

### Documents

- A document you have on screen now shows a change made to its file outside CORSIA (by a shell command, git or another app) as soon as the file is saved, and a document in a tab you aren't looking at catches up when you look at it again. If the file is deleted or renamed that way while the document is open, the document says so and keeps your text, and the notice goes once the file is back. Before, the open document kept showing the old text with nothing to say it had changed.
- A document you're typing in while it's disconnected no longer moves with each key you press. The line saying your changes aren't saved now shows only when they really aren't (the copy kept on your device failed, or a save has been stuck for more than 2 seconds), and shows at once when they aren't; any other connection message stays for at least 2 seconds instead of flashing. Before, that line changed its wording and height with each key you pressed. Activity also no longer fails to load while an email draft is being typed in.

### The shared browser

- Choose file on a page in the shared browser now works: your own device's file picker opens at once, and where your browser won't open it straight away the pane offers Choose file (or Choose files) instead. What you pick is attached to the page. Before, pressing it did nothing.
- Agents can attach files to a website's upload field in the shared browser, with the new browser_upload tool. An agent can attach only files it can already read in its own work, and only to a field in the page itself, not one inside a frame from another site, so the site its reply names is the one that receives them. The reply names each file, its size and the site. If the page changed before the files were attached, nothing is attached and the agent is told to check the page again.
- Agents can now finish a sign-in that asks for an emailed or texted code. After a saved login you approved is filled in, the agent finds the site's new code for that sign-in in your connected mail or texts, reads it and fills it in. If the sign-in was interrupted, or the agent can't tell which code is the right one, it leaves that step to you. Before, agents were told to leave every code to you.
- On a phone, a field you tap in the shared browser now slides up above the keyboard, so you can see it while you type or paste, and a tap on a page button after typing now lands instead of being lost. While the keyboard is open, the notice asking you to enter your password steps aside and comes back when the keyboard closes.
- A sign-in in the shared browser that asks for a texted code next now offers to save your login. Before, the offer was dropped whenever the agent's first step on the code page was handing that page to you.
- When an agent starts the shared browser, it now gets a blank page instead of the pages the last browser had open, which could be another agent’s, such as a half-filled form. Sign-ins are kept.
- A saved login now fills sign-in forms CORSIA used to refuse: ones that don’t say how they are sent, as many single-page apps’ forms don’t, and ones whose field names tripped up the check. A form that says it puts what you type in the page address is still refused.
- After you decline to sign in on a page in the shared browser, the agent can now open a different address or close the browser, and is told not to ask you to sign in there again unless you say to. Before, everything it tried there was refused, closing the browser was refused the first time, and it could only stop. Nothing else runs on the page you declined; if the agent later opens that sign-in page again, you are asked again.
- On a computer, text your own computer inserts into the shared browser without a key press (such as a code your Mac fills from Messages, or a keyboard suggestion) is now sent to the page; before, the shared browser threw it away. Filling in your saved logins is unchanged. Whether your Mac offers a Messages code in the shared browser at all has not been tried on a real Mac yet.
- When CORSIA can't confirm on a Mac that your installed Chrome is genuine, the agents' browser now starts signed out for that session only, says so, and leaves your saved sign-ins untouched for the next one. Before, it opened them in a different copy of Chrome, which could delete all of them.
- When agents' use of a saved login ends, any tab in the shared browser with a part from that site, such as a sign-in box inside another site's page, now closes too, and what was typed in it is lost. Other tabs stay open.
- When agents' use of a saved login ends, clearing that site's sign-in from the shared browser can no longer leave the agents' browser stuck so it stops answering, and no longer closes the browser when every tab showed that site: one blank tab stays open.
- On Linux, when an agent's approval to use a saved login ends, whether you revoke it, it runs out or it ends any other way, the agent's open browsers are now signed out of that site and its pages there close. Before, they stayed signed in until the browser closed; on a Mac this already worked.
- An agent in the shared browser can now open a different address while a sign-in page is showing. Before, the password guard stopped it and asked you to sign in on the page it was leaving, under that page's name. What you typed on the sign-in page is still never shown to the agent.
- An agent filling in a field in the shared browser while you have it open, such as an amount the site turns into $325.00, is now told the site changed what it typed and checks what the field holds. Before, it was told the field didn't keep the value, although the field showed the amount. And when a site's number field built as its own component announces, as the agent types, that it read what was typed as empty, such as "$325" in a field that takes only digits, the agent is told the field didn't keep the value. Before, it was told the fill worked while the site held the amount as empty. A field that doesn't announce its value this way is not checked.
- With the shared browser open on your screen, an agent’s click now opens dropdowns and menus that open as the mouse button goes down. Before, they stayed shut.
- Saving a login from the shared browser now saves the one the offer showed you. If you signed in again just before pressing Save, that Save no longer stores the newer login; the offer for the newer sign-in appears instead. Before, the newer login was saved while the pane said the first one was saved.
- Sites the agents' browser opens while its window isn't shown now see a 1920×1080 screen, the size of an ordinary desktop display. Before, they saw 800×600, which no desktop display has. Pages still lay out at the same size as before. On a Mac, a site that asks for the browser's full version, the macOS version or the processor type now gets them on every tab, popup and frame, as from Chrome with its window shown; before, they were blank. Reading them added 0.43 seconds to each start of the browser, measured on an idle Mac.
- A browser the agents used, or a command left running in the background, no longer keeps running in part after CORSIA stops it. Before, a helper that ignored the first stop request could stay, using the processor, and the next browser on the same saved profile was refused, naming a process that no longer existed.
- When an agent's copy of a saved browser closes, it no longer writes its older cookies over ones the saved browser has changed since the copy started. Before, on a site that allows one session per account, that could sign the saved browser out.

### Agents and connected tools

- Agents now question what you hand them, however finished it reads, unless you called it final or approved it: whether it is the real problem, and whether your fix is right. They say first what they will challenge, settle it themselves and bring back the result, leaving only your calls, each with their pick. Before, their instructions told them your words were the spec.
- An agent you correct now triages the correction, finding the decision that went wrong, before it fixes the work. Before, its instructions and the correction note told it to fix the work first and look for the cause afterwards.
- Agents can now choose how hard a worker thinks when they start one, from the effort levels that worker's model lists, and the worker keeps that level on every later turn. An agent that names a level the model wouldn't run as named is told which levels it can use, and nothing is started. Leaving the level out changes nothing.
- Agents on built-in models, such as a local model, no longer stop long work after 200 tool steps with "I reached the maximum number of tool call iterations", and neither do their reviews, memory saves or side runs. A run now ends when it finishes or is stopped, the same as on Claude Code and Codex.
- Agents on Claude Code no longer see "No response requested." as if they had written it when CORSIA rebuilds their conversation in the middle of a task, as it does after a checkpoint. Claude Code added that line itself, and an agent could take it to mean the work was over. The line can still appear when an agent picks up a task that was cut off because CORSIA itself restarted.
- An agent waiting for a pull request's checks is now told when they finish if some had finished before CORSIA restarted or updated and the rest finished during it. Before, that news was lost and the pull request sat until someone looked at it.
- An agent reading, editing or searching a path that doesn't exist is now told the file or folder wasn't found. Before, it was told the authorized path had changed, and kept retrying the same path.
- Agents can now delete text with edit_file or multi_edit by passing an empty replacement for the matched text. Before, such a deletion was refused as an invalid host action.
- An agent's file edit that changes nothing because the text to replace appears more than once, and an agent's attempt to read a locked or damaged PDF, now show as failed calls. Before, they showed as done, so the agent could believe they had worked.
- A connected app's answer that starts with the word "Error", such as a log line or an issue title it returned, now shows as a successful call. Before, any such answer was shown and recorded as a failed call. An error the connected app itself reports still shows as failed.
- A web search or web page fetch that fails, such as a refused search key, a network error or an address that isn't http or https, now shows as a failed call, and a script of yours that calls it gets a failed exit. Before, it was shown as successful.
- File searches (glob and grep) whose results start with the word "Error", such as a file named Error.log or a folder named Errors, now show as successful calls. Before, they were shown and recorded as failed calls. A search that fails still shows as failed.
- Google Workspace commands from an agent that CORSIA refused or couldn't run, a Messages tool used on a computer that isn't a Mac, a GitHub CLI install that failed, and a sign-in for the agents' GitHub account that failed, couldn't start or gave no code to enter now show as failed calls, and a script that calls them now exits with 1. Before, they showed as done. A Google Workspace answer that starts with the word "Error", such as an exported sheet, no longer shows as a failed call.
- Shell commands whose output starts with "Error" are no longer shown as failed calls.
- Requests for a checkpoint from an agent that were refused or failed, such as one with too little new work since the last checkpoint, now show as failed calls. Before, they showed as done. A request made while a checkpoint is already in progress still shows as done.
- An agent told that none of your saved logins matches the site it named is now also told the site to name, with the usernames it may use there, or the site it checked when it may use none there. When no sign-in page could be read in the browser, it is told to open the sign-in page and try again; when the sign-in page or the frame holding its sign-in fields isn't https, or those fields are split across more than one frame, it is told that trying again there lists nothing more. Before, when a page's sign-in form came from another site, the agent was shown the username it had asked for but not that site, so naming the page's own address kept failing and the sign-in came back to you; and with no sign-in page open, it was told it may use no saved login on the page's site.
- A skill CORSIA couldn't bring over from another tool because something went wrong adding it can now be tried again without asking you for permission again, until an hour after CORSIA read your other tools. Before, when every skill in that try had failed, trying again was refused as already installed, though nothing had been.
- A repository pinned to a branch keeps working when a tag has the same name as that branch. Before, it was treated as being on the wrong branch, and a repository linked while such a tag existed showed its pin as "heads/main" instead of "main". A pin saved that way is corrected to the branch name the next time CORSIA starts.

### Plans and priorities

- A task that is waiting on something its agent set, such as a deadline, now stays open when its comments or its review are settled. Before, that wait made the settlement fail.
- A workflow's review step can now be settled by a check script (`settle:`). The script is given the reviewer's thread and every model and effort its own turns ran on for that review, as CORSIA recorded each call (side runs such as a checkpoint are left out), so a project's script can refuse a pass from a reviewer below the bar its review step asks for. The measurements the script prints count for its workflow: for the agent that owns the workflow folder the script is in, and that workflow's version. A script can't record any other agent's measurements.
- An agent asked to review a workflow step now gets a task of its own for the review, so its verdict has a place to be recorded and the cost of the review is counted on it. Before, it got no task.
- Closing or archiving several plan tasks at once no longer holds up other saves for seconds on an install with many registered files. Before, saving each task's change searched the whole list of files agents had registered, and other changes waited to save until it was done.
- In a row's menu of actions, such as a task's in a plan, the arrow keys now reach every action, including one you can't use right now, which stays dimmed and does nothing when chosen. Pressing it no longer flashes as if it ran, and the same holds for any other control the app marks as unavailable while leaving it reachable by keyboard. A screen reader names it as unavailable. Before, the arrows stopped at the first unavailable action, and the actions below it could be reached only with Tab.

### Email drafts

- A draft an agent saved for you to send (an email, a calendar invitation or a text) now keeps its file, and an email keeps its attachments, for as long as the draft waits for you. Before, the 7-day cleanup of working folders could remove them, and the draft in Activity then said its file was missing. Once you send or decline the draft, or the agent withdraws it, the usual cleanup applies.

### Security and approvals

- Bundled Git is updated to 2.53.1, a security release.
- When an agent holds host access, the reviewer that checks its shell commands now refuses a command that would change your instruction files: the files in a context or shared/standards folder of your workspace or a project, and the ones you own in an agent's folder. It points the agent to its file tools, which check who may edit a file. Before, a command run with host access could change these files with no edit-permission check.
- An agent's shell commands can no longer change the instruction files in your workspace's and projects' `context/` and `shared/standards/` folders, the other instruction files your workspace is set to load, or the files you own inside an agent's own folder; the refusal sends the agent to the file tools, which check who may edit the file, or to suggest the change on it. Before, file tools refused those edits but a shell command could still make them.
- Instruction and standards files now each have a recorded owner. Changing one of these files to an owner who isn't allowed is refused with a one-line reason. The Owner picker on these files offers only you and the agents allowed to own them; a refused pick refreshes the list.
- A saved login or saved item is no longer filled into a form if any of the form’s buttons would send it to another site.
- A failed script’s saved error, and the error lines CORSIA logs for a connected app that runs on this computer, no longer keep part of a private key.
- The sheets that ask whether an agent may use one of your saved logins or saved items, and the ones that show access an agent already has, now open like the app's other sheets: what the sheet is for at the top, with Done beside it, then the agent's name in full. "Needs approval" no longer shows inside these sheets.
- A lesson an agent proposes for a whole project or the workspace is no longer posted as a GitHub issue from a chat or project set to Local only, from a chat that was once in such a project, or in a repository that isn't private. It stays with the agent instead. An issue that is posted no longer includes the chat's ID. Before, neither was checked.
- The address GitHub and other services send events to no longer shows CORSIA's start page when opened in a browser; it answers not found, so the page can't be reached from the internet that way. Events still arrive as before.
- Something CORSIA writes to its log while a connected app's sign-in secrets are known to it can no longer freeze the work that wrote it. Before, a log line written at the wrong moment could wait forever, and that work stopped responding.

### Setup and updates

- The update offer now lists a release's few highlights under What's new, with a Full list of changes link that opens the whole list in your browser, when the release has highlights. Before, it listed up to 50 of every change in the release, then how many more.
- The update screen no longer shows an update as stuck, or offers to start CORSIA, because your screen turned off or you left the app during the restart. When you come back it carries on from where it was, then shows how the update really ended. Before, the time you were away counted as CORSIA not answering. A restart that is really stuck still says so, after the same wait with the screen on.
- Update details in Settings, for an update that failed and was undone, no longer say the failure could not be recorded or that the update didn't start. They now say only which version CORSIA went back to, after the reason. Before, both lines could be wrong: the version you went back to records the failure itself, and the update had started before it failed.
- An update on an install with a very large usage history now does much less work on its database before CORSIA starts. Before, a small change to how that history is looked up re-checked all of it, which could take longer than an update is allowed, so CORSIA went back to the version it had and the next try could end the same way.
- An install that runs from a source checkout can update again after an update fails once its new version is prepared but before CORSIA restarts. Before, the prepared version was left behind, so Update said an update was ready and waiting for a restart although the attempt had failed, and the next update was refused.
- An install that runs from a source checkout now finds updates when a tag has the same name as its branch. Before, its update check said it could not reach the remote and offered nothing, or, when the remote had such a tag, said it was up to date when it wasn't.
- An install upgrading from a much older version whose database upgrade fails partway now keeps its database exactly as it was, so the next start can try again. Before, some new tables could be left behind, and the next start could fail because they already existed.
- When CORSIA finds a backend that is running but not answering, Start now leaves it alone and tells you to use Restart. Before, it could replace the backend or report a start that never happened. If CORSIA cannot find the process to stop, restart now fails and tells you to stop it by hand; before, it could report a restart that never happened.
- A source install started with `corsia start` and no background service now keeps the previous run's backend log as `backend.log.1` beside `backend.log`, so the error from a start that failed is still there after the next start. Before, each start emptied the log. Only the latest two runs are kept. The desktop app is unchanged.
- A first chat with CORSIA, on a new install, now opens by itself even if a request fails while the app first loads or as setup finishes: it tries again the next time the chat list updates. If you pressed New Chat, opened another chat or started typing a message in the meantime, that stays. Before, after one failed request that chat stayed closed until you reloaded or opened it yourself.
- Setting CORSIA up from work you already have now follows the same setup steps as starting fresh, and agents setting up a project write its instruction files to one standard.
- CORSIA’s service log no longer grows without limit: it now starts a new file at 64 MB and keeps one older one. At the first start, a larger old log is cut to its last 64 MB.
- A freeze that leaves the app not answering now writes, in the service log, every thread's stack and the ten programs holding the most memory at that moment, to help find the cause.
- Most failure messages the app writes itself now say “Couldn’t”, instead of a mix of “Couldn’t” and “Could not”.
- Updates are no longer refused for lack of disk space when the safety backup would fit. On a disk where that backup can share space with your data, as on a Mac, it needs little room of its own; before, the check asked for room for a full second copy. When there really isn't enough room, the free space shown is now what the disk has; before, it also counted older backups that the update would delete.
- An update that runs after an earlier one failed because the page and CORSIA were on different versions no longer shows that earlier failure as its own. Before, if you hadn't reloaded the page in between, it could say Update failed while it was still running, or as soon as it finished.
- In Settings → System, the button that signs you out now reads Sign out, like its row, and the row says it signs you out on this device. The message shown when CORSIA can't verify your sign-in names Sign out too, and the model picker's label reads Select model. Before, the button read Log out.

### Measurement

- On Measurement, charts no longer write "low n", "too few", "not recorded" or "today so far" under each bar, where the words ran into each other. A small cross marks a day or week whose value can't be shown, and the legend says why once, as it already does for hollow and dashed bars. The legend now lists only the bar colors the chart uses. A hollow or dashed bar now stays visible when its value is 0.
- On Measurement, the key figures row keeps its height while Days, Weeks or a new scope loads, so the charts below no longer drop and jump back; the row still shows no figure until the new one arrives. Every control on the page, and the app's standard buttons and menu items everywhere, now show the app's own focus mark when you reach it with the keyboard, instead of the browser's; the scope search shows the same focus mark as every other text field.
- On Measurement, the API-equivalent figure for Codex work (what its tokens would cost at OpenAI's published API prices) now counts the tokens OpenAI writes to its prompt cache at OpenAI's published cache-write rate, as Claude Code work already did; for a model whose cache-write rate OpenAI doesn't publish, those rows are left out of the figure and counted as not priced, rather than guessed. Before, CORSIA counted them as ordinary input at OpenAI's lower input rate and showed Codex cache writes as zero. What you pay for Codex is unchanged, and rows recorded earlier are unchanged.
- A workflow run that used both local and cloud models now shows the cost of its cloud calls, marked with an asterisk as partial. Before, its cost was blank.
- On Measurement, a workflow’s average cost and time per run now leave out runs that did no work, and a run a helper did for a step of a different workflow now shows its cost instead of leaving it unknown.
- On Measurement, every card that fails to load now shows the same error line with a Retry button.
- Document reviews are now counted with their cost in Measurement's cost figures, like an agent's own work. Before, their model calls that used cached tokens showed no dollars, so what they cost was missing.
- Chat naming's model call is now counted in Measurement's token and cost figures, like an agent's own model calls. Before, the call that names each new chat left no usage record, so its tokens and cost were missing from every total.
- A read of your usage, cost, activity or agent logs now stops at its time limit and says it ran out of time. Before, a read of data not already in memory could run well past its limit.
- A measures file (`measures.yaml`) may now declare KPIs only, with no events of its own, when every KPI reads an event CORSIA already records, such as `document.comment.posted`, so an agent can be woken by a weekly line over those events. Before, a file with no events was refused. A file with neither events nor KPIs, or a KPI over an event nothing records, is still refused, and the refusal says what to declare instead.
- A measures file whose KPI has a field CORSIA doesn't know, or an `alert`, `better` or `review` value it can't use, is now refused with the line and the allowed values. So is a KPI set to alert with no `review` or `better` line. Before, the file was accepted, and an alert written wrong never fired. A file accepted earlier isn't checked until it is synced again.

## v0.5.1 — Activity as your to-do list, plans in the order you set, steadier comments and a safer shared browser

Released 2026-12-08.

### Highlights

- After updating, sign each Claude Code and Codex account in again in CORSIA; chats on that account wait until you do.
- Activity is your to-do list: everything waiting on you in one ranked list, each item opening beside it.
- Plans run in the order you set: drag to reorder, and the agent is told.
- Saved logins agents can use: Keys is now Credentials. Save a login once, set its Access, and agents fill it in on the shared browser.
- Email drafts open as emails, with Send now and Don't send.
- Comments stay on their text when it's edited, and text files keep a history you can restore.
- Accounts that are failing never show as ready, and work is spread across your Claude Code and Codex accounts.
- A safer shared browser and a shorter first run.

### Upgrading

- After this update, every chat that runs on your existing Claude Code or Codex account waits until you sign that account in again in CORSIA, automations and reviewers included; if many agents share that account, they all wait until then. Each Claude Code and Codex account now has its own CORSIA sign-in, so signing in or out of `claude` or `codex` in a terminal no longer changes the account CORSIA uses.

### Activity

- Activity is now your to-do list: everything waiting on you (documents to approve, decisions, steps only you can do, messages waiting for your yes, and replies to your comments) in one list, in the order the project's conductor sets (CORSIA's outside a project), each with why it is there. The top item opens beside the list, in the same pane a chat uses, with its control at the bottom; once you act, the next item opens, and Next moves on without acting. On a phone the list and the open item take turns, with your place and Next in the app bar. An item that comes back to the list is ranked again. Documents opened here no longer add tabs to their chats. The old Continue, Needs you, In progress, Waiting and Complete sections and the Measures button are gone; Measurement stays in the sidebar.
- Activity keeps the item you're reading and your comment draft in place when the list changes, and tells you when it is no longer waiting on you.
- Activity lists each approval an agent is waiting on to fill in a saved login or saved item on a site, in Your tasks. You approve or reject it there with the same choices as in the chat, and it leaves the list when you answer.
- Activity opens a shared-browser task in the asking chat's browser, even when no page is open in it yet, and uses the chat's compact document header on a phone.
- Activity opens review documents even when they no longer appear in the asking chat's files.
- Activity orders new items roughly by urgency until its agent sets their order.
- Activity refreshes quickly again however many documents and comments you have, reading only the documents you commented in, and keeps one refresh open at a time, so a comment or other post from a phone over remote access is no longer held waiting for a free connection until it fails.
- Activity separates your tasks from document reply notifications, groups replies by document, and lets you mark them read there. Each notification names its document by its title rather than its file name, and its count and the bar count only the replies to your comments; marking a document read there still clears all of its unread items, not just the counted replies. Decisions and messages to review are now in Activity instead of above the chat input; Activity also tells you when the list may be out of date.
- Activity shows email drafts waiting for you in Your tasks, where you can open and send them.
- Activity shows instructions for tasks assigned to you.

### Email drafts

- Agents send a saved email, invite or text draft themselves, without waiting for a reply from you in chat; a draft changed since it was saved still isn't sent.
- Email drafts have Send now and Don’t send buttons: one click sends the draft exactly as you see it.

### Plans and priorities

- A failed workflow step now closes only work that depends on it; independent work stays open.
- A plan row for work handed to a helper reads Working only while the helper is on that step, in the plan and in Activity, and a plan refuses moving such a task to Later while its helper is still on it. A phase opens only when it holds moving work or something for you; a phase holding only waiting steps stays closed, though a step whose helper has stopped still opens it. Before, parked work could read Working and waiting phases opened.
- A plan step waiting on a delegated worker whose input is held for its account no longer says "Its account is ready" when the account has only been signed in; it now says the account is signed in.
- A plan's size warning now counts only its top-level work; before, every step under a piece of work counted, so a plan organized into steps could read as too big.
- A plan's tasks can now be put in the order you want: drag a task (press and hold on a phone), or use Move up, Move down or Move to top in its menu. The plan's agent sees its plan in that order as its priorities and is told when you move something.
- A review step in a workflow that you handed to an agent now closes once the reviewer that agent started reports back, and the agent no longer asks you about it; before, the step could stay open for good and the agent still asked you.
- A reviewer an agent starts for a workflow step now begins from the step's check and what was asked, taken from the plan; the author's message follows as a note on where the work is, so the review is not shaped by how the author describes the work.
- A task assigned to you keeps its Needs you look when its agent sets its own check-back, and a check-back no longer counts as waiting time on it. Dependencies, blockers and other holds still defer it; while a plan is paused, the task still reads Needs you, but what it asks of you waits for the plan to resume.
- A workflow step can now hold tasks of its own.
- A workflow step where you approve the result now reaches you as a review you answer; before, the agent could ask in chat and mark the step approved on your reply, so your answer was not counted.
- A workflow's review step is now settled by its reviewer's own verdict: a pass accepts it, and a fail sends it back to the agent running the workflow with the findings, keeping the run open until that agent has weighed them and restarted the review with the same reviewer.
- A workflow's review step now settles only from a worker that has seen none of the work it checks, and the agent running the workflow can no longer fail its own review step: it sends the step back instead. You can still settle any step yourself.
- Agents can now move a plan task under another task, and edit or close several tasks at once.
- An agent can no longer start a task of its own while ready work ranks above it in its plan: the start is refused and names the item to start first or to reorder. Your starts, a conductor's and a delegating agent's are never refused; before, the order was only guidance.
- An agent can now end a workflow run it no longer needs, or skip an optional step that runs another workflow, with one close and a reason; before, the run's required steps left it stuck open on the plan.
- An agent that keeps a workflow is now told to split it when it has grown too long to read in one pass: a part other work also needs, or a different kind of work, becomes its own workflow that a step runs.
- Conductors and the CORSIA agent now hand work to the agent that owns it, as a task in its plan, instead of doing it themselves, and message that agent only when the work outranks what it is doing. They can also pause and resume agents and re-order the tasks in their plans.
- On a touch screen with a wide window, such as a tablet, the message box no longer covers Won’t do on a task for you.
- Opening a finished workflow step in a chat's list of completed tasks shows where it sits in the plan and Open in plan, no longer the instructions the agent followed for that step.
- Plan task details no longer show a token count of zero when nothing was used; an incomplete recording still says so.
- Plan task details now show the reading of the goal the task works under and what done means.
- Plan Working and Waiting timers now account for the difference between your browser's clock and the main computer's.
- Tasks an agent has parked in Later no longer show as needing you.
- The plan chip at the bottom of a chat on a phone now turns orange when that chat's plan holds something for you, the same mark the chat carries in the left menu; pausing that plan clears both.
- When an agent's timed permission to use a saved login ends (expiry, revoke, or the login is deleted or out of date), the agents' browser closes that site's tabs and signs out of it; revoking an always-allowed login does the same.
- When you approve a workflow step with a long name, an offer to hand future approvals to the agent now fits its task's title and shows the full names below; before, creating the offer could fail your approval.

### Comments and suggestions

- A click on a comment highlighted in a table or diagram opens its card and keeps it open; before, it could close again at once. Clicking it a second time no longer sends your next typing to the top of the document.
- A comment box with more text than room now scrolls its own text and keeps the whole line you are typing in view, with who gets the comment and its Comment or Send button; a long unsent comment opened again shows its last line. Before, a box squeezed on a phone showed its first lines and cut off the one being typed.
- A comment box you are typing in no longer closes when the document changes under it, such as when an agent rewrites the file above your text; it closes only when you scroll it away yourself.
- A comment card in a document no longer hides behind the Workspace panel: with the panel open, the card sits beside its text. On a narrower window, the panel sits beside either the chat or the document instead of squeezing both. A reply you are writing keeps its text and cursor when you open or close the panel.
- A comment card in the margin now appears once its place is ready, instead of flashing in the wrong place first. A new comment's field takes focus then, unless you have moved to another field.
- A comment card resting in a chat's margin now shows the same short preview a document's does; before, a long thread filled the margin and an unread answer had no mark. Pressing it still opens the whole thread.
- A comment list full of comments and long threads now stays usable on a phone and a computer: Accept all stays at the top while the list scrolls, a long thread shows a replies row and opens whole with Back, unread comments and replies always show in full, and nothing inside a comment card scrolls on its own, the reply field included. Before, controls could sit off screen and text was cut off inside small scrolling boxes.
- A comment list on a phone now grows, settles or closes when you drag anywhere on its top row, not only on the small grabber; a press on a button in that row still just presses the button.
- A comment list on a phone now shows its Open and Resolved switch, with their counts, beside its title instead of in a row of its own, and while the keyboard is up its footer and Accept suggestions scroll with the list, so more of the list stays in view as you type a reply.
- A comment on a live document now attaches while someone else keeps typing elsewhere in it, on text and on image regions; before, it could fail with "The document changed before your comment could be attached" until the typing paused. It is still refused when the text you selected itself changed.
- A comment on an image, or on any text, that the server refuses now says why in its box in a document that is not live, as it already did in a live one, and a refused image comment names the image by its folder and file name instead of a path on your computer.
- A comment on selected document text still posts when an agent edits inside that text before you press Comment, and is anchored on what remains; you are asked to select again only when the agent removed all of it.
- A comment or reply sent from a document pane left open after the document was promoted to a new location now lands on the document's current location with its earlier comments, and every comment saved on an earlier location moves there once on upgrade; before, it could be saved where no pane listed it. When a comment or reply on selected text, on an image or in a thread is refused because its document no longer takes comments, the app now shows that reason and keeps your draft, and does not offer to try again.
- A comment or reply that arrives while its thread is open, in chat or in a document, is now marked read when you close the thread, by Escape, a click outside, picking another thread, closing the popover or sheet, or switching to another chat or document; pressing an image comment's number disc marks it read, as pressing its card does; and a press on a link in a comment card, or one that ends a text selection, no longer marks it read. Hovering over a suggestion's text now only rings its card, instead of opening it and moving the margin. In chat, a press anywhere on the transcript away from a highlight or margin card, message actions included, now lets go of the picked margin card, as a click outside does in a document. Before, a reply that arrived while the thread was open stayed unread after you left it.
- A comment or reply you pressed Comment or Send on that didn't post now goes again on its own, reading Sending…, when you open its document, image or chat, when the connection comes back, or when you return to the app, and it is never posted twice. Its box opens on its own text; if that text is gone or could be more than one place, the box opens with no place, keeps your words and says why. Words you typed but never sent come back in place and are never sent for you.
- A comment posted while the app is busy with other requests, as on a phone reaching CORSIA remotely, now waits up to a minute for its turn to be sent instead of failing after 12 seconds without being sent; a server that never answers now takes up to 3 minutes, not 30 seconds, to say it couldn’t confirm the comment.
- A comment reply field stays on screen after you jump to it on a phone and as you type at the end of a reply in a short popover, so Send stays in reach; an unread long comment in the margin shows whole instead of behind Show more; and Escape inside a thread in the comment list goes back to the list. Before, the field and Send could sit off screen, and Escape closed the whole list.
- A comment sheet on a phone that opens short, to leave the text you tapped in view, now grows to full height when you pull its grabber up, and stays there until you close it; the page does not move while you pull, as it grows, or when the keyboard opens. A comment in a tall table row or a diagram keeps only the row's top line in view, so its sheet no longer opens short. Opening the navigation on a phone now covers any open drawer or sheet until the navigation closes, keeping its place and any draft, so it no longer sits over the navigation's rows; Back or Escape closes the navigation first and brings the drawer back as it was.
- A comment stays on its text when the words it highlights are edited, including in a file changed outside the editor, and says its text changed; it says the text is gone only when most of those words were replaced or removed. Selecting exactly its words and typing over them keeps the comment on what you type, and text typed right before or after a highlight stays outside it.
- A comment that fails to post is now logged with how it was refused (its status and short code, never its words), so a failed comment can be traced to its cause.
- A comment that loses its place while its document is already finding lost comments again is found again too; before, it could stay lost until comments next loaded.
- A comment thread now opens at its newest reply, including when it is reopened while closing; before, it could open further up.
- A comment thread opened from the phone list returns to the list when you resolve it; a reply you are writing stays open.
- A comment you send in a chat now shows once, in the thread; before, it could show in the box and in the thread at the same time.
- A comment, reply or description box now tells iPhone Safari it is not a contact field, to keep the AutoFill Contact suggestion off it.
- A document comment or reply box now says under the field which agents it goes to. A tap on a comment's highlighted text now opens its card even when the text moved just before the tap.
- A document comment set to go to the agent right away now goes 5 seconds after your last one; before, it could wait up to a minute.
- A failed comment or reply now says why in one place: in its box when you can see the box, or in a toast while the box is closed or out of view, and that toast goes once you open the box again. The reason shows in red, as a reply's already did, and a failure with no stated cause now says your draft is kept. Before, a document comment could show the same reason in its box and in a toast at once.
- A long press on suggested text, or on a word in a table cell, on a touch screen now keeps the word selected so Comment can be offered; before, the selection could vanish a moment after it formed.
- A passage you comment on in a chat's last message now stays in view above the comment sheet on a phone, after a refused send and when you open a failed comment; before, the sheet could cover it.
- A press on a one-word comment inside a longer suggestion now opens that comment's card, on a phone as well as on a computer; before, it opened the suggestion's card or nothing.
- A reply you paste or dictate into a comment now shows every line at once; before, the box could stay one row tall and hide the rest until you typed again.
- A suggestion whose text was edited, or whose original text is no longer in the document, now says so in plain terms, such as The text doesn't match this suggestion, and explains why Accept is off.
- A table cell in a document that holds only an image, such as a status badge, now takes a comment: click beside the image, or select across the cell, and Comment appears as it does for a cell's text. Before, nothing was offered; clicking the image itself still opens it larger.
- A tap on a suggestion’s struck-out text on a phone now opens that suggestion’s card, as a tap on its added text already did; before, it opened nothing. Where a comment and a suggestion cover the same text, a click or a tap opens the suggestion’s card in every layout, and the comment stays in the list; before, the one listed first opened on a computer and the comment always opened on a phone. Tapping a suggestion on a phone and typing straight away no longer drops the first key: it goes where you tapped, not at the start of the document.
- A task for a document's comments now closes once its plan or the task itself resumes, when the document was deleted or its comments were left behind while it was paused; before, the task stayed open for comments that no longer had a place.
- After a reload, a comment on text that was deleted stays marked as on deleted text; before, it could move onto another place where the same words appear.
- An agent can now tag you in a document comment: the comment shows your name, and its thread stays marked as needing you until you open it, even in a thread you never took part in.
- An agent's comments and suggestions meant for you on a document now show as one task for you in the plan of the agent that owns the document, named for the file and counting its comments and suggestions. Reading a comment or deciding a suggestion lowers the count, and Dismiss all in the task's menu clears it without deciding any suggestion. While an agent has a review of that document open with you, the task is closed and the count shows on that review's task instead; if comments are still waiting when the review ends, the task comes back. The new-replies chip in chat is gone, and the left menu marks a chat that needs you with an orange dot instead of a count or label.
- An email draft now shows the unread-comment control when a highlighted comment is scrolled out of view; before, it never appeared there.
- An unread comment is marked by its own highlight, in documents and in chat: a stronger tint with a medium underline in the text colour. The separate New word beside it is gone, and while any thread among overlapping comments is unread, the read ones among them show no mark of their own so the unread mark shows whole. Image pins get a ring and tint when unread. A comment or reply counts as read only when you pick it: clicking or tapping its card, its highlight or its reply field, or opening its thread. Arriving on screen, scrolling past or opening a list reads nothing, and the unread look stays until its card or thread closes.
- An unsent chat comment or reply now comes back after a reload, a quit and relaunch, or an update restart, the same as document comment drafts; before, it was lost.
- An unsent comment or reply on a document or an image, with the agents it tags, is now kept on this device until it posts or you press Cancel, so reloading, quitting the app or an update restart no longer loses it; signing out clears it, and a session that expires keeps it.
- Chat comments and replies now post from their own boxes and stay with the highlighted text instead of appearing as chat messages. A dot marks a new or undelivered reply, and you can jump to it or retry it from the thread.
- Comment and reply boxes keep Send on screen as you type, including on a short window or a phone. When a thread doesn't fit, it scrolls inside its card above the reply field.
- Comment replies in a document stay marked new until you open their thread; scrolling past them no longer marks them read. A thread with unread replies opens with them showing, including resolved threads and decided suggestions.
- Commenting on an image in a document keeps the document at its reading position while you post, reply, and return from the image. On a phone, the image toolbar keeps all its controls on one row when Send appears.
- Commenting on an image or text taller than the window no longer makes the screen jump: opening its comment moves the document once, and scrolling or typing afterward leaves it where you put it. Comment stays in the window beside a tall selection, including after you scroll.
- Comments and suggestions that span more than one line stay on their text when the document changes elsewhere, and can be accepted.
- Comments that need your decision no longer sit over the document: their count shows in Details, where Dismiss all clears them, and on an image in its comments list, where Dismiss all sits in the heading. Details turns amber while one is waiting, and the Comments count is unchanged.
- Comments you post on a document now appear immediately in its other open pages, even while your edits wait to reach the agent.
- Document tables no longer leave an empty band underneath on touch screens.
- Jumping to a comment in a wide table now brings its cell into view sideways as well as its row.
- On a phone, no review button is on screen while a comment sheet is open, so a tap aimed at Close can't approve anything. A suggestion's Accept and Reject are larger buttons with their names beside them, the review bar's Reject now says Send back, and the bar says what Approve all will do before you tap. After Approve all, the receipt says how many suggestions it accepted (for example "Approved · 3 suggestions accepted · 1 comment sent"). On a touch screen, a long review request wraps to two lines beside the name in the same row height, then ends in an ellipsis, and the chevron opens the whole request. A reply you are typing grows to its text, and the card is the only thing that scrolls.
- On a phone, one tap on a highlighted word opens its comment, and its unread mark goes once you open it; before, a tap that landed short of the word opened nothing.
- On a phone, pressing Escape with the comments sheet open closes only the sheet, and the document stays open.
- On a phone, tapping a comment's Reply field in the comments sheet keeps the whole card on screen, its author and quoted text included.
- On a phone, typing while a comment you tapped in the text is open closes its sheet and puts what you type in the document.
- On a touch screen, Comment is again the round accent button, centred at the bottom of the screen above the keyboard, with no bar behind it; a selected last line still never sits under it.
- On a touch screen, the Comment button no longer covers the buttons of a task or review request at the bottom of a document, or the new-comments jump button on a narrow screen: it sits just above them while they show, and goes back to the bottom of the screen when they leave.
- Open comments and suggestions on a document now sit as cards in the margin beside their text, each level with the line it comments on, until they are resolved; suggestions have their own cards with Accept and Reject. Resolved comments are in a Resolved list, newest first. A comment whose text was deleted stays near where it was and says the text is gone. Where the window is too narrow for the margin, a comment opens beside where you clicked; on a phone, comments open in a sheet from the bottom of the screen. Picked cards return to their places when you click elsewhere in the text or press Escape, and a reply button near the bottom of the screen comes into view. If resolving a suggestion fails, its card stays open and says so. The margin sits on the page and scrolls with the text, and reopening it right after closing it no longer leaves it covering the text. On a computer, nothing dims or covers the document: below the margin's width a highlight opens its thread in a popover, and the comments control opens the list as one; only a phone uses a sheet. The Resolved list takes the margin's place when there is room and is a popover below that, showing author, time and quote. The Comment button for a selection stays clear of the selected text and hides while the list sits over it. A document's comments control reads N comments, and its count and dot show only comments waiting for Send, so with Deliver immediately on, nothing waits. A comment on a whole table cell marks the cell's text. In chat, the margin shows only when no document is open and there is room beside the conversation. The buttons that take you to the next new comment and to the nearest new activity now float over the bottom of the document, so nothing moves when one appears.
- Phone comment sheets have their rounded corners and Close word back.
- Place again is available when deleted comment text returns to a document, so you can restore the comment's position.
- Pressing a reply in the comment you are already reading no longer scrolls the document back to the comment's text; in a long thread the page used to jump when you pressed a later reply. Go to text still takes you to the text, and in a phone's comment list a press inside the comment you are reading now leaves the list and the document where they are.
- Pressing Escape to close a review list or comment card now leaves the document open; before, it closed the document too.
- Pressing Show earlier replies in a document's comment sheet on a phone no longer makes the sheet grow or the page scroll: the sheet keeps its height and the earlier replies scroll inside it.
- Reading the last new reply on a document no longer drops keyboard focus out of the document when the button that takes you to the next new comment goes away.
- Replies to your chat comments stay in their chat, where the new-replies button takes you to them; Activity lists replies in documents.
- Saving a whole document with the file tools no longer keeps the "[Shared document · …]" line a read puts above it, so reading a document and writing it back leaves its text as it was; a first line that only looks like it, or the same line further down, is kept, and when the line is left out the save says so.
- Selecting a table row to open its comments now keeps that row where you were reading while the comments column opens; before, the page could jump to a different row.
- Selecting new text in a document while a comment is still posting now opens an empty comment box; before, the box showed the comment being posted, and the new comment was folded into it once the post finished. A comment that couldn't be posted comes back one at a time, oldest first.
- Several new comments you leave on a document before an agent starts on it now reach the agent as one task, instead of one task for each.
- Tall images in a document, such as a phone screenshot, are now held to a height that fits the window, with their width following, so one no longer fills the screen; wide and square images and images inside a table are unchanged, and pressing an image still opens it at full size.
- Text inside a comment highlight can be edited again; a comment's card no longer takes focus or reopens on each keystroke, and on a phone only a tap opens it.
- The document toolbar's counts of threads and of unread comments now stay whole in a narrow header: the tools wrap onto a second row instead of running off the left edge, and the full Deliver immediately label shows at every width.
- The image viewer keeps keyboard focus on its Comment control after Send, even when the send takes a moment to finish.
- The Send button on comment replies is the app's standard button and is easier to tap on a phone.
- The workspace's own context files now follow their owner like any other document, as a project's context files already did: you can accept or reject an agent's suggestions on them and type in them, and an agent that doesn't own one suggests instead of editing. Before, they couldn't be changed in the app at all, so suggestions on them could never land. CORSIA's own built-in instruction files stay read-only.
- Turning on Deliver immediately now always sends the open document's held comments; before, whether it did depended on timing.
- When several comments overlap in the text, pressing them opens a list to choose from. On a phone, the text you pressed stays above the comment sheet in documents and chat.
- When you click into a document while the comments drawer is closing, your typing stays in the document; a space no longer reopens the drawer.
- While you're editing a section of an open document (the text under one heading), an agent's edit or suggestion in that section waits in line instead of landing under you; its edits in other sections and its plain comments land at once. When you move to another section, close the document or stop for two minutes, the agent is told what you changed there and how many changes the rest of the document had since it last read it, then makes its edit as saved or rewrites it.
- While you're on a comment thread (its card selected or you're typing a reply), an agent's reply, accept, reject, resolve, re-open or edit on it waits in line instead of landing under you, and the card says how many agents are waiting. They post after you send, clear, leave the thread, hide the tab or stop for two minutes. Waiting writes are kept across a restart, and an agent whose write can't be posted gets its text back. With Deliver immediately on, comments you send an agent less than 5 seconds apart reach it together.
- You can now open diagrams and images in table cells in the image viewer, zoom in, and comment on a specific part.
- You can tag an agent in a document comment or reply. Agents hear about replies only on comment threads they wrote in or were tagged in, or on a document they own, and an agent can stop following a thread it no longer needs to. A comment is passed only to the agents on its thread, the document's owner and agents tagged in it, not to every agent that ever had the document open. Typing @ and an agent's exact name tags it the same as picking it from the list; before, a typed name stayed plain text and the agent never heard the comment.

### Documents

- A block of code in a document no longer shows a stray label, such as ts, on a line above it; the saved text is unchanged.
- A document on a touch screen opens for reading and commenting, with Edit in its menu and Done to end typing. Selecting text offers Comment in a bar fixed at the bottom of the screen, above the keyboard when it is open, instead of next to the selection where it covers the phone's own handles and menu; the document leaves room so a selected line never sits under the bar. Changing modes keeps your writing and unfinished comments.
- A document promoted to a new place keeps its comments, and the task that held them for you follows it; before, it opened with no comments and the task closed saying they couldn't be shown.
- A document that is open live no longer refuses other reads and writes of it while a save is in progress on a busy disk; before, they could fail with a database error.
- A document with no owner shows Owner: None.
- A document you are reading stays still when a status banner such as Reconnecting appears or goes above it; before, the text slid down by the banner's height and back.
- A document you are reading stays still when someone else edits a table in it, and clicking a commented table row keeps that row where you clicked.
- A document you have open keeps your latest typing when an agent promotes it into a shared folder or moves it elsewhere: the typing is saved first and you reopen it at its new place. If it can’t be saved yet, the move is refused and the agent is told to try again shortly; before, the typing could be lost.
- A document you open and close without changing it keeps its modified time, and its owner is no longer told it was edited; the same holds when an agent saves a document with the text it already has.
- A document's controls now take one row at every width, so the document gets most of the screen on a phone: its name and open-files list stay in the app bar, up to three recent-activity avatars share the bar with Comments and Details, and status, owner, History and review requests open from Details. On a phone the sidebar button leaves the document view; Back returns to chat, and Show panel is in Details. The name stays whole or shortens in the middle as avatars share its room. Comments opens a drawer with Open and Resolved, Send and Deliver immediately; Accept suggestions offers a checklist when several people suggested changes, and is available for two eligible suggestions across authors. While a returning document is being put back, its controls wait until it is visible. On a phone or a short touch screen, a review ask sits on a card at the document's bottom edge; on a larger screen it stays in the document's header. Either way it offers Send back and Approve, and Approve says which suggestions it also accepts. Before, controls could take three rows on a phone and the status line could wrap.
- A document's owner and supervisor pickers list the agents of its own workspace or project and tell agents with the same name apart by their responsibility. You can take ownership even when others use CORSIA or no one currently owns the document. A project's instruction documents show its conductor as their owner, and your comments on them go to it. A change that fails says Couldn’t change.
- A document's owner and supervisor stay visible when you return to its tab while it loads; their controls become available once loading finishes.
- A document's owner in the Documents list now shows in full on a phone, and the description is shortened first; before, the end of the line, the owner, was cut off. When the owner's name alone fills the line, the description is left out and the name is shortened.
- A document's status line stays on one line while a reply is unread, on a standard-size phone such as a current iPhone and when the document area is narrow: the comment count shortens to "N unread", and the text below no longer jumps down. On smaller phones it can still take two lines.
- A document's text, its table cells and a code file are now large enough on a phone that tapping into them no longer zooms the page; before, an iPhone zoomed in slightly and cut off the right edge until you pinched back out.
- A file you own stays yours even if its Owner line names an agent.
- A link to a document at a line, such as notes.md:12, now opens that document in chat, in documents and in comments; before, it said the document couldn't be found.
- An agent can give you a document it owns, so you can approve its changes; a project's documents are not handed over, since its conductor edits them directly. Once you own a document, agents suggest changes for you to review.
- An agent that writes to a document's old path after the document was promoted is now refused and told where the document went; before, the write made a stray file nobody saw.
- Browse a project's documents from its pane even when no chat is open.
- CORSIA continues starting up when recovering a live document fails, instead of stopping.
- Document History loads faster in workspaces with long histories as CORSIA indexes their saved versions during daily maintenance.
- Documents open faster, and a document link you click in a chat opens without first waiting for a read of all your files.
- Edit a table cell's text right where you read it, the way you edit prose: click or tap a cell, type, paste, undo and redo. Tab and Shift+Tab move between cells, Enter moves down a column, Escape closes the cell, and Command-S saves. Text you type on the line right under a table becomes its own paragraph instead of a new table row, and typing while the cursor sits in a table's underlying text goes into the nearest cell; before, it landed after the table or turned into a row.
- Email and web addresses written as plain text in a document, such as an email draft's From and To lines, no longer disappear when you view it.
- Email drafts now open as an email: From, To, Cc and Subject sit above the message, and you can add a Cc line. A reply drafted from Gmail or another mail account lists the rest of its conversation below it, newest first and read from that account each time you open the draft, with the email it answers marked. The draft also marks an address the email you’re replying to didn’t have and an incomplete address, says when newer emails arrived after the one you’re replying to, and opens its attached files from the draft.
- Every text field, menu box and code box now has the same small corners as the buttons beside it, so a comment, reply or decision field matches its Cancel and Save; before, many were rounded capsules.
- Every text file you keep in your workspace now has History, not only instruction files: each save by you or an agent is a version you can restore, including in a document that is open live, and one person's saves within 10 minutes of each other show as one version. A file in a chat's folder that shows in Files is recorded even where your workspace's Git ignores that folder; other files Git ignores, `working` folders, other repositories and a chat's other files are not recorded. A save that history can't record is still saved.
- If a document changes after you start editing it, saving your typing no longer overwrites that change: the save is refused and your text stays in the editor.
- If a restart undoes an interrupted move of a document into a shared folder, the agent that moved it is told where the file is, and the document's history records what happened.
- If CORSIA finds damage before opening a live document's saved editing data, it leaves those files unchanged when it refuses to open them.
- In a document you have open, the browser's Find and a screen reader's cursor now go where you ask after you change the window's width; before, the page was put back to where you were reading every time, for as long as the document stayed open.
- In version history, Restore on a read-only file is unavailable, and the version you open says the file is read-only, instead of failing when you press it.
- On an install with several people, a document someone owns shows their name; before, it showed Not set.
- Review requests now let you choose Reject, Approve with changes, or Approve regardless of how many comments you left.
- Saving a document at its old location after an agent moved it into a shared folder now keeps your changes in the tab and tells you where to find it, or that it is in another folder.
- Saving a shared document no longer overwrites a change made to it at the same moment; the save stops, nothing is lost, and you can try again.
- Saving with Command-S, the Saved sign and closing a tab now wait until everything you typed is in the file; before, Saved could show while your last keystrokes were still on their way.
- Selecting text in a table cell works across the whole cell: you can drag over any part of it, and its comment button appears when you let go.
- The "This write is still settling" notice now appears only if a write stays unsettled for 2 seconds; before, it appeared at every save and pushed the document down and back up while you typed.
- The file list beside a chat, and a document's comments, now load without re-reading every comment once per comment thread. A list of a few hundred documents with many comments took seconds to tens of seconds to mark which files have a reply you haven't read; it now takes a fraction of a second, and marks the same files.
- The Request review popover no longer covers the top heading of the document beside it when the comments pane is closed.
- When a document is waiting for your review, its Approve and Send back buttons now show up even when the first try to load them fails or stalls, including after a lost connection or when you come back to the app.
- You can now step through recorded versions of instruction files, see who changed them and why, and restore an earlier version. A restore that can't happen says why, and where a workspace records no versions of its own the panel says its history is off.

### Chat

- A chat comment card beside the message box now accepts clicks on its reply field and Send.
- A chat comment thread shows an agent's answer once, even when the answer tags several of its comments; before, it showed once for each.
- A chat comment thread you left to switch conversations reopens with the reply you were writing when you return; before, it did not reopen.
- A chat comment you start typing right after closing another comment's popover keeps your text; before, the closing popover could clear it when the margin card took its place.
- A chat comment's answer now comes only from what the agent sent you when Focus is on, so a comment answered with an update and again in the agent's closing words shows one reply; before, it showed both. With Focus off, every step you see still answers.
- A chat comment's quote and note now reach the agent as one escaped line; before, text inside a comment could pass for a line CORSIA wrote.
- A chat you have scrolled up in now stays where it is while updates, agents' steps and comment replies arrive; before, the text could move under you.
- A Claude Code chat whose saved session can't be resumed now rebuilds it from the chat's history and answers your message in the same turn, even when Claude Code quits before your message reaches it. Before, that case ended the turn with an error and your message went unanswered.
- A decision card that opens on its own now waits until you've had time to read what came before it wherever you are; in most time zones it opened at once.
- A folded working line in chat now counts the same steps as the list it opens; before, a step that only answered comments was counted but showed nothing.
- A long chat now loads in full; before, a very long one could fail to load its messages.
- A new chat now starts empty, with only its greeting; before, it could show the previous chat's collapsed work and Paused line, or its loading state.
- A path an agent writes in a project chat now shows as a file you can open with one press, whether it was written from the project folder or from the workspace folder. A document link you press opens its tab at once, even while CORSIA is slow to answer, and if the file is missing or can't be opened, the tab says so; before, a slow press could show nothing for many seconds.
- A summary of an agent's steps that read both a skill and another file no longer freezes the app when you open it; before, every summary after it stopped opening until you restarted. Steps stay listed when a provider repeats a call ID.
- An agent can now replace an update of its own that you haven't seen yet: the old update disappears from the chat and the new one appears at the bottom. If the old update answered one of your comments, that answer stays in its comment thread. An update you've seen, or commented on, can't be replaced.
- An agent's answer to a chat comment now shows only in that comment's thread, also when several comments reach the agent together and while the answer is still being written; before, its text could show in chat.
- An agent's answer to your comment now keeps to what the comment asks, and anything else it has to tell you comes as a separate message; before, unrelated news could land inside the comment's thread.
- In Focus, work separated only by delivered comment replies attached to loaded messages now appears in one Worked row.
- On a narrow screen, opening another agent's chat from a chat now keeps it visible.
- On a phone, the bar at the top of the screen is now evenly frosted over the chat as it scrolls beneath it; before, its lower part let the chat show through unblurred and ended in a hard line.
- On a phone, the New chat button in the menu no longer carries an orange dot that could read as unread; the menu's rows and the button that opens the menu still mark what needs you.
- On an iPhone, tapping the keyboard's contact suggestion in a field you have typed in now puts the name or number in at your cursor and keeps what you wrote; before, it replaced the whole field. This covers comments, replies, review notes, decision notes and the other fields you write sentences in.
- Phone header sits closer to the top of the screen when CORSIA is added to the Home Screen.
- Replies in a chat now show live within a few seconds of coming back to CORSIA after it was in the background, as a phone Home Screen app or a hidden browser tab; before, if the connection had dropped while it was away, new replies could take a minute or more to show unless you switched chats or reloaded.
- Sending a message to a working agent, and an agent's scheduled wake, no longer fail while a long chat saves a checkpoint; before, they could wait 30 seconds and fail.
- Switching to another chat now loads its messages first and fills in the file list beside it once they have loaded; until then the list shows Loading… instead of the previous chat's files. The file list never reads itself twice at once: switching chat, reconnecting or pressing Retry stops the read in progress and starts one new read. Before, a chat and a slow file list loaded together and slowed each other, the previous chat's files stayed in the list until the new ones arrived, and a slow list could pile up several reads of itself.
- The message box and the chat above it no longer jump up when you click into the box on a computer or a window without touch; the extra space for the phone keyboard now applies only on touch screens.

### The shared browser

- A browser page's text fields now open your phone's keyboard when you tap them, so you can type or paste into the shared page, including on a page scrolled down and when the pane is larger than the page; before, no field box was drawn there.
- A browser step only you can finish, such as a password page, opens the shared browser in one press from its chat chip or its plan row, at any width; before, the press opened the task's details instead.
- A password page or another step only you can finish that is still open when its browser session ends now closes, and the agent that opened it gets a turn saying it wasn't finished.
- A second agent that opens the browser while another agent is using it now starts without delay; before, it sometimes waited half a minute and then started signed out. It gets the first agent's cookies for every site, which carry most sign-ins, but only part of a site's other saved data, and only for sites open in the first agent's browser. A site that keeps your sign-in outside cookies can start signed out for the second agent, and a sign-in made there in the second agent's browser isn't kept once that browser closes.
- A shared-browser step waiting on you, such as entering a password, now stays in Needs you when the browser restarts or closes without the agent asking, as on an update. The agent that asked is told to open the page again and raises the same step, not a new one. Before, the restart closed the step and the agent was told someone else had closed it.
- A sign-in task for a page on a site with a long name now reaches you, with the name shortened in its title; before, the task was never created, so you were never asked and the agent's browser commands were refused.
- After a failed sign-out at the end of a login approval, agents' browser commands no longer stay blocked until CORSIA restarts.
- After you mark a sign-in task done, the agent can use that page again even while its password field still shows; before, the agent stayed locked out and you had to finish the page alone. Once a sign-in step ends on a page (you mark it done, decline it, or the password field goes away), the agent still can't run scripts there or read any field's value until it opens another page or reloads that one. Its page reads hide every field's value and screenshots stay off, so it never sees what you typed. On a site that signs you in without loading a new page, the agent reloads once to get these back.
- An agent that hands you a sign-in page while you don't have the shared browser open now knows you see only its task, and can point you to it in Needs you; before, it was told you could see the page and stayed quiet.
- An agent that hits a password page or another step only you can finish in the shared browser now gets a turn once you finish or decline it, even with no task selected; before, it could wait for good.
- An agent's browser that crashed or was quit now starts again on the agent's next browser action, with your saved sign-ins, and the agent is told to open its page again; before, every action failed with "This page couldn't be checked" until the agent closed the browser itself.
- An agent's click or typing in the shared browser while you have its pane open now works on a page that scrolls smoothly or redrew since the agent looked, and a refusal now says why; before, it could be refused as covered by another element when nothing covered it. A target under a sticky header or bottom bar is scrolled clear and clicked, and one under a see-through layer that lets clicks through, such as a toast container, is clicked as a real click would be; a target under a layer that takes clicks is still refused.
- Browser windows an agent opens no longer stay running and using your computer's processor after CORSIA stops unexpectedly while one is starting.
- In the shared browser, typing and clicking keep working after you press Enter to sign in on a form from another site that is embedded in the page; before, the browser could stop taking keys and clicks until it was reopened.
- Pasting into the shared browser with the paste shortcut now lands straight away in the desktop app, with no extra Paste button and no request for clipboard access, so a password copied from a password manager reaches the page.
- Saved logins now work when a site's sign-in form is embedded in the page, including one from another site such as a sign-in provider's: sign in there yourself in the shared browser and CORSIA offers to save the login, and an agent can then fill it in, only on the site the form comes from. An agent no longer fills in a sign-in form that isn't showing; it asks you to open the sign-in first. Agents can now finish signing in with a saved login on sites like Apple's, where they used to stop after filling in the password; if the site refuses the saved password, the login is marked out of date.
- Saved logins: the save offer now appears on sign-ins that keep the password field hidden until you enter your email or username, such as Apple's; a saved login fills that field only once it shows.
- The browser chip in chat and the browser's address bar now lead with the site's real domain, so a long web address cut short no longer hides which site the agent is on; before, the cut-off end was the part that named the site.
- The shared browser now shows its first picture even when the page doesn't draw again after it opens; before, it could stay blank until the page changed.
- When a browser sign-in task cannot be recorded, an agent can still use an ordinary page and is told the task is missing. Password pages and sign-in tasks already waiting for you remain protected.
- With the browser pane open, an agent can now click and fill links and fields inside an embedded frame, such as a sign-in or payment box from another site; before, every such click was refused as covered. A target that another element covers is still refused, and so is one that two frames laid out alike could both hold, so the agent never writes in the wrong frame. On a page that is still scrolling smoothly, the write waits for the frame to stop moving instead of being refused; if it never settles, it is still refused.

### Agents and connected tools

- A checkpoint update cut off by a provider usage limit now keeps the last complete summary instead of the refusal text, and waits for the limit to reset; this holds for Claude Code and Codex.
- A conductor now also owns patterns across its agents, including a failure that a cheaper earlier check in another agent's workflow would have caught.
- A connected app whose key is refused now says Key not accepted and offers Replace key, instead of Couldn't connect: unknown reason.
- A lesson an agent saves is no longer lost in a workspace with a long history of guidance changes; before, the save could time out after 30 seconds and drop the lesson.
- A long chat stays responsive while an agent works through many steps; before, the time CORSIA spent checking the chat's history grew steeply with the number of steps.
- A merged or closed pull request now leaves a chat's files within a few minutes even when GitHub's notice of the close never reached CORSIA, as long as the agent that opened it hasn't been archived. Before, it stayed listed as open.
- A one-time reminder or clock schedule an agent sets with a time zone offset now goes off at that instant, in any zone including your own; before, it could go off hours early or late.
- A pull request that is closed and then reopened is followed again: it returns to Files in its agent's chat, the agent is told it was reopened, and the agent's event rules fire on it again. Before, nothing about it reached the agent after the reopen.
- A pull request whose checks all finish while CORSIA is briefly busy now still starts its review; before, it could wait at Waiting for checks until CORSIA restarted.
- A reply to an email you sent someone now goes to the people on its To line, leaving out your own address and with no notes about your own mail; anyone who was on Cc isn't added.
- A script that is running when CORSIA shuts down or restarts is now recorded as interrupted, and if an event rule started it, the rule's agent is told which runs were lost, so it can do their work itself; the run is not started again. Before, the run was recorded as a script that failed and the agent was told to fix the script, or nobody was told.
- After you replace a connected app's refused key and the app reconnects, a chat that already hit the old error now loads that app's tools; you no longer have to start a new chat. A chat that was already running also picks up an app connected after it started.
- Agents can now read email attachments in Gmail and in mail accounts connected with a password: an agent reading an email sees its attachments and can save them into its workspace. Agents can now read PDFs, those attachments and any PDF in your workspace: the text page by page, a form's filled-in values, and a page as a picture when its text isn't enough.
- Agents can now update or remove something installed from CORSIA's community after confirming that its local edits may be discarded. Before that choice, they are told which files changed; when CORSIA can't tell exactly, they get every file to review and are told the list isn't exact.
- Agents can now work in Google Docs, Sheets, Drive and Calendar on a connected Google account: create, read and edit documents, spreadsheets, files and events. Deleting a Drive file moves it to the trash. Before an event is deleted or cancelled, a repeating event's schedule is changed, or a calendar is cleared or deleted, the events it removes are saved so they can be recreated; for a repeating event, that includes occurrences that were changed. Any other delete that can't be undone is refused. For Gmail, agents can also archive messages and mark them read; they keep reading and sending email the way they already do.
- Agents have a guide for using isolated workers to judge outside content while scripts or the agent act on the answers.
- Agents in chats outside a project can now set event rules, such as being woken by mail from one sender.
- Agents now check, without being asked, whether what they deliver works for the people it serves; when something they own fails, goes unused or can't be checked, they fix what they can and then tell you what they found and did. Each week an agent reviews, line by line, the instructions every agent always loads, moving or deleting whatever not every agent needs; that review runs on its own settings and never asks you to choose them.
- Agents now get a weekly reminder to review work set aside in Later, close what is no longer needed and bring forward what is ready, including work set aside before these reminders began.
- An agent can stop a temporary worker it started.
- An agent starting another agent in its own project now uses the account shown as ready in the model list when account rollover is on, instead of refusing because the default account is signed out.
- An agent that isn't busy now starts at once on an event its own rules, scripts or a connected mailbox deliver; before, the event could wait until the agent's next message arrived.
- An agent whose turn ends on an error now stops, and the agent responsible for it is told once; a message to it runs it again. Usage limits, restarts and provider resets keep their waits; before, it retried on a growing delay.
- An agent's email rule can now name a sender's domain, such as acme.com, which also covers its subdomains, or a sender's exact address in any capitalization. Its rule to itself now also wakes it for new mail in a conversation no agent has taken yet; before, such mail woke no agent.
- An agent's notice about the updates it has sent now counts and lists every word of an update that only answers comments; before, it counted 0 words and listed a blank line.
- An agents' GitHub account now works when this computer's GitHub CLI has no sign-in of your own, as for someone with no GitHub account; before, it stayed unchecked, waiting for them to sign in to a personal GitHub account on this computer. Since nothing on the computer then shows your own GitHub login, the agent that connects the account tells you which login your agents now act as, and signs it out if you say it's yours.
- An event a script sends is no longer lost when CORSIA is briefly too busy to take it: the script's run keeps sending it for a few minutes. Before, one refused try dropped the event, and a script that a rule had started could not be run again to resend it; if the event still can't be sent, the agent is now told that plainly.
- CORSIA no longer starts or runs pull request reviews itself, so it no longer posts review statuses, holds a fork's pull request until a maintainer adds the review label, or resumes a review a restart cut off; pull request review is a workflow that reads GitHub on its own and is installed from CORSIA's community.
- GitHub rules for completed checks now work by default when a repository webhook is connected, and temporary failures get another chance to deliver the event.
- In the desktop app, Sign in and Open the page again on a connected app or account now open the sign-in page in your default browser; before, a connected app's page didn't open and you had to copy its link.
- Messages in Connected apps now says Enable and Turn off, and explains what Full Disk Access allows before you enable it.
- Nothing limits how many Claude Code agents work at once any more. Before, once eight were working (the default limit), an agent's next hand-off was refused and it was told to do the work itself, and an agent started by one of your rules waited for a free place.
- On macOS, CORSIA's server appears as CORSIA in Activity Monitor instead of python3.
- On macOS, new CORSIA logs go to Library/Logs/CORSIA, where agents can read them. Existing logs stay where they are.
- Skills brought over from another agent tool are no longer left out because their example code shows a placeholder such as YOUR_API_KEY or $API_KEY.
- The CORSIA agent now does your work itself by default, including email and messages on accounts connected outside projects. It suggests a separate agent from the start only for an area of your life with its own contacts and responsibilities, and for other work only when you say so, or once it keeps taking more of your time per finished task, getting fewer tasks right the first time, or costing more.
- Three skills written for software work (product-thinking, engineering-standards and agent-experience) no longer come with CORSIA, so projects without software stop paying for them on every turn. A project that needs them installs them from the skill library, which offers CORSIA's own skills whether or not you turned on community improvements. An install that updates loses them until they are installed there.
- When an agent brings you something to judge, it now opens by restating the goal in its own words, with everything you need to decide at the top and the detail below for when you want it.
- When an agent started by another agent finishes, saving its closing note no longer holds up other requests on a busy server.
- When an event rule starts an agent and its owner's Claude Code or Codex account has hit its limit or is signed out, the agent now waits up to eight minutes while CORSIA checks the usage of the project's next account, and starts there if that account isn't limited. Before, it was refused at once. It's still refused if that account is limited too, if the check doesn't finish in time, or if the project doesn't move chats to other accounts.
- When you set up a project, its conductor now first checks for a ready-made way of working, then maps who does what, where your work lives and how it could go wrong, and suggests agents only for roles found in that map. Nothing is set up until you agree.
- With an agents' GitHub account connected, comments on the agents' own pull requests now reach the owning chat without a repository webhook.
- Working copies of code left by temporary agents that have finished are now removed a day after their last change, so they stop filling your disk. Unsaved work in them is copied out first, unless the agent was deleted.

### Models and providers

- A background fork, such as a checkpoint or a review, no longer starts on a Claude Code or Codex account that is at its usage limit; it is refused, and no other account is chosen for it.
- A chat no longer shows provider usage-limit errors or the resume chip, including in earlier messages and when work does not continue. The held message above the composer remains.
- A chat that hits Claude Code's 5-hour limit now moves to another account, or waits for the reset, as it does for other usage limits; before, it stopped as an ordinary failure.
- A chat whose Claude Code session can't be resumed now sends your message again instead of sometimes ending with an error.
- A Claude Code account whose usage check keeps failing now has its sign-in checked once per failure, and an expired login is marked signed out, so its row shows Sign in and no usage, instead of reading signed in for days. Signing an account out also clears its stored usage. Codex accounts are unchanged.
- A first turn on a healthy Codex sign-in is no longer refused as out of date when a background model refresh lands between reading the model list and starting Codex; the turn runs on the refreshed list. Before, that refresh told you to sign in again.
- A folder you choose in oMLX for its SSD cache is kept across CORSIA's restarts, crash recovery and updates; before, CORSIA replaced it with its own folder at the next launch.
- A local model server managed by CORSIA keeps the Host you save in oMLX when it restarts, including after recovery and updates; before, CORSIA replaced it with its own address. The model server follows that Host even when CORSIA itself accepts connections only from this Mac, and a network Host still requires API key verification; to keep the model server private, set Host to 127.0.0.1 in oMLX.
- A local model server whose saved settings carried an old memory limit now starts; before, it exited with an unrecognized-argument error.
- A queued message for a signed-out account now waits with its sign-in notice, which names the account, instead of looking ready when another account is chosen for the next turn.
- Accounts now share the work evenly: a new agent or chat with no named Claude Code or Codex account goes to the permitted, ready account with the fewest agents, and agents that move when an account hits its limit spread the same way. There is no order to set, so the order numbers and move up and down buttons in Settings are gone, and a project using the workspace's settings now reads "Use the workspace's rollover."
- An account whose last sign-in check failed no longer reads as ready or gets chosen for chats until a check passes, and an account you just signed in is checked at once.
- An agent can now move an idle chat to another account that both its project and the chat's project allow, including a chat held on an account at its limit; before, every such move was refused as if the chat were busy. A chat with a running turn or a message mid-write is still refused, and the refusal says why.
- Connecting or testing an External model server no longer runs test prompts or sends images to its models, which could load models you did not choose. Image support is checked once after a model's first successful reply; saved choices and Detect now remain available.
- Local models now follow each model's own defaults: a chat with no thinking level chosen runs at the model's default level (the picker reads Auto), and setup and model downloads no longer set a reply-length limit. Existing reply-length limits, including those earlier setup runs set, remain until changed in oMLX.
- Local models now run on the final oMLX 0.8.0 release: several chats running at once on a local model use less memory and reply faster, and oMLX no longer gets stuck refusing every prompt for lack of memory after two prompts overlap. During a CORSIA restart or update, its local model server attempts to update before local chats resume and reloads the same models; Settings shows “Restarting…” while it does. If the update cannot finish, affected chats receive an error with the next steps.
- On a local model that runs short of memory partway through a reply, the context meter now measures the chat against what still fits in memory for the rest of that reply, the same limit CORSIA checks before each call, instead of showing it far emptier than it is.
- Restart in oMLX's own dashboard now restarts CORSIA's local model server and loads the models it had loaded again, instead of saying the server isn't running under a supervisor. It takes effect once the local model server has been stopped and started since this update.
- Setup no longer offers to download the local model again while it loads after you press Retry on a model that couldn’t load.
- Switching models now shows progress as soon as you choose in all chats. Sending a new message to a chat held by a Claude Code or Codex usage limit checks that account again; if usage has reset, queued messages resume in order.
- The model drawer shows a provider's full name, such as Claude Code, in its account header on a wide window; before, it was cut short with an ellipsis.
- When a provider doesn't report how many tokens it read from its cache, CORSIA now records that count as unreported instead of a measured zero.
- When CORSIA forces its local model server to stop, it now waits for the process to exit instead of reporting that stopping failed while it was still shutting down, and quitting the desktop app now waits for that stop instead of giving up partway through it.
- With "Roll over when an account hits its limit" on, a chat held on a limited account no longer asks you to move it: CORSIA checks your other accounts and moves the chat itself once one has room. Switch model is still there as a way out.

### Measurement

- For as long as CORSIA keeps its temporary count of agents' tool calls made with no plan task selected, the CORSIA agent and project conductors can read it beside the calls made with a task, and the share, per agent, per day and for a project. The no-task count is a lower bound, starts when CORSIA began recording it, and is dated when each turn ended; the read says all three. Before, CORSIA recorded the count but nothing could read it.
- Measurement now prices calls on Fable 5.2, Haiku 5.5 and Terra 6.1 at their published API prices, and Sonnet 5.5's cache reads at its current rate; before, Fable and Terra calls showed no price and Haiku was priced at the wrong long-input threshold.
- Measurement now shows workflow runs, their version trends, failed steps and the agents that ran them; a run opens in its plan.
- Measurement pages load faster, and leaving a page no longer makes the next one wait behind it.
- Measurement's Workflows section now loads much faster on a long history; before, it could take minutes.
- Measurement's Workflows section now stays quick on a long history while your agents are busy; before, it could still take a minute.
- The list of measures an agent reads before reading a Measurement series now adds up its scope's model cost from the hourly usage totals the Cost card already reads, with the same figures. On a test copy with 2.4 million usage records, that sum took 2 to 3 seconds, and 12 to 13 seconds when the database wasn't already in memory; it now takes under a second either way.
- The Measurement screen's Workflows table now loads its rows in seconds, with the same figures. A workflow's run history loads when you open its row, with a placeholder until it arrives. Agents can now read the table through their own tools, a page of rows at a time, and an opened workflow's run history a page at a time too. Before, the table waited for every run of every workflow, which could take half a minute and was too large for an agent to read.
- Workflow version comparisons now count a run once it ends, and group each run by the model of the agent that ran it. Earlier, runs made of several tasks never counted.

### Setup and updates

- A failed update now says it failed and which version CORSIA is on, with no percentage or progress bar; one that couldn’t begin says Couldn’t start the update, and one whose restart failed says CORSIA didn’t restart.
- A new project set up in the desktop app starts from CORSIA's published default coordination model; the app had left those files out, so setup drafted each project from scratch.
- After a restart, CORSIA records the actions it interrupted as unfinished, so they no longer stop a later checkpoint.
- An update now checks for the newest version when you start it, and checks again against the version it prepared, so a version published since the last check, even while the update is preparing, is installed and kept instead of being rolled back; if that check fails or finds nothing newer, the update stops before restarting and nothing changes.
- An update that leaves too little room for its safety copy after preparing now explains that it needs more room before CORSIA restarts.
- An update whose database steps only add tables or indexes no longer checks every table for broken links and re-reads its safety copy afterwards; on one large database that held the update for 298 seconds.
- CORSIA is licensed under AGPL-3.0-only.
- CORSIA is ready sooner after an update or restart: the safety copy taken before an update changes your data is much quicker on a Mac, and starting up no longer freezes the app while it works.
- CORSIA now installs and runs its own copy of Claude Code and Codex, each at a version it has checked, instead of the copy on your computer; a new release from either vendor reaches your agents only when a CORSIA update adopts it.
- Every screen of the app now works the same from a phone or another computer as on the main computer; before, some screens loaded there but came up empty or failed.
- First run is shorter and shows how you steer your agents: your profile becomes yours when you approve your About you doc (or at the end of setup if you skip it), agents then suggest changes to it for you to accept, setup explains workflows, the access step drops the Auto-approve paragraph, and the opening message is cut from 241 words to 143: what an agent is, that CORSIA is one too, and a one-line project.
- First run's About you step now opens its document for you to review. Before, the document could not be created, so the step fell back to chat.
- If the first setup chat ends without a visible reply, CORSIA now gives the agent one more chance to send it.
- Installing from source now replaces an incompatible Python environment and restores the previous one if setup fails.
- On a paired computer, the update screen no longer tells you to open CORSIA on your main computer during a normal restart; it says so only if the restart takes longer than usual.
- On a paired computer, updates and restarts now reach the main CORSIA service instead of failing because they were started from the paired device.
- On macOS, when an update stops before CORSIA restarts (for example, a safety check fails or CORSIA does not shut down), agents now resume work without waiting for a manual restart.
- Setup and Settings describe Claude Code and Codex as using your Claude or ChatGPT account, including accounts billed per use.
- Setup asks you to sign in once for each of Claude Code and Codex. Settings > Providers shows a signed-out account with Sign in, Remove replaces turning an account off, and in the model picker a model whose account is signed out reads “signed out”.
- Setup's community card now says when sharing begins, and the usage-sharing choice in Setup and Settings describes what it lets CORSIA send.
- Starting CORSIA no longer logs an error for each project whose folder no longer exists.
- The Keep CORSIA running screen now offers Quit and Check again alongside Open Login Items.
- The macOS app now runs its server on free-threaded Python.
- The update progress bar no longer immediately moves into restart when a status check fails while agents are still finishing.
- The update screen's percentage now moves in step with the real time each stage takes, from waiting for agents through the restart, instead of sitting near 12% and then racing to 100%. Watched from a paired computer, it keeps counting through the restart and startup and no longer leaps when the main computer answers.
- Usage sharing in setup and Settings now says that nothing is sent yet.
- Your About you doc now gets each fact as its own suggestion, so you can accept or reject them one at a time, and its headings are left alone.

### Security and approvals

- A host access request now shows its details as plain labelled sections, with Reject as a button beside Approve and, when it can't be approved, one red line kept in the footer above the buttons. If a refresh fails, Approve and Revoke stay available, and an answer to a request or approval that changed or ended in the meantime isn’t applied; the panel says why. Before, each detail sat in its own box, Reject was a red button across from Approve, and a failed refresh turned off Approve and Revoke.
- A host-access command can now use a saved item from Settings › Credentials, written as `"$(corsia item NAME)"`: the approval lists each item by its label and always comes to you, even with Auto-approve on; only that command gets the value, only while the access lasts, and the value is hidden in its output. A host access approval now opens under the standard "Host access approval" head with Done, with the agent's name at the top of its details.
- A reply to a comment is now accepted only on the document that comment is on.
- A repository an agent attaches to a project is now refused if its Git settings go beyond a short safe list, since some settings can run a program; the refusal names each setting to remove, and adding that repository yourself in Project settings still works.
- A repository whose link in the project's source folder was removed by hand is no longer reachable by that project's agents through the entry left behind; adding the repository again restores it.
- A website open in the shared browser can no longer make your computer ask for camera or microphone access; the site gets a stand-in camera and microphone instead.
- Access tokens are now hidden from agents in three more forms: a signed web token (JWT) anywhere in a command or message; an Authorization header written with quotes, as in a headers list or JSON; and a password, token or key field in JSON carried as text inside other JSON, such as the details an agent sends with an action. It also applies when an agent reads back an earlier chat. Other tokens, such as one after --token or in a custom header, stay visible unless their shape is one CORSIA already recognizes.
- Choose which agents and projects can use each saved login or item in Settings › Credentials. Agents that an agent starts can use what it may use. For credentials saved before this change, agents ask you each time until you choose who can use them.
- If an approved host-access request cannot start, CORSIA now says why and what to do next.
- On macOS, the first time an agent uses the microphone, hears a call or meeting, or works in another app such as Messages, macOS asks for your permission.
- Registering a repository now works while agents are working, even when that work is running in the repository itself, and one already in the project's own source folder is registered where it is. Work that starts after it is registered is held to the new protection at once, and work already running keeps the access it started with; before, it was refused while any agent was working, and one already in the source folder was always refused.
- Revoke host access in its drawer is now a plain button; before, it was red.
- Saved website logins are now kept in the key store, readable only by CORSIA.
- Settings › Credentials now has a Logins group listing your saved logins, each with its username, a note that all agents can ask to fill it in, and when it was last used. A login that is out of date says so, until you next sign in there. Remove asks for your CORSIA password.
- Settings › Keys is now called Settings › Credentials. It holds the same keys and saved logins as before.
- The shared browser's protection for password fields now covers a sign-in form shown inside a frame from another site; before, fields in such a frame were not protected.
- The Where it works action in Credentials and Connected apps is now called Access.

## v0.4.2 — Google sign-in works again, a shorter first chat, and steadier local models

Released 2026-10-31.

### Sign-in

- Connecting a Google account works again: it no longer fails with “Google did not provide an account identity”.

### First run and setup

- New installs start with Auto-approve on, and setup and Settings describe it in the same words.
- The first chat no longer mentions web search when search already works, and asks whether to look you up before it brings up search.
- The first chat’s files step is shorter, and it mentions local models only on a Mac that can run one.
- The first chat’s community step says what keeping your own version means.
- The About you review says that Approve also accepts every suggestion you haven’t rejected.
- Setup suggests a username from your first name and never fills it back in after you clear it.
- Setup keeps the local model’s download progress, and whether it finished or couldn’t load, up to date on every step, without a reload.
- Setup stops saying it failed, in the model picker and in your first chat, once the local model it couldn’t load has loaded.

### Local models

- A long pasted message on a local model no longer makes every later checkpoint fail and stop the chat.
- Long chats on a local model with a small context window keep going: the checkpoint of earlier conversation now fits the window, and one cut off at its length limit says so.
- When no other local model is loaded, a model kept loaded loads as soon as setup or Add model finishes downloading it, even with less free memory to spare than CORSIA usually keeps. If it still can’t load, setup says there isn’t enough free memory, and Settings says the model couldn’t load.
- The local model server keeps your server-wide settings when you download a model or run setup again.

### Upgrading

- Take over now waits for an earlier install that runs without a background service, including one set up on its own port, to stop serving before it moves any of its data, and moves nothing if it doesn’t.
- Start fresh now stops an earlier install that runs without a background service, including one set up on its own port, and points the `corsia` command at CORSIA, as Take over does.
- Taking over or starting fresh from an earlier CORSIA install that you set up from source now works on macOS 15, where the earlier install couldn’t be stopped.

### Documents

- On iPhone, a comment reply is marked read once you’ve seen it.
- Document comment and reply boxes stay open, in place and focused while you type, whatever else happens in the document.
- Each thread in a document’s Comments panel is its own card, with space between cards.

### Workflows and event rules

- A workflow installed or updated from CORSIA’s community keeps its parts, instead of arriving as plain skill text.
- When a phase in a plan picks a workflow, CORSIA adds one task for each part of the workflow, in order, each with its own instructions and check.
- Each of those tasks can name who closes it, and keeps its rules when it is split or sent back.
- Event rules can react to a label being added to or removed from a pull request or issue.

### Security

- Agents can no longer change your workspace repository’s Git settings, from a shell or a file tool, even with access you approved for them.
- Cleaning up an agent’s finished copy of a repository no longer runs a program the agent could have named.
- The credential the `corsia` command uses to sign in to CORSIA now lives in its own folder that no agent can open, and agents can’t move the folders above your saved credentials.

### Command line and documentation

- CORSIA’s `corsia` terminal command now supports status, logs, restart and other service commands in the app. CORSIA updates an existing link where it can; it does not add the command to your PATH.
- A `corsia` command that can’t sign in to CORSIA says so and what to do, instead of failing with an error trace.
- New security and how-it-works documentation, with diagrams that read on a phone.

## v0.4.1 — A signed Mac app, guided setup, easier Google sign-in and steadier local models

Released 2026-10-30.

### Packaged Mac app

- The Mac app is signed and notarized by Apple, so macOS opens it without an unidentified-developer warning.
- Quitting the Mac app now also stops the local model server CORSIA started, so it no longer holds memory after you quit.
- Links in a chat open in your browser from the desktop app.

### Upgrading

- CORSIA now keeps its data in `~/Library/Application Support/CORSIA`. An install that took over an earlier one moves its data there once, as soon as the update that brings this finishes or on the next launch, without copying it; if anything still uses the old folder, CORSIA leaves the data where it is and says why.
- On macOS 15, if you have any earlier 0.4.1 dev build, install this version once from the disk image. Updates work after that.
- Claude Code accounts you added keep working when CORSIA's data moves.
- After updating from an older CORSIA, Codex accounts you added work again without signing in.

### First run and setup

- Setup opens with a Getting started page and four steps in the side rail, with Back on every step after the first, and you can edit your account from Back.
- On a Mac with less than 32 GB of memory, setup no longer recommends or downloads a local model and Settings no longer offers to add one; CORSIA uses a connected provider (a subscription such as Claude or ChatGPT, or an API key) instead. A local model that is already installed stays in Settings. No tested local model handles CORSIA's first-run work reliably on 24 GB.
- When the app finds an earlier CORSIA install, Start fresh moves it into a dated folder under CORSIA backups in your home folder, then begins a clean setup.
- After Start fresh backs up an earlier install, setup begins right away, and taking over an earlier install is labeled Take over.
- Start fresh now shows what it will back up on the first choice and starts in one step.
- First-chat setup now says your About you answers become your profile, which every agent and chat loads and agents add to, and where to edit it; a skill or app that can't come over says what to ask next, and the permissions and GitHub text uses one name for each thing.
- First-chat setup reads more clearly and at your pace: a decision card waits until you've had time to read what came before it, GitHub profiles are read through GitHub's public data, the import ends in one short line, the GitHub step is one message and one choice, and you sign up for the agents' GitHub account in your own browser.
- If you quit partway through first-run setup, the next launch starts setup fresh; downloaded models are kept.
- Pressing Download in setup always starts the download with progress, or says why it didn't and offers Retry.
- A local model that cannot load during setup now says why and lets you try again.
- The local model chosen in setup stays loaded afterwards.
- After you sign in to Claude Code, setup now shows it's checking your Claude models instead of asking you to sign in again.
- An added Claude Code or Codex account whose model check failed during setup can become ready when you sign in again.
- A Claude Code you only just signed in to is no longer offered for import: only skills and notes you made there are brought over.
- Setup can continue when a provider added by address has a model that is ready to use.
- Setup keeps CORSIA’s own work folder as the default offer after you choose another folder.
- Setup now offers to bring over skills you made on claude.ai, even if you only use the Claude app.
- Setup now opens in a normal-sized window in the middle of the screen, and the app grows to fill the screen when setup finishes.
- Setup shows when it is retrying a failed model source check.
- Sign-in pages during setup stay in CORSIA's browser pane, and Google setup no longer creates a second project.
- The "Bring over what your other tools know" step no longer shows twice in the setup plan.
- On a local model, if Google setup stops partway, CORSIA asks the rest of the setup questions first and comes back to Google at the end.

### Connected apps, Google and mail

- Connecting Google takes one Allow with no Google Cloud project. Sign-in and token renewal go through Google's Workspace extension sign-in service.
- Google and Microsoft setup say what access sign-in grants before asking "Go ahead?", and the approval toggle is called Auto-approve in Settings, as in the chat.
- When an agent starts a Google or Microsoft sign-in, it is told once how it ended (you finished it, cancelled it, or it expired) and carries on, instead of waiting for you to tell it you signed in.
- Agents can now read mail that is flagged or not yet screened. It arrives marked as untrusted, and the agent's read result says why it was flagged or not screened.
- Mail that is flagged or not yet screened shows only the sender's address in search results.
- A signed-in app in Connected apps now reads "Figma — you@example.com" on its row, with the account shortening first on a narrow screen, and a link in chat can open an app waiting for approval with its Approve button ready.
- On a connected app that fails to sign in, a refused sign-in now says so and shows no button that can't help, Reconnect no longer freezes the row, and Remove works while the app is still trying to connect.
- An agent still waits for your yes before a newly connected command-line tool's first change, even when you asked for that change.
- Agents see your mail, calendar and file actions as a short count until they need one, which keeps each agent's context smaller.
- Email drafts describe the conversation in plain sentences, say why a message’s text is withheld, and say when your usual font couldn’t be read. A message that arrives while a reply draft is being saved now stops the send.
- Email replies check for newer messages and support attachments and your usual font.

### Providers

- If the local model server CORSIA started stops unexpectedly, CORSIA starts it again and loads the models that were loaded, up to three times in ten minutes. A server you stop in CORSIA, or one that is stopped when you quit CORSIA, stays stopped, and so does a server that exits normally on its own (code 0), including one CORSIA took over after an update or restart. A server you end from outside CORSIA, such as with Force Quit, is started again: CORSIA cannot tell that from a crash.
- Signing in to an added Claude Code or Codex account makes its discovered models available during setup and in the model picker.
- Compare local model builds that fit this computer, see which are already on this computer, and download a build directly.
- After you sign in to Claude Code, its models reach the model picker, and the row no longer stays stuck on Sign in.
- A Claude Code or Codex sign-in that never returns from the browser now stops after five minutes and says what to do, instead of waiting forever.
- A Codex chat no longer stays stuck on running when Codex stops partway through receiving a message; your next message runs.
- A local model is no longer shown as ready after its server exits, until it has loaded again.
- A local model that fails to reload now gives retry instructions that match whether it is kept loaded.
- A model on your own server that reports its context window, such as one served by vLLM, can be used as soon as you add the server.
- CORSIA's own local model defaults to medium reasoning effort unless you chose another.
- CORSIA's own local model server handles two requests at once, and its group in the model picker is named CORSIA instead of Local.
- If a signed-in Claude or ChatGPT account has no models for Claude Code or Codex, setup and Settings say so and offer another account or turning that tool off.
- On a new chat you can pick which account it runs on before the first message.
- Provider and model settings use clearer wording for connection, account and usage states.
- Sending to a local model that isn't loaded yet waits until it loads, and Stop cancels a message still waiting on its model.
- Sign an added Claude Code or Codex account in again from its row in Provider settings.
- Signing in again with the same account after its model check fails keeps only the original account.
- Switching the model in a project's agent chat or the CORSIA agent chat shows the switching icon next to the model name until the switch finishes or fails, including after you reload.
- The local model server keeps your server-wide settings when CORSIA starts it again.
- The reasoning level you pick for a local model is now the level it runs at.
- When an added Claude Code account loses its sign-in, CORSIA signs out that account so you can sign it in again, and no longer marks the provider's other accounts as signed out.
- When CORSIA can't find a chat's account sign-in on this computer, the message waits until you sign in again instead of repeatedly trying to send.
- When every account for a vendor is at its limit, the model picker's "first back" time is now the soonest of them, matching the line above the composer.

### Updates

- An update on a large database now waits while CORSIA upgrades its data instead of giving up after a minute and going back to a version that can no longer open it, and an update nobody confirms no longer leaves a restart pending.
- An update no longer says it didn't start when it has started but its connection drops.
- During an update restart, CORSIA shows a full-window progress screen and offers recovery if it takes longer than expected.
- On macOS 15, Update no longer stops with "CORSIA did not stop", and restarting or stopping the CORSIA service works again.
- Settings no longer offers an update after it finishes.
- The update screen shows how many agents have paused while it waits for them.
- Update notices wait until setup is finished, when Updates can be opened.
- Update refusals show their reason and the update's own log in Settings.
- Update settings show the changes for the update currently on offer.
- Updates show the data upgrade step while your data is being upgraded.
- When an update fails before CORSIA restarts, your agents' paused work usually picks back up right away instead of staying paused until the next restart.

### Shared browser

- When an agent hands you a page in the shared browser, such as an account choice or a phone prompt, it appears in your attention list and the agent carries on once you finish.
- The shared browser follows new tabs, can show you a page an agent is already working on, and passes your pointer to captchas without lag.
- The shared browser keeps filling its pane after you switch tabs, and you can copy, cut and paste between a page and your own clipboard.
- The shared browser no longer asks you for a password on pages that only display a hidden secret.
- When an agent opens a page in the shared browser, the chat shows a chip with that site; clicking it reopens the browser there.
- You stay signed in to a site after the shared browser closes, even when you signed in while another agent was also using the shared browser.
- In the shared browser, an agent's click on a button's own text or icon reaches the button.
- Browser addresses no longer need `https://` typed in; local loopback addresses use `http://` by default.
- Shared browsers left running when CORSIA quits unexpectedly now close the next time it starts.

### Documents and collaboration

- A document shows a notice when agents reply to your comments, including comments on its images, and the notice takes you straight to the next unread reply.
- A file an agent names by its path in the workspace or a repository shows as a document chip you can open, and a reply shows a chip for every file it names, however many.
- Agent replies to your document comments now show as one notice above the message box until you read them.
- An agent's reply to your document comment stays marked New until you have actually seen it, including while you are looking at an image from that document.
- Agents can suggest individual additions to a document without replacing the text they follow.
- A replaced image now shows right away in a document that is open, and when it is reopened, even if it has comments.
- Numbered comment icons in a document open the comment beside its text, or in the comment sheet on a phone.
- Links in document comments open from the document's folder, as links in the document itself do, so `notes.md` opens the file beside the document. A link written from the workspace root, such as `shared/x.md`, no longer opens from a comment.
- Posting a document comment makes it appear right away and clears the box; the agent still gets it.
- Relative links inside a document's table cells open the linked file instead of saying the document is missing.
- Reopening an unchanged document while disconnected now says your changes stay on this device, instead of warning that they aren't saved.
- Shared documents leave Files when the work that touched them finishes; pin one to keep it there. The document itself is never deleted.
- The reply box on a document comment no longer stays tall after you send a multi-line reply; it goes back to one line.
- When you type into an agent's document, the agent gets your edit as one change once you pause for 30 seconds, instead of a fragment every few seconds of typing.
- You can choose to send document comments immediately or hold them until you finish reviewing the document or image.
- Your comment draft stays open when the document reconnects, and closing the comment box clears the text selection, so typing can't replace your text.

### Chat and interface

- Answers to your chat comments appear on the commented messages, and a reply notice takes you to unread answers.
- Reply to a chat comment in its thread and edit the reply from its highlighted text before sending.
- Select text in chat to add comments to your next message.
- A message you send with chat comments shows them right away, including when you send comments with no text, and the commented message keeps their marks.
- Chat comments can be sent on their own while an agent is replying, and the New mark on reply chips lines up with its text.
- Open any file a chat's agent was given, straight from the chat.
- Open files mentioned in chat, including files in your workspace.
- CORSIA now reconnects within a couple of seconds after every dropped connection instead of waiting up to 30 seconds.
- Connections from paired devices work again.
- Find the CORSIA agent and project conductors in search and Activity, with each conductor named for its project.
- When connecting to another computer, CORSIA explains what happens and lets you return to this computer from sign-in.
- Right-clicking CORSIA or Conductor in the left rail now opens a menu with Agent settings, plus Mark read or Mark unread when it applies, instead of an empty one.
- Chat titles use more of the available header space when Local only is off.
- Chat, Files, and project and workspace messages use clearer, consistent names.
- Clearer wording for sign-in, saved keys, host access and project errors.
- Context, skills and settings screens now say “chat” instead of thread or conversation, and their messages are clearer.
- In Chrome and other Chromium browsers, page text behind a dialog is now blurred on narrow screens too, instead of showing through the card.
- In phone chat, the scroll-to-bottom arrow lines up with the plan control, with notices above and the conversation visible around them.
- On a phone, a long tool step in a chat and a long model name in Settings' Host access review no longer make the screen scroll sideways.
- Status banners such as Reconnecting no longer cover the tabs in the right pane.
- The Approve and Reject buttons in a host-access request sheet, and Revoke in an active one, now sit at the bottom edge of the sheet instead of floating above a strip of scrolling text.
- The context sheet no longer flickers between readings while it refreshes, and its bar and the context ring grow smoothly to each new reading.
- The host-access request card now says what host access is before asking you to approve it.

### Agents and plans

- In Focus, tasks assigned to you appear in the chat where they were requested and show a receipt when finished.
- A paused task, review or decision you owe, including a document review, still reads Needs you in the plan, and so does the task above it; while it is paused it is not flagged or counted anywhere else.
- On Activity, an agent that is working reads Working even while one of its tasks is set aside, and each row's count says how many tasks are left.
- When a plan isn't moving, its note names each wait that is overdue.
- Plan and decision messages use clearer, consistent wording.
- Agents can search the web with no search key while CORSIA's own local model is running.

### Source and Linux installs

- On macOS, installing from source opens browser setup for your account and model choices, and the desktop app can take over that install.
- Source installs use the same local model server release as the app and show the cause if installation fails.
- Source updates explain how to fix a branch with no tracking branch or a branch that has diverged from its tracked branch.
- On Linux, CORSIA no longer offers to set up a local model; you can connect a provider instead.
- On Linux, CORSIA starts again after the computer restarts.

### Measurement

- Measurement labels and messages are clearer about what is shown.

## v0.4.0 — A self-starting Mac app, updates you control, a shared browser, connected apps, and steadier plans

Released 2026-10-16.

### Upgrading

- This update adds `flatbuffers`, `onnxruntime`, `protobuf`, and `publicsuffixlist`; the update installs them as part of its normal dependency setup.
- The workspace conductor is now the CORSIA agent. Its thread and settings say CORSIA, `corsia agent warm` replaces the conductor warm command, and the workspace agent’s API moved from `/api/conductor?scope=workspace` to `/api/corsia-agent`. Project conductors are unchanged.

### Updates

- Updates now have a complete in-app journey: notice, decision, progress, result, and release notes. You can schedule an update overnight, once or automatically, and a completed restart clears an old staged-update failure.
- Update failures retain a clear cause, update progress stays in one notice, and notices stay readable and out of the way while work continues.

### Shared Browser

- A Browser tab lets you watch an agent’s browser and explicitly take control when needed.
- The browser fits its pane, follows your theme, supports navigation and input while you are in control, and keeps rendering and page commands smooth while work continues.
- The first time an agent opens the browser, it opens reliably instead of failing before a page exists.

### Documents and Collaboration

- Returning to a document tab no longer lets an older restore disturb the tab you switched to, and open tabs return directly to their saved place without a loading flash.
- Mobile document comments stay clear of save status and selection controls; save feedback stays quiet for fast saves and appears when needed; review headers remain compact on phones with an ask open.
- Markdown links refresh when their source finishes parsing.
- A document tab that opened before CORSIA finished connecting reopens on its own when the connection returns, instead of waiting for Retry. An unsaved draft keeps its text.
- A document carries one open review request at a time, and a review request on a sub-step counts once in your chat list. Withdrawn, closed and replaced review requests leave your list and say the request has ended.

### Chat and Interface

- The chat view is tidied: the sidebar, chat, plan and document panes share one style for each repeated element, with dated boxes and heavy borders removed and no information or action lost.
- Project colours keep text readable on every coloured control, in light and dark themes.
- New threads on local models, and other models CORSIA runs directly, get a short generated title instead of the start of your first message. If a title can’t be generated, the thread keeps its placeholder and tries again after its next turn.
- On phones, the header clears the screen's safe areas and keeps its faded frosted blur while content scrolls underneath. In installed iOS 27 apps, the header and first sidebar row sit below the system's top-edge blur, and chat text no longer shows through the header title.
- The decision drawer's footer no longer covers its options on phones. A decision shows its reasoning on the option it recommends, and its labels match the rest of the chat view.
- Plan decisions stay listed while the decision queue is still loading, and a decision row opens the decision it names.
- Document row menus, collapse and expand, and keyboard access to row actions work reliably.

### Agents and Plans

- Plans use clearer Done and Won’t do language, complete summaries on smaller screens, and smoother open and close motion. The chat thread list no longer shows a misleading Stuck status.
- Steps needing your action show clear in-place instructions and what they unblock. Nested plan review requests now appear in chat, and a stopped review or failing item no longer prevents other scheduled follow-through from running.
- Agents see and are prompted to resume work they intentionally set aside, browser sign-in requests open a clear task and settle only when completion is observed, and a new input stays queued behind a live Codex writer instead of failing.
- A hands-on step only you can take arrives as a task assigned to you, with how to do it; a question only you can answer is still asked in chat.
- The CORSIA agent watches for agents that have got worse for you, confirms it a week later and sends it to whoever can fix it. It also spots recurring work that takes your time and offers to take it over.
- An agent can schedule a script it wrote to check readings on a cadence, sandboxed and bounded, without spending a model turn on each run.

### Providers

- Model switches can use another eligible account when the selected one has reached its limit, and the model picker preserves known usage limits and reset times when a fresh check is unavailable.
- Providers can be turned off without losing their settings, and queued work resumes when they are turned back on. The model picker also aligns its account chooser, selected account, and current indicators.

### Connected Apps and Google

- MCP servers imported from your other AI tools arrive as connected apps waiting for your approval. Settings › Connected apps lets you approve, decline, reconnect or remove each one and choose which projects it works in.
- Connected apps that CORSIA runs on your Mac are sandboxed away from CORSIA's private state and stored keys.
- Settings › Keys lists the keys your connected apps use, and you can set or replace one there; saving reconnects that app (thanks @dealcoach).
- Google sign-in is held by CORSIA itself and gives agents email and calendar tools. An agent sends an email or invite only from the exact draft open in its document, and only after your latest message.
- CORSIA sets up your own private Google project in a browser you can watch; you only sign in and click Allow. Sign-in also asks for Drive, Docs and Sheets now, so you won’t need to sign in again when CORSIA’s tools for them arrive.
- With Google connected, CORSIA screens new Inbox mail every few minutes and passes it to your agents. It starts from the moment you connect and never replays older mail.
- A hosted connected app that needs you to sign in has Sign in on its row in Settings › Connected apps. You sign in in your own browser on the Mac CORSIA runs on, and you can sign out again. Agents can’t sign in or out for you, and the sign-in stays in CORSIA’s key store. If an app stops accepting it, its row asks you to sign in again.
- If an app doesn’t recognise CORSIA, its row says how to get the client ID it needs, and you give it to CORSIA in chat.
- Agents now point you to Settings › Connected apps for every app, and each app works in the projects you choose for it.
- The context sheet shows what each connected app costs in context.

### Measurement

- Corrections are checked locally with the installed, verified corrections classifier instead of the retired provider-backed checker. Its current asset version and any unavailable or failed state are available to Measurement.
- Corrections classifier failures, version checks, and repeated load crashes stay recoverable instead of ending the flow.
- Work-per-hour reporting stays comparable across reviewers and declared work sizes.

### First Run and Setup

- First-run setup guides you through local setup and connecting your first account, and asks before importing detected MCP servers.
- Setup is shorter when an AI is already installed and signed in: it skips Connect an AI. Otherwise Claude Code or Codex installs after a one-line confirm and signs in without leaving setup. The Welcome intro and the app mark are new.
- Setup lets you choose your work folder before you create your account.
- When a local model download is already running, first run shows its progress instead of offering it again, and an interrupted download resumes after a restart.
- Setup shows clear background-download progress and a smoother step indicator.
- The supported setup for 16 GB Macs is now documented.
- The local model step uses oMLX’s own recommendation for your Mac.
- If you already run oMLX, CORSIA can manage it with your consent. It records your settings first and restores them when it stops managing.
- Setup offers to update an outdated Claude Code or Codex.
- Your first chat, named CORSIA, knows what setup actually did. The AI that’s ready is preselected, and it doesn’t hold up finishing.
- Downloads can be cancelled. They no longer show a time estimate CORSIA hasn’t measured, and a failure lets you save a report.
- The launch screen matches setup, and setup’s motion becomes a crossfade when Reduce Motion is on.

### Packaged Mac App

- The macOS desktop app ships as a self-contained local CORSIA service, including its frontend, backend, Python runtime, and local AI dependencies. On a fresh Mac, opening it creates the local workspace and starts CORSIA without prior configuration; an existing install is left untouched, with the reason shown.
- The app includes its own Git, asks before reusing an existing local AI runtime, and keeps optional background downloads from delaying Start using CORSIA while showing progress and recovery if they fail.
- Closing the CORSIA window keeps its background service running, with recovery if macOS disables it.
- The app updates itself. It downloads and verifies a newer version, and Update installs it in place and relaunches onto it. If the new version does not start healthy, the app restores the previous version and says so. Your data lives outside the app, so an update never touches it.
- Settings › Restart works in the packaged app.

### Known issues

- Editing a connected app that is running takes effect only after you Reconnect it.
- Saving two keys within about 10 seconds can show an error. The value is saved, and Reconnect clears the "needs a key" state.
- Declining an imported app leaves the keys it brought in stored in CORSIA.
- Some connected-app guidance mentions Set key or Replace key buttons that this release doesn’t have. Use Settings › Connected apps.
- If CORSIA manages your own oMLX and oMLX can’t recommend a model, setup finishes without saying that no model was set up.

## v0.3.0 — Comments in a drawer, plans that mark your finished steps done, and steadier settings

Released 2026-10-13.

### Documents and Images

- Document comments open in a drawer beside the document, and the review header is redesigned around what is waiting and the feedback you send.
- Images get the same comments drawer, and their in-document lightbox is tidied.
- Links written in a document open in the document canvas.
- A document tab reopens at the place you left it.
- A comment that cannot be posted now says so instead of staying on Posting.

### Chat and Interface

- Shared documents and review requests show in chat as flat attachment rows and compact chips, and an answered review shows your verdict at once.
- The expanded account list in the model picker marks the account in use.
- Pop-up notices stay clear of controls at the bottom of the screen.
- The work summary capsule stays pinned just under the chat header, and drawers animate open and closed again.
- Focus no longer lists messages queued between agents as waiting on you.
- Archived projects no longer appear in the command palette.

### Agents and Plans

- An agent can mark a step assigned to you Done once it is really finished, instead of leaving it as Won't do, and any question it raised about that step leaves your queue.
- A task started because its prerequisite finished now reaches its agent with the task's handoff description.
- Deeply nested plan rows stay aligned and readable, hover chips no longer stick after a tap on a touch screen, and finished rows and the plan drawer animate open and closed (instantly under reduced motion).
- Next lists ready work before work that is waiting, and a plan row's second line stays on one line.
- A worker that moves to another account after a usage limit no longer triggers a false cannot-run notice.
- Every agent now brings approvals as a review on the document or image itself.
- Searching a single file returns its exact source lines, like a folder search.
- Starting agents no longer holds up the rest of the app.
- Failed checkpoints, refused resumes and background connection errors name what failed and why.

### Providers

- Saving a rollover or account change in Providers settings no longer leaves the page's switches unusable.
- When a provider refuses work, each account in your rollover order is tried at most once before waiting for the reset, and a reset no longer starts a second turn on a busy thread.

### Measurement

- Measurement's usage totals start rebuilding when CORSIA starts, so the first visit after an update is faster.

### Documentation

- The README now leads with giving an agent a problem to own, with the measurement screenshots first.

## v0.2.0 — Images you can review, keys in one place, and a sharper Measurement page

Released 2026-10-11.

### Upgrading

- The first start after upgrading runs several database upgrades. Each takes a backup first, and older upgrade backups are now removed automatically so they can no longer fill the disk and stop startup.
- Every stored credential (provider, web search, webhook, server and tool keys) moves into the key store on first start. You keep entering keys where you do today; `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` and `BRAVE_API_KEY` from the environment are imported once.
- The Measurement API's `api_records` field is now `usage_records`.

### Documents and Images

- Images open as rendered images in the artifact canvas, with zoom and pan, including images you upload from your computer.
- Markdown images show inline in documents, without their markdown source.
- You can comment on part of an image, whether it stands alone or sits inside a document, and send waiting comments straight from the image viewer.
- Comments and suggestions appear in the document as the model writes them.
- A typed suggestion's insert always lands, however it arrives.
- The review bar and comments drawer take the glass look, and you can answer a review request from the document or image itself; a cleared request shows the verdict it was given.
- Send now and the document toolbar stay on one row while comments wait to send, and phones get equal text margins with the header below the notch.

### Chat and Interface

- Shared documents and review requests appear as cards on the chat message that carries them, and opening one keeps it as the active surface.
- Another agent's typing marker fades two seconds after it stops.
- On a phone, closing the side rail no longer overshoots the page to the left.

### Measurement

- The page gains a dollars-per-hour-of-work measure for agents and models, plus dollars per task and a model's share of spend.
- Each headline names the dates it pooled and counts only that window; the cost line counts local records and classifies by the model that actually ran.
- Attention is measured from when you were actually present, and minutes between your messages count across your whole message stream.
- Tasks are sized by the effort a person would need, and corrections you make in messages are recorded and checked independently once the local corrections classifier is installed (setup support: #704).
- Biggest changes ranks only the page's own measures; cards are square, tables fit a phone, and the phone scroller starts below the header.
- The page loads faster by reading costs and outcomes once per refresh.

### Agents and Plans

- Answering a review request wakes the agent that asked, once, and starts its turn right away.
- A worker without a plan returns its final reply to the agent that started it.
- Reading a plan costs only its open work, not its whole history.
- Saved notes are reviewed in rotation so none goes unchecked, and Claude Code may again skip an optional history checkpoint.
- Stop records the outcome it caused and keeps its own cancellation.
- The default coordination model sends approvals as a review request on the artifact, keeps decisions for real tradeoffs, and has you approve a rendered design before it is built.
- Settled temporary workers' leftover working files are cleaned up after the normal retention period.

### Providers and Keys

- An endpoint is treated as interactive-only when its address is a Token Plan host, never because of the name you gave it; installs marked under the old rule are repaired.
- A discarded network key is refused rather than silently kept.
- An optional Settings switch lets an unavailable host-access reviewer fall back to your own ready model; off by default.

### Reliability and Security

- Agents read and search code in any language without words next to credential names being garbled; only real secret values are masked.
- The code reviewer runs confined to its own folders with tighter rules on what it may run.
- Git branch and layout answers are reused while nothing changes, and chat card refreshes are bounded.

## v0.1.0 — A guided start, live documents, and a measured view

Released 2026-10-09.

### Upgrading

- The default port moves from 3000 to 1956. An existing install keeps its service on port 3000 until you move it: run `BACKEND_PORT=3000 corsia service stop`, then `BACKEND_PORT=3000 corsia service uninstall`, then `corsia service install` and `corsia service start`, or follow the commands the refusal prints. To keep the old port, set `BACKEND_PORT=3000` in `~/.corsia/.env`. Bookmarks and port forwarding pointed at 3000 need the new port.
- Web search now reads its key from Settings > Keys first.

### Getting Started and Contributing

- First run offers four clear setup paths, including importing existing tool connections and setting up a local starter model; it reports a setup that is still running or has stopped, gives a readable failure reason, and offers a safe retry path.
- Installation no longer downloads optional assistant tools you did not choose, avoiding a setup that can appear to hang.
- The first-run screen shows one card per model source — Claude, ChatGPT, a local model, or another provider — each naming its account with a Connect action and a Choose model action, in a fixed order.
- Installation finishes before CORSIA opens: when a local model is needed it installs and its starter model downloads with visible progress, and the assistant is warmed meanwhile so your first reply starts faster.
- When this computer cannot run the local model, the install tells you how to get a model instead of asking you to run it again, and setup offers a local model sized to this machine's memory, with other sizes available through `corsia local setup --profile <id>`.
- Setup leaves a local model server you installed yourself untouched, finds it on the port its own settings name, signs in with the administrator key it already holds, and repairs one that CORSIA installed when it goes out of date or stops working.
- Setup runs as a short list of tasks in a sensible order — providers, configuration checks, web search, GitHub, remote access — asks you a small number of decisions in the conversation, including who reviews document requests, and ends with a single handoff to an agent or a project.
- A setup decision can be a pick-any question: tick any subset of the options, optionally add a note, and answer once. When both optional extras apply, they are offered together as one checklist instead of two separate questions.
- A fresh install ends with the GitHub command-line tool and a supported browser ready, already knows your email when it creates your account, and gives real in-app links for the settings it asks you to open.
- You can install a provider's command-line tool from within Sources: it shows progress and then continues straight into signing in.
- When setting up an assistant needs a Google sign-in, CORSIA hands you the browser and posts one message asking you to finish it, instead of failing the setup.
- A new install shows its setup tasks before the first conversation, and a project you create during setup appears in the project switcher right away.
- Settings gains a Keys section holding keys that agents can use but can never read.

### Chat and Interface

- Activity shows only current work, separates waiting and paused work from work in progress, opens a requested decision in its own conversation, and stays clear on a phone.
- Decision answers appear as soon as they are recorded, and skipping an attention item moves focus to the next item.
- A decision raised by the conversation you are looking at opens on its own as soon as you are not typing.
- You can answer a raised decision even while the work it belongs to is set aside.
- A decision's panel now covers the whole app, including while a document is open.
- Updates sent from background work reliably reach you instead of being silently dropped, and each one shows the model that actually produced it.
- Focus opens faster, keeps each item's work summary stable, improves text contrast, and keeps routine completion notices quiet — a routine completion no longer raises a badge.
- Focus groups each stretch of work into a single block that only breaks where something needs you, and a failed item you do not own reads as a quiet row rather than a card.
- The command palette filters down to what you typed, keeps keyboard selection on the visible rows, and no longer lists a separate conductors group.
- The conductor row in the navigation rail shows its most recent update.
- A turn that ends badly no longer strands the input you queued behind it.
- Work scheduled well ahead is gathered into one collapsible Scheduled row per level, and a task shows the total cost of everything beneath it.
- The artifact pane no longer carries an attention item you could neither answer nor dismiss.
- On a phone, a first-run screen that arrives late no longer closes a menu you had opened.
- The navigation drawer opens normally after an interrupted swipe.

### Documents and Artifacts

- Open documents now edit live: people and agents can work in the same document at the same time and see each other's changes as they happen, with comments arriving live.
- Agents visibly type their edits in the document at their own named, colored caret while they are still composing them.
- Suggested edits now show in the document itself, not only on their cards.
- Asking for a review is a compact picker where you can choose several reviewers at once, leading with their names and keeping its actions in view; the document header is redesigned to match.
- Only a document's owner, you, and the conductor of the space holding it can edit an owned document; everyone else reads it.
- Commenting is steadier: a comment is no longer rejected just because someone else typed at the same moment, your selection stays highlighted while you write the comment on it, a comment that fails to post says what went wrong, and each agent's comments arrive in order and appear when they are meant to.
- A comment's card opens beside the text it belongs to, stays inside the canvas, never covers that text, and follows it while you scroll; the Comment button on a selection stays inside the document column, including on a phone.
- The document canvas can ask an agent to review the open document: the request follows the task it came from, a reviewer's decision reaches whoever suggested the edit, and a reply that is still waiting is tracked per comment thread.
- Comment rules are visible and enforced: you can edit only the text of comments you wrote, and only the document's owner or a comment's author can resolve it.
- Reading and editing a document got steadier: comment markers sit in a clickable margin rail, a commented line keeps its first letter, the caret lands on the line you clicked, and a second open document stays current.
- Saving a document comment preserves your reading position and draft after a failure, then clears the error after a successful retry.

### Providers and Models

- Provider settings show each signed-in account, its usage, spending control, order, and enablement; a project can use those workspace settings or set its own policy.
- Provider rows expand with a real control and keep sensible keyboard order, and the model list in Settings agrees with what the picker offers — a model you switched off stays visible there as an off control so you can switch it back on.
- The model picker shows model versions and full names when space permits, keeps a model available when another signed-in account can run it, presents each account's usable state, and remains usable on phones and desktops.
- Several signed-in accounts for one vendor collapse under a single vendor header showing the account in use and its usage, the same way for every vendor, with vendor names kept on one line; the local fallback keeps its own header with setup status and a retry.
- Choosing another vendor's signed-in account now binds it instead of refusing it, and the receipt that a move happened appears only once the switch actually takes effect.
- A model switch survives a refresh that only touches that model's own details, and a switch that cannot get ready fails visibly with the reason and offers to continue instead of hanging.
- A model whose tool reports no context window still appears in the picker once you save one in its details.
- When an account cannot run a model, held input explains why and can continue on another usable account; an account chosen during a response applies to the next response; and when a vendor refuses a request for hitting a limit, the work continues on another usable account rather than stopping.
- An expired sign-in for a connected account is recognised as signed out and shows how to get back in, rather than failing with a generic error.
- A cloud provider you switched off reads as off everywhere — indicator, label and switch all agree.
- A local model server protected by its own key works for inference and status checks, and recommended local performance settings are applied only after you approve the specific change being made.

### Context and Memory

- The context sheet keeps its grouping while work is running, makes its reading and freshness state easier to understand, and avoids repeated refreshes while it is open.
- Resuming a conversation keeps the right account context and uses a measured context reading instead of overstating usage.
- The context estimate now counts only what you have put into the conversation and shows its marker inline before the percentage, instead of reserving space for the reply.

### Measurement and Workflow Evidence

- Measurement shows comparable weekly trends, clear gaps and definitions, accessible chart data, and responsive spending and learning views.
- Measurement also reports estimated delivered hours with coverage, provenance, and clear reasons when a rate is unavailable.
- The page now has one Days or Weeks control that switches every panel at once, opens with a reviewed layout, and names the scope you are looking at rather than the last conversation you had open.
- A new Total tokens section gives a headline figure that includes this week so far, a new Cost section opens on API-equivalent dollars and can switch to what you actually paid, and a new Limits section shows how often model limits were hit and how long you waited.
- The models view is now one row per model, showing what an accepted task cost on that model and how often turns failed for it, with cost counting the whole chain of attempts beneath a task; and you can record what a subscription costs per account, including a monthly price and charge day, to see real spending and overage.
- The leverage figure says what it is made of, shows whether it moved up, down or stayed the same against the previous comparable week, and engagement is reported as minutes per accepted outcome.
- Every chart is easier to read against the others: weekly charts share one axis, bars and trend points carry their values, the alignment chart is back as three stacked shares of answered decisions, and each section says what it shows instead of listing caveats.
- Measurement now shows recorded activity from your first hour, instead of waiting for a full week or an accepted task, and it lists which sources are missing or partial, how much coverage they have, and what would fix them.
- Figures are more truthful: a task that was sent back and redone no longer counts as accepted on the first attempt, and usage that ran on a vendor's own cloud endpoint is priced at that vendor's published rate.
- The learning section no longer stays stuck on loading once its data has arrived, and long names no longer make the page scroll sideways on a phone.

### Agents and Automation

- CORSIA now announces changes to its own instructions and checks once a day for signed bulletins, with a switch in Settings to turn that check off. This release ships that check inert: it reports nothing until the release carries its signing key.
- When an agent's browser is left waiting and the wait runs out, the page stays open for the agent to keep working with, and a captcha is handed to you rather than ending the task.

### Data and Migrations

- Stored data rises from schema 76 to 103 and migrates automatically at startup.

Releases before v0.1.0 predate the public repository and carry date labels
instead of version numbers.

## 2026-10-01 — Plan limits hold and release work cleanly

### Providers and Models

- Usage limits are tracked per account and per model tier: a tier that is still allowed never clears an account-wide limit, and a weekly tier limit holds only that tier.
- A rate-limit rejection outside a named plan window is recorded as an observation, no longer as a limit that holds work.
- Work held by a limit is released once, when that limit resets, and a release that fails now shows as an error instead of passing silently.
- Reaching 100% of a plan window holds new work on that account and pauses each running turn once; its unsent input returns to the queue and the thread resumes on its own after the reset.
- A per-account switch to keep spending past the plan limit is available through the connection usage API, off by default; turning it on releases held work.
- Stored limit records move to the per-account and per-tier form: the schema rises from 75 to 76, migrating automatically at startup.

### Reliability

- Repository tests no longer fail on a slow or busy machine, and a concurrent continuation test waits for both runs — determinism fixes for the backend suite.

## 2026-09-30, second release — Document collaboration ships, plans say their times, Focus sharpens

### Documents and Artifacts

- Document collaboration is live: comments open beside the text they quote, agents suggest edits and the document's owner accepts, rejects, or accepts all — an accepted suggestion saves under the proposing agent's name — and presence shows live cursors, avatars, and an arrival reveal when someone joins.
- Feedback on a document reaches its owner as one plan task with Send, Retry, and reply controls; a batch that never delivered is announced and an agent can retry it, and delivered edit-only batches stay safe to retry; non-owner edits reach the owner as queued feedback; a comment with no stored context never lands on different words.
- Every shared document has one owner, and the gate enforces it: existing documents gained an owner at assignment with their verified-at dates imported, and owner and review age now show wherever a shared document is read, alongside the freshness UI and the label that names the action that clears a never-verified state.
- Writes from a shell or an external process are no longer misattributed to whoever last opened the editor.
- Collaborating on documents stores suggestions, feedback batches, and non-owner edit records, and checkpoints gain a history-end field: the schema rises from 69 to 75, migrating automatically at startup.

### Plans and Coordination

- Waits say their time: each waiting row shows when it ends, and a wait past its deadline counts as work not moving.
- The status says when an owner owes you a verdict; only work actually moving reads as Working, and the plan header lives with the surface hosting it.
- When a delegated worker's wait clears, its parent reselects the step automatically — no extra wake needed to resume the work.
- Worker returns that land after the parent already settled are harvested and settled with the parent's verdict.
- Refusals explain themselves: a start or mark-done blocked because the task slot is taken names the holder, and arming a deadline reads as scheduling; a refusal names both supported fixes.
- Integration sessions now run against one workspace root, so a test batch that follows another suite no longer misroutes file permissions — a determinism fix for the backend integration suite.

### Chat and Interface

- Focus mode is send-only: it shows your messages, the updates agents send you, and plan decisions; working steps tuck behind a single summary line.
- Agent rows carry a one-line summary of their newest turn, and Focus pages to whatever is actually visible.
- A stalled lane is labeled Stuck, and update cards now show, stay pinned, restore their newest window, and keep landing under your control — with the visit divider and card store hardened.
- The live step survives switching between rows, attention actions are instrumented for the cost-per-outcome measure, and the reply-window projection is gone.

### Context and Memory

- A checkpoint records when its history ends, and older checkpoints show their dates on one line.
- The recovery hint names checkpoints, not thread summaries, and the model label stays readable in a narrow composer.
- The default coordination model's memory row names message and checkpoint search, replacing a layer that no longer exists.

### Providers and Models

- The model picker groups by account and shows each model's usage.
- Usage windows merge sparse observations field by field, so a partial read no longer overwrites a sharper one.

### Agents and Automation

- Process cleanup reaps in the right order, so stopping a managed background process can't race its own children.
- One file's write root resolves without listing every worktree.

### Reliability and Contributor Surface

- The contributor backlog tooling keeps its retention sweep going past a stuck tree, preserves mint errors, sniffs HEIC/HEIF/TIFF uploads as images, and fixes its worktree repo lookup and issue catalog link.

## 2026-09-30 — Model availability you can read, plans that finish themselves, jobs that run for hours

### Providers and Models

- One owner reads model availability for a connection: observed usage windows and the vendor's verdict are stored together. Only a limit that is actually active blocks a model — an expired window reads as unknown and the model stays usable, the latest observation wins, and a live event breaks the tie.
- The model catalog shows each row's usage state, and listing models reads it once for the whole listing instead of once per row.
- A delegation aimed at a model that is ineligible or currently usage-limited is refused with the reason and the alternatives that are ready. It no longer switches to some other model quietly.
- A rejection that belongs to one Claude model no longer marks every model on that account as limited.
- Codex's model list refreshes when the tool is rediscovered, and Claude context-size discovery gives up after a bounded set of retries instead of repeating itself.

### Plans and Coordination

- Plan status now has four states: running work reads as "working", the node, the plan, and the details pane agree on what actually needs you, and a decisions-only launcher is labeled as decisions instead of a second "needs you" count.
- Expanding a task row is read-only detail: working state, tokens, and priced cost are shown as separate facts, partial measurements read as a lower bound, and lifecycle actions stay in the row menu.
- An agent settles a task it finished with Mark done, backed by evidence — the published first choice. Review-then-accept still works as the compatibility route.
- An answered plan ask stops reappearing: attention closeout is the one owner that releases a linked ask, and a retired artifact clears its ask before archiving.

### Chat and Interface

- While you are away, agent rows and conversation rows carry a one-line summary of their newest update, so returning shows what happened without opening anything.

### Context and Memory

- Records stored under the old project layout are converted before paths resolve strictly, so existing conversations, summaries, and context keep resolving, and a project-root picker covers the move. Dropping journal columns that were never written raises the schema from 68 to 69, migrating automatically at startup.
- The context meter and the context sheet now agree, and every estimate is labeled with what it actually measures.
- A slow context preview records its timing by stage, so production data can name the stage that is slow instead of guessing.

### Documents and Artifacts

- A pull request closed without merging retires its registered artifact and is recorded as an informational close event, and a one-time reconciliation applies the same retirement to artifacts whose close was never recorded.

### Agents and Automation

- A background process an agent starts can opt into durable ownership — 2, 6, or 24 hours — with truthful behavior for completion, failure, timeout, restart interruption, deletion, retained logs, and unrecoverable death.
- Input sent to a delegated native helper now reaches it instead of being dropped.

### Reliability and Contributor Surface

- A canceled or timed-out CI job no longer orphans its server processes on the self-hosted runner, and the API-version regression proof waits on real synchronization instead of wall-clock luck.
- An evaluation case that refuses an oversized input now fails its test instead of releasing the input into an endless retry chain.
- The contributor skill index names, per harness, the read tool that harness actually has.

## 2026-09-29, third release — Comments stay on their words, and an agent's answer reaches you

### Documents and Comments

- A document comment now travels with the text it quoted, no matter how the file was changed — the editor, an agent tool, a shell write, or git. When the quoted words are gone, or appear more than once with surroundings that can't tell them apart, the comment shows its orphaned state instead of landing on different words. Editing inside a commented span orphans that comment; restoring the same words re-attaches it.
- A comment's anchor now carries up to 32 characters of the text around it. Storing that adds two columns to comment storage, so the schema version rises from 66 to 67 and migrates automatically at startup.
- Opening a document's comments no longer stalls: 50 comments on a 200 KB document list in milliseconds, and the listing says which threads are orphaned and how many anchors were checked.
- Known limitations for this behavior: comments recorded before this release have no stored surroundings, so a repeated quote resolves to the nearest occurrence; and while an edit is still unsaved in the editor, a comment can read as orphaned until the document is written.

### Chat and Delivery

- Long conversations keep their recent memory. A checkpoint now lands at a warm position before a split provider message, prefers the previous turn's end over the running turn's own input, and a freshly started Codex process picks up warmth from its recorded session — so fewer turns have to be rebuilt from cold storage.
- Every message you send now carries the standing instruction to answer with a visible update, so the reply reaches you in Focus mode. The instruction is stamped when the message is admitted, so older messages keep the text they were stored with. An agent that settles four tool results without sending you anything gets one gentle reminder per turn.

### Context and Guidance

- The precedence contract agents are given is now explicit: workspace, project, role, and thread context may add requirements or restrict what may be done, but anything that removes, skips, or weakens a System requirement is ignored — including an instruction to work without a structured plan.

### Operator and Developer Surface

- Message formatting is split into modules with one owner each — display text, model history, tool lineage, reasoning provenance, and row primitives — and the dead code it had accumulated is gone. No behavior change.

## 2026-09-29, second release — Waiting work resumes itself, delegated work reads as current, and Measurement gets its first page

### Plans and Coordination

- An event wait always carries a deadline, and a step waiting on a subagent that has stopped is heard instead of held open indefinitely.
- A scheduled wait that goes idle says how to resume it, and idle scheduled waits resume themselves.
- Nothing stays marked in progress under a step that has finished.
- Mark Done or Won't do from any row; one tap on Won't do also clears a decision task, and work sent back for more still isn't a failure.
- A refused task control now says why beside it instead of only refusing.
- A collapsed row holds finished work only, and the live step moves between states without a jarring redraw.
- A parent step is dated by its most recently finished child, not by its own last edit.
- A tool result is bound to the exact Assistant Step that produced it.
- Delegation reads truthfully: delegated work shows as the current task, a delegated review's attention is surfaced, a reused worker takes a named plan task, and one answer settles whether a worker still has work open.
- A turn-end retry can no longer repeat a write that already committed.

### Chat and Delivery

- The "For you" marker is now labeled Update, with a dot and seen-state that track what you have read.
- Links open where their target lives — the browser or the artifact panel.
- Focus mode keeps your presence line in view after a mid-turn checkpoint, and presence is recorded for the chat you actually have open.
- A document's repository-link picker moves into its own panel.

### Context and Memory

- Deleting a thread also removes its checkpoints, staged edits, and continuity entries.
- A conductor can edit an agent's instruction file in the product, and every save keeps its history.
- Cold context preview is fast, one source feeds both the compaction trigger and the context numbers, and a provenance read that fails is reported instead of breaking the panel.
- Context-file registration failures are logged and counted, and idle-marker counts bind to the clear that actually committed.
- Tool descriptions match what the tools do, and a lesson retires only once it verifiably landed where it was meant to go.

### Delegation and Agents

- A delegated thread must be given its model explicitly; nothing runs on a hidden default.
- A session poisoned by an empty text block is retired instead of resumed, and a toolless bridge is refused with the tool list retried once on rotation.
- An idle session whose compaction window changed is rebuilt so its next input lands.
- Stale-context raises log their site again, and live compaction overrides are compared as a whole setting rather than field by field.

### Models and Providers

- Legacy core model settings are retired; Claude model and context discovery now work without operator settings.
- The compaction trigger and install guard read their configuration once instead of repeatedly per turn.

### Measurement and Workflow Evidence

- A Measurement page and its API show whether a change actually moved the numbers, and a seeded fixture makes those numbers reproducible.
- An evaluation turn opens its own thread, reads its replay, and runs the same turn and step path as ordinary work.
- Trend charts scale below 1, "not measured" gets its own mark, and a third series meets 3:1 contrast.
- Evaluations run end to end: the runner restricts which tools an eval may use, meters its spend, and reports which route fit which job.

### Guidance and Coordination Packages

- The default coordination model ships as a package: charter and safety templates, pinned refs, KPIs, and its first bundled test.
- Conductors can read backend logs; the bootstrap line names only the bootstrap skill, and model names live in one place.

### Operator and Developer Surface

- An Update now installs locked frontend and Python dependencies.
- `anyio==4.13.0` is declared as a runtime dependency instead of arriving transitively.
- `/api/version` reports unknown rather than dirty when git reads fail, and the dev frontend refuses to start without an explicit backend URL.
- Test suite stabilization: lifecycle tests no longer depend on host sign-in state or wall-clock bounds, browser-close tests release their fixture daemon explicitly, and tests that used to time out under full-suite load now pass.
- The identity rename's groundwork lands: persisted identity seeds are frozen ahead of it, with a name-map tool and a hardened policy.

## 2026-09-29 — Work that reschedules instead of stalling, chats that keep their memory on the move, guidance that keeps its history

### Plans and Coordination

- Finished work lands as Done rather than Closed, and an accepted step settles in one call when it carries evidence.
- Work sent back for more reopens without ever reading as a failure.
- A step waiting on an agent, the system, or an outside party now expires on a deadline and wakes someone; only steps waiting on you stay red.
- Agents can no longer pause work indefinitely: they schedule a step until a chosen time with a stated reason, and only you can pause one. Scheduled steps show their time and can be snoozed.
- Right-click a step to pause it, resume it, or mark it as not happening.
- A plan says plainly at the top when nothing is moving, and what would move it.
- Waiting time now shows beside working time on a step.
- An agent with an empty slot is shown its waiting steps, soonest first, each with the reason it waits.
- A worker swapped out mid-task wakes its parent when it returns, the same as the original worker.
- A reused worker's plan shows under one step only, so its nesting and cost are not counted twice.
- A parent can accept its delegated step once its worker is idle or unreachable, which closes the worker's open steps with a stated reason.
- One plan can read another thread's plan in the same project, and a step can depend on a step in another plan and wake when it settles.
- Deleting a thread takes its temporary subagents with it, and nothing adopts the deleted thread's work.
- Settled rows say when they finished — "today at", "yesterday at", or a date — in your own time zone.
- A wrapper step now stays visible when it carries state of its own, instead of being folded away.
- Plan writes no longer hold the database lock for seconds, so the API stops stalling behind them.
- A plan write refused by the lock at the end of a turn is retried instead of lost.
- Liveness sweeps run again after a crash: a check for a silent worker now opens its own database read.
- A worker's silence clock counts only the worker's own output, so incoming messages no longer reset it.

### Chat and Delivery

- Focus mode hides an agent's finished working steps behind one summary line. A running turn still shows every step, and your own messages and marked updates always stay visible. It is on by default and switchable.
- Agents are told what Focus mode shows you, so they stop putting what you need to see into steps you would never read.
- A message sent to a conversation with no model chosen is held in its queue until you pick one, instead of failing or silently running on a hidden default.
- A queued message whose model is unavailable keeps its exact place in line and runs when that model returns, showing "Waiting for model" rather than a failure.
- An accepted message no longer reports failure because a later bookkeeping step stumbled.
- A turn cancelled while it was still setting up now settles instead of lingering.
- A background fork that runs out of its budget fails with a named cause instead of dying silently.
- During a restart drain, a refused action names what to do about it, and the resume path stays reachable while draining.
- A checkpoint no longer times out waiting on slow context preparation.
- A resumed snapshot names the message it resumes from on both external harnesses, and a refused capture says which check rejected it.

### Context and Memory

- Moving a chat to another project keeps its memory, provenance, search index, skills, and per-panel context.
- Each open chat panel shows its own context usage.
- The packaged System context is a smaller, portable core that arrives first in a turn and survives a checkpoint.
- A checkpoint's search index holds the narrative only, so recall stops surfacing bookkeeping.
- A turn whose provenance cannot be read is reported honestly instead of breaking the read.
- History search results say what kind of sender each came from.
- A recall promise at the start of a step names the read it will make, not just the step.
- A lesson retires only once it verifiably landed where it was meant to go.
- Removing an agent from the roster keeps its responsibility record so it can be promoted again later.

### Guidance and Workflow Evidence

- Every guidance save becomes a Git commit recording who saved it and why — through the file tools, the document editor, and the lesson-placement pass alike.
- Workflows are versioned automatically from the skill that actually resolved; a caller can no longer set its own version.
- A read-only per-workflow-step report shows cost, time, attempts, and model attribution, and marks a rollup that disagrees with its parts.
- A step carries the workflow and difficulty it ran under, with a non-blocking notice when a required step is missing.

### Interface and Settings

- Provider settings list only the models the account can actually offer, show the checkpoint window for every model, and drop the sampling editor.
- The workspace view gets its own settings, and system settings no longer hold context or skill files.

### Reliability and Operations

- Reading the running version no longer takes the serving checkout's lock, so an update stops failing on a leftover index file.
- Light checks run on the local Mac runners while GitHub's hosted budget is out, so a pull request still gets lint, types, anti-pattern, docs-drift, and frontend-unit verdicts.
- A hung backend test shard prints its log when a CI job times out, instead of failing with no reason.
- Duplicate reviewer check runs are collapsed, so an old cancelled run can no longer veto a newer passing one.
- The chat list's plan status skips the cost projection it was computing and then discarding.
- A browser close retry waits for a close already in flight instead of racing it, and a half-read process record reads as an exit rather than a live process.
- A GitHub notice survives a failed delivery and is carried by the next event, and a quiet-watch read restarts rather than stranding its claim.
- The overnight trim of old tool payloads no longer holds the database writer for tens of seconds in one pass, so turns are no longer killed by a lock while it runs; it now bounds each write by size and time as well as row count.
- When the protected shell cannot start, the refusal now names the location it searched and the two ways to recover it, and service start, stop and restart say plainly which of them keeps your installed definition.

## 2026-09-28 — Models that say when they cannot run, plans that clear themselves, turns that finish

### Providers and Models
- A model whose account has hit its usage limit now reads as unavailable, and returns to the picker when the limit clears.
- A conversation pinned to a renamed model keeps running on it, and the picker lists each model only once.
- Opening an existing conversation shows the model it is actually on, not the one from the last thread you viewed.
- Cloud endpoints you added are no longer probed in the background, and their reasoning levels come from the public model catalog.
- Providers and models can be managed from the shell, and those routes accept a bearer token instead of a token in the address.
- A long status line no longer squeezes a model's name out of view, and each setting switch says what it does.

### Plans and Coordination
- Parking a task frees the agent to take its next one at once, instead of holding it to the end of the turn.
- Delegated work now belongs to the task it was called for, so a worker's plan reads as part of that task.
- A task with a worker running reads as in progress everywhere, including when a check-in watch sits on it.
- Closing a task withdraws the decisions under it, and a withdrawn decision closes its task rather than failing it.
- A step replaced by newer work closes quietly instead of counting as a failure.
- A worker that stops with work open, goes quiet mid-turn, or asks a follow-up now wakes its parent.
- Resuming an agent leaves its already-finished workers alone instead of waking all of them.
- Finished work folds away only after you have seen it, and only what is new since your last visit stays on screen.
- Closed tasks stay on the plan with the reason they closed, folded into their level's count.
- Node details are compact: one status line, one cost line, the detail behind each, and no repeated header.
- Wait times and deadlines read in your own time zone instead of a machine timestamp.
- Marking a task done settles it even while it waits on a watch, a dependency, or another actor.
- A plan argument written as plain JSON text is understood, so fewer calls fail on formatting alone.
- A nested worker's plan drops the empty wrapper step that only buried its real work.
- Plan updates no longer hold the database lock for seconds, and a sweep opens the writer only when it has something to wake.

### Chat and Delivery
- A dormant conversation answers your next message in the same turn instead of showing a retry you had to press.
- A message sent while the agent is writing its final answer is queued and answered, never quietly lost.
- A provider stream that ends early or goes silent now retries the call or reports an error, instead of stopping mid-thought.
- A tool call that already completed keeps its result even when the bookkeeping after it fails.
- Idle and pressure-triggered checkpoints reuse a warm snapshot or skip it, rather than forcing a slow cold rebuild.
- A turn no longer offers an agent tools that it could only refuse.
- An agent's posted update reaches the open conversation and stays tied to the turn that wrote it.
- A turn whose process has stopped is reported plainly instead of looking like it is still running.

### Interface and Navigation
- Each row in the list shows only what you can settle in one tap, and a failure mark clears once you have seen it.
- A collapsed group of tool calls shows when one of them failed, and every tool call shows its result.
- A plan item shows the step it is on while its work is running.
- Clicking an attention item brings it into focus, and its phone target is large enough to tap reliably.
- Approvals waiting on you for machine access now appear in the attention list.

### Context and Memory
- Every turn records the guidance versions it was given, and that record survives later changes to the sources.
- Placing lessons at a checkpoint runs on the conversation's own model instead of a weaker background one.
- A restored checkpoint lists its stored artifacts by an unambiguous identifier.

### Agents and Automation
- A wake is recorded as delivered only when the agent actually took it in, and a refused wake is reported rather than dropped.
- A wake that dies after being accepted is handed to the health owner instead of disappearing.
- Notifications cover only the repositories you track, retry a briefly unreadable payload, and name the real cause of an auth failure.
- A pull request whose CI result never arrived is detected from the delivery log, and a cancelled run never counts as a pass.
- Every project agent can reach the workspace's coordinating agent, and that agent can reply.
- Demoting an agent from the roster keeps its responsibility record, and roster edits carry their own revision.
- Shared system skills are readable by every agent, including one running in a protected shell.
- An agent can open a browser window you can watch, when you ask; browsing stays hidden by default.
- An artifact asked for by relative path resolves against the agent's workspace, or fails loudly.

### Reliability
- Startup no longer crash-loops the server when it finds work that was closed mid-call.
- The nightly cleanup no longer deletes files that running threads still need.
- A merged branch's working copy is removed at merge time instead of lingering.
- A protected shell command no longer re-scans every working copy on start, and a slow one now says which stage took the time.
- Loading an image with a message no longer occupies a database connection while it is resized.
- Message trimming runs in bounded batches, and queued database work can no longer cross a database swap.
- An interrupted checkpoint-search upgrade now either completes or leaves nothing behind.
- The code review gate falls back to another model when its first choice is at capacity.
- A slow repository operation returns a retryable answer instead of a hard refusal that nothing was pinned.
- Contributors see the blocking checks before they push: the local gate now mirrors the CI suite, and the pre-push hook runs it.
- Anywhere the product called a conversation a "session" now says "thread", and its API routes moved to match.

## 2026-09-25 — Model cards you control, working copies that tidy themselves, and a shell that starts at once

### Providers and Models
- Settings gains a card for each coding tool: choose which of its models the picker offers, and rename the ones you keep.
- A hidden model stays hidden when the tool is rediscovered, and a conversation pinned to it keeps running.
- A mistyped endpoint address now fails at save or test, naming the cause, instead of failing on your first message.
- Editing an endpoint while a check runs no longer leaves a stale failure on an address that works.
- External models work out for themselves whether they take images, and your own choice survives the next rescan.
- An open model list reloads after a tool update adds models, and listing models no longer triggers a version check.
- Switching an external model on or off behaves like any other model, and load and unload refuse it cleanly.
- A fresh install can hold its first conversation before a core model is set, and says where to set one.

### Plans and Coordination
- A finished task stays on the plan until you have actually seen it, then folds away on a later visit.
- Starting a task surfaces related past work, so settled decisions stop being relitigated.

### Chat and Delivery
- A message you send while a reply is still arriving waits below it, and stays there.
- A delivery receipt that arrives after its turn ends settles back into normal transcript order.
- Opening a long thread shows its first page in milliseconds rather than seconds.
- A thread that does not fill the screen on open loads older messages by itself.

### Interface and Navigation
- Dropped files attach to the conversation you are composing in, including a delegated one.
- A delegated helper shows under the row that owns it, and only that row moves while its turn runs.
- A lease chip no longer draws a clipped shadow, and a new chat no longer opens with a failed-load line.

### Context and Memory
- A conversation summary carries its artifacts and plan state, so work resumes with its context intact.
- The context scope that applied to everything is named after the workspace instead; the old name still resolves.
- A lesson lost in the fold that was meant to carry it is reported as unplaced, not written off as done.

### Agents and Automation
- An agent can post an update addressed to you without derailing the reply it was writing.
- Agents can drive a real browser again on the newest macOS, after a launch failure and a version gate were both fixed.
- Turns with several tools running at once keep their context warm, and a new process skips a rebuild it cannot use.
- A refused context refresh logs its reason, so a cold restart has a readable cause.
- A turn whose tooling cannot start reports the server's status and how long it waited, and finishes instead of going quiet.

### Governance and Safety
- Agents running in a protected shell can no longer read your clipboard.

### Reliability
- Protected shell commands start in about a second, however many working copies the project holds.
- Working copies are cleaned up automatically once their pull request merges, and anything dirty, recent, or in use is left alone.
- An interrupted repository update no longer stays locked forever; a provably stale lock clears and names one safe next step.
- A record left by a closed pull request no longer parks a working copy out of cleanup indefinitely.
- A leaked process from a stopped turn is reaped instead of stalling a test runner for fifteen minutes.
- Request and tool timings are recorded, so a slowdown is measured against history rather than guessed at.

## 2026-09-24 — Delegated work comes back, pauses mean it, endpoints are editable

### Plans and Coordination
- A delegated step now reports back when the worker's turn actually ends, so a result can never read as arrived before it exists.
- A delegated step that never started still returns, and closing a step closes whatever its worker still had open.
- After a rejection, the revision you asked for carries through to the worker instead of the parent having to re-explain it.
- Only you can resume a paused plan; an agent can no longer talk itself back into work.
- Pausing now reaches every worker underneath it and stops a running turn at a safe point rather than mid-write.
- Everything a paused agent receives opens with the pause line, and automatic inputs land in a digest instead of appearing to have run.
- The task an agent was asked to do is never handed back to it as its own next step.
- Work waiting on a person or another agent reads as waiting; "blocked" now means exactly one thing everywhere in a plan.
- A watch that nothing could ever end is refused when created, with the reason.
- Finishing a task carries the evidence it was accepted on, and concurrent updates can no longer fight over a task's state.
- The plan header shows a single count of unfinished work, rows open their own details, finished branches fold away once you've seen them, and archived workers keep a readable plan.
- The chat list shows each agent's state and marks work moving through a worker, without the dot that read as an unread message.
- Plans cost measurably less to run: tool schemas are 47% smaller, writes journal once per change, usage totals are summed in the database, and evidence reads are bounded by task count.
- Plans imported from a markdown file are gone; the structured plan is the only plan surface.

### Chat and Delivery
- Status chips in live chat keep their order no matter which producer emits them, so a turn's story stops rearranging itself.
- A finished tool that failed keeps its real cause instead of collapsing into a generic error.
- A turn whose model has become unavailable now ends with a clear message instead of sitting there.
- Codex turns match results to calls reliably again, and a usage record arriving during a brief database lock is counted once rather than lost.
- Stopping a Codex run no longer sends signals to a process group that was already killed.
- Cold checkpoint recovery now fits an oversized conversation, and native checkpoints reserve their output room before starting.
- Finding a step inside a very long thread no longer reads the whole transcript.

### Context and Memory
- Agents can ask for a checkpoint themselves, and idle checkpoints now work for ordinary top-level threads.
- A passive event no longer wipes the marker that keeps a session warm, and every decision to skip an idle checkpoint is named in the log.
- Context installed mid-turn is fixed: static context now lands only at checkpoint boundaries, so an agent's view stops shifting under it.
- Checkpoint history can be searched across compaction epochs, and opening a thread no longer loads an unbounded checkpoint list.
- Tokens spent on delivered context are accounted for rather than estimated.

### Providers and Models
- External endpoints are editable in place, show what discovery actually found, and support two providers sharing a model name.
- A saved endpoint key stays with its host, and a stale discovery sweep can no longer overwrite your edits.
- Cloud external endpoints group under their provider with a usable model list and readable addresses.
- Models a harness has just released are picked up on restart and within an hour, and re-discovery no longer runs in the middle of your request.
- Provider settings now explain why an enabled model is missing from the chat picker.
- No sampling or output-cap parameters are sent to any model, and context and cache windows are labelled as the checkpoint settings they are.

### Governance and Safety
- A refused host-access request now says which rule it broke and what to change, instead of a bare rejection.
- Routine work by an owner is approved automatically again, while leases that genuinely need your decision still stop for you.
- Audit reads are scoped to a bounded window, and a long recovery query can no longer run away.

### Interface and Navigation
- Project and conductor settings are reachable from the header again.
- Decision and access drawers and their backdrop cover the whole app instead of one region.
- A delegated conversation opens beside the thread it belongs to.
- Side drawers keep consistent padding across window sizes.

### Agents and Automation
- CORSIA can receive GitHub comments with no public webhook to configure.
- Pull-request activity now wakes the owning thread quietly, and a thread claims pull requests it owns from their own ownership lines.
- Reading a registered source repository that has gone stale now warns instead of quietly returning old files.
- Conductors can message each other natively, scoped roster tools exist, and a designated conductor is created for a scope that lacks one.

### Reliability
- Database connections are released when a worker thread exits, and a forked process can no longer release connections it does not own — the cause of a class of unexplained write stalls.
- Native browser use works again, and agent shells can launch a headless browser.
- Reviewer runs skip draft pull requests, and stale review threads resolve themselves instead of lingering.

## 2026-09-19, third release — Why a checkpoint was skipped, stated precisely

### Context and Memory
- When a background checkpoint doesn't run, the reason is now recorded precisely — too small, no boundary, a turn in progress, already covered, or nothing to build from — instead of a generic refusal.

### Chat and Delivery
- A database connection used to look up a thread's project is now released when the query fails, so repeated failures no longer hold resources.

## 2026-09-19, second release — External MCP tools everywhere, Codex stop and receipt reliability

### Providers and Models
- Tools from the external MCP servers you configure now reach every harness, instead of only some of them.
- An MCP server that fails to start contributes no tools and logs a clear redacted error, rather than degrading the others.
- Forced Code Mode is cleared from the managed model catalog, so CORSIA's own tools are usable again on those models.

### Chat and Delivery
- Pressing Stop on a Codex run now releases the processes it started, instead of leaving them holding a write slot.
- A Codex tool result is matched to its call reliably again, so turns finish with real receipts instead of correlation errors.

### Governance and Safety
- A valid host-access decision is kept when browser isolation fails; the lease stays unusable until isolation succeeds, and the message names the real cause.

### Getting Started and Contributing
- Added a private Tailscale guide for reaching CORSIA from your phone, and corrected the prerequisite that left user-installed command-line tools invisible to background services.

## 2026-09-19 — Agent capacity that frees itself, clearer event chips, tool mistakes that explain themselves

### Plans and Coordination
- A delegated step waiting on its own owner's verdict no longer reads as if the work came back, so a result stops skipping a level in the chain.
- Idle background agents are now retired automatically, so a day of normal work no longer fills the delegation limit and blocks new delegation until a restart.
- When delegation is refused, the message says what is actually being counted and lists the agents still working.

### Chat and Delivery
- A misspelled CORSIA tool call now settles as one clear tool error instead of hanging or duplicating.
- When a Claude session is slow to admit a cold start, you get a visible refusal naming the timeout instead of silence.

### Context and Memory
- Each context event gets its own chip line, context chips are flattened, and chip times read correctly.

### Getting Started and Contributing
- An issue a pull request says it fixes now closes when that pull request lands on the working branch, not only on the release branch.

## 2026-09-18, second release — Calmer delegation, faster context sheet, clearer access decisions

### Plans and Coordination
- Finished plan work folds away on its own, with one clear control to bring it back.
- A worker that dies, blocks itself, or finishes its last step now reports back instead of going quiet.
- A result queued for a waiting task now arrives on its own, instead of sitting there until your next message.
- Waiting is quieter: Stop ends the right wait, a finished review releases the task waiting on it, and waits show their age.
- You can wait on a worker that's still running, swap out a worker that isn't making progress, and adopt a worker whose delegator is gone.
- A delegated result now reaches its parent exactly once, never as two competing messages.

### Context and Memory
- The context sheet opens on the last usage it measured and refreshes in place, instead of blanking to a spinner every time.
- The context sheet now says whether a checkpoint is due, and drops a notice that was no longer meaningful.

### Chat and Delivery
- Answering a decision now supports a multi-line free-text answer, and the recommended choice is marked on its option.
- A tool call with the wrong arguments now returns a proper error instead of leaving the chat waiting on nothing.
- After a restart, tool calls that can no longer be matched end clearly instead of hanging.

### Governance and Safety
- When a command is refused, you now get the actual reason and what to do about it, instead of an unexplained block.
- Multi-line scripts reach the access reviewer as written, so valid code isn't rejected as a syntax error.
- Read-only checks inside an approved area are allowed without needing each one spelled out in the plan.

## 2026-09-18 — Quieter delegation, tool-load efficiency, usage durability

### Plans and Coordination
- A delegated worker's ordinary progress now reaches you as a quiet update; you're only woken when a step actually needs your judgment.
- A step that keeps failing on a delegated worker now wakes you once, at its third attempt, instead of retrying silently forever.
- Work done with no task in progress is now counted, not silently unmeasured.

### Context and Memory
- Threads now load only the tools each turn actually needs and pull in the rest on demand, cutting wasted tokens on long conversations.

### Chat and Delivery
- A usage record that arrives while its database is briefly locked is no longer lost; it's counted once the turn ends.
- Switching into Codex from another harness during a model switch no longer fails outright.

### Data and Migrations
- Fixed a data-migration script that could refuse to convert two older record shapes it didn't recognize.

## 2026-09-17, third release — Image-send stall fix, stop and switch reliability

### Chat and Delivery
- Sending a large image no longer ties up shared database workers and stalls unrelated work.
- Pressing Stop now ends the wait it was blocked on, and says why, instead of a generic failure.
- A failed model switch keeps its original error, so the cause is still there when you look.
- A model switch that races with other work now retries instead of failing, and a failed switch wakes the conversation instead of going quiet.
- A background context update no longer blocks a model switch; it carries over to the new model.
- A delegated thread that was relaunched no longer wedges, and its parent still hears from it.
- A single stale "waiting for retry" record could stop the backend from starting at all; that dead state is gone.

### Context and Memory
- The context view now accounts for the tokens Claude Code and Codex hold internally, instead of explaining only part of the total.

### Plans and Coordination
- A task's cost now counts a measurement that hasn't arrived as unknown, rather than as free.

### Getting Started and Contributing
- The setup pack installs from the released branch, and walks through troubleshooting before asking for help.
- Added a release-time check that keeps the published setup docs in step with the code they describe.
- Removed personal paths and internal working scratch from the repository.

## 2026-09-17, second release — Conductor model picker, plan costs, usage accuracy

### Chat and Delivery
- The model shown when you open the conductor is now the conductor's own model.

### Providers and Models
- Corrected Claude Code output-token counts, which were understated by roughly twenty times.

### Plans and Coordination
- A large plan now reads in bounded pages instead of one oversized reply.
- A rejected plan update now states the valid shape and the fix instead of a generic error.
- Any task in your own plan can be closed, and several tasks can be archived at once.
- A task waiting on work that is still moving now reads "Waiting", not "Blocked".
- Each plan task reports its own token and time usage, with the total shown once at the top.
- The first start after this upgrade runs a plan-schema migration and takes about half a minute longer.

### Getting Started and Contributing
- Split the offline setup guide into a short path to a running conductor and a longer setup reference.
- Added setup guidance for phone access, the desktop app, and the conductor's own project setup.

## 2026-09-17 — First release to main

### Getting Started and Contributing
- Rewrote the README around what CORSIA is, what it needs, and how to run it.
- Added an offline setup pack so a new contributor can install and run without a live connection.
- Published the standards the automated reviewer applies, so contributors can see the rules they are judged against.
- Documented the labels and conventions that govern outside contributions.

### Plans and Coordination
- Replaced the Plans home page with an Activity view and contextual, per-thread plans.
- Plan status now shows a compact summary of current work and recent outcomes, not every node.
- The plan pane shows one clear heading instead of repeating across the transcript.
- Delegated work shows its child plan's progress live and captures the result when the worker returns.
- Closing or parking a task now reports what comes next, and can start it directly.
- Users can mark their own assigned tasks done or "won't do"; agents no longer touch a user's tasks.
- Plan nudges now fire only for work that can actually move, once per state.
- Waits on events, reviews, or external input are durable and are not nudged while pending.
- Plan decisions are delivered and answered through the same message queue as everything else.
- Plan tasks now require verifiable evidence before completion, with explicit holds and blockers.
- Fixed a plan-schema migration bug that could turn a failed upgrade into a full outage.
- Fixed several cases where a plan's tasks, watches, or archived branches could get stuck.
- Workspace-level threads can now become persistent Agents, not just project threads.
- Persistent Agents and Conductors now receive their role's context automatically.

### Chat and Delivery
- Sending, stopping, retrying, and steering now behave consistently across Native, Claude Code, and Codex.
- Fixed a broad set of turns that could hang instead of finishing or returning control.
- The live "thinking" indicator no longer goes quiet while a tool is still running.
- Stop and Retry are now reliably reachable and behave as distinct actions.
- Editing an earlier message now updates every later row consistently on every harness.
- A blocked message now has one clear way to resolve instead of getting stuck.
- Agent-sent Markdown, including lists and wide tables, now renders correctly on mobile.
- Fixed live streaming showing only a typing indicator until the thread was reopened.
- Switching threads no longer briefly shows the previous thread's transcript.
- Chat history now loads roughly half the data it used to, with no visible change.
- Read-file results can now be delivered as images to harnesses that support them.
- Stop now always ends the turn and leaves the thread usable, on every harness.
- A thread whose history is too large to compact now answers or visibly fails instead of going silent.
- A tool call CORSIA does not own now settles on its own instead of ending the turn.
- Compaction accounting no longer stalls the server while it runs.

### Context and Memory
- Context-window handling near a model's limit is now consistent across every harness.
- Agents can recover an earlier decision and its reasoning from a past checkpoint without rereading history.
- Per-call usage and cost figures are now accurate and attributed to the correct task.
- A model call whose usage cannot be recorded now shows as a visible defect.
- Checkpoint continuity notes now render as compact, readable text.
- Checkpoints now carry an index of prior continuity entries so later turns can find them.
- The context-usage percentage is computed once, so the chip and detail sheet always agree.
- A changed bootloader file is now noticed once, however it was edited.
- The continuity editing tool now advertises exactly the fields it accepts.
- Editing and resending a message to a local model now preserves its cache.
- Checkpoint search is now indexed for faster lookups.
- Managed Claude Code sessions now load only the context CORSIA delivers, never the operator's own files.
- The context sheet now names the budget it counts against and says when a compaction is pending.
- Idle checkpoints now run while the model's cache is still warm instead of up to half an hour later.
- A checkpoint can no longer install with an empty summary and discard the history it replaced.
- A model switch at a tool boundary now survives the original caller disconnecting.

### Documents and Artifacts
- Removing an artifact now shows as one grouped event in chat instead of scattered notices.
- Artifact ownership tracking works automatically again after a regression.
- Artifacts tied to a finished plan task are automatically retired from the pane.
- Fixed dropping files from the browser directly into the workspace.
- Documents now support checklist toggles.
- Uploaded file paths now display correctly in references.
- The image picker now accepts every image type it offers.
- Oversized images are resized automatically instead of rejected, and JPEG uploads no longer fail.
- Pinned documents now stay at the top of the pane.
- Pull request artifacts stay in the pane while open and are retired when the pull request ends.

### Code Review and CI
- The automated code reviewer now applies the project's actual development standards.
- The reviewer stops once blocking issues clear instead of restating feedback indefinitely.
- The reviewer checks the exact current code revision instead of a stale patch.
- The reviewer can no longer write to the repository it is reviewing.
- Reviewer findings are now advisory to the author rather than binding.
- Review feedback now states which round it came from, with clearer complexity guidance.
- The reviewer now fails visibly if its rule catalog cannot load.
- Raised the reviewer's turn budget, and its timeouts now identify themselves.
- Reviewer status and resolution results now publish with attributable evidence.

### Providers and Models
- Hidden local models no longer appear in the model picker.
- Fixed a reconnect storm that could silently evict the loaded local model.
- Local-model reasoning capability is now detected directly instead of guessed from the name.
- Context window limits are now derived from each model's actual profile.
- Fixed the model list repeatedly re-scanning models that report no context window.
- Removed an incorrect warning claiming Codex does not support images.
- Fixed several Codex and Claude Code checkpoint bugs that could interrupt in-flight work.
- Model-switch requests are now bounded and no longer trapped behind an in-flight checkpoint.
- Codex usage is attributed to the expected model when the provider does not name one.

### Governance and Access
- Agents can release their own host-access grant instead of waiting for it to expire.
- Host-access lease controls are readable on mobile again.
- A workspace-protection denial now explains why, instead of a generic refusal.
- Access-request reviews now explain why they were denied.
- Fixed a confusing error that described the workspace's own files as forbidden.
- Host-access lease prompts now use the standard responsive drawer on every screen size.
- Raw webhook payload bodies are no longer retained after processing.
- Each install now has its own accounts, with a username and password sign-in and no built-in credential.
- API tokens for agents and scripts can be created, listed, and revoked from the command line.

### Runtime and Operations
- Service start, stop, and restart commands now confirm their actual result.
- Restarts now complete within a bounded time and show progress.
- Fixed cases where a stale Git lock could block startup.
- Redeploys no longer risk running a mismatched backend and frontend pair.
- Fixed a bug where running tests could corrupt the production service's launch configuration.
- Database schema upgrades now run automatically at startup.
- Service stop now reliably reaches a fully stopped state.
- Fixed several startup and restart deadlocks across checkpoint recovery and scheduling.
- Worktree commands can no longer accidentally target the production checkout.
- Drain notifications now reach every relevant listener instead of one fixed recipient.
- Fixed a false failure in the port guard that could block a legitimate checkout.
- Restarts now bind to one exact installed instance, never a stale process.

### Internal
- Renamed "session" to "thread" consistently across the schema, backend, and frontend.
- Consolidated dozens of database write paths onto explicit transaction boundaries.
- Removed a large body of dead code, unreachable paths, and stale internal documentation.
- Split several oversized backend modules into smaller, single-responsibility files.
- Expanded backend test coverage in CI, including a new contract-test suite.
- Moved the fast lint, type, and code-health checks onto hosted runners.
