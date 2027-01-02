"""Tool-catalog declarations, re-exported through ``tools.catalog``."""

from __future__ import annotations

from tools.catalog_automation_entries import AUTOMATION_CATALOG_ENTRIES
from tools.catalog_delegation_entries import DELEGATION_CATALOG_ENTRIES
from tools.catalog_consent_entries import CONSENT_CATALOG_ENTRIES
from tools.catalog_entry import ToolCatalogEntry
from tools.post_update_text import REPLACE_RULE
from tools.catalog_host_entries import HOST_ACCESS_CATALOG_ENTRIES
from tools.catalog_library_entries import LIBRARY_CATALOG_ENTRIES
from tools.catalog_mailhost_entries import MAILHOST_CATALOG_ENTRIES
from tools.catalog_measurement_entries import MEASUREMENT_CATALOG_ENTRIES
from tools.catalog_messages_entries import MESSAGES_CATALOG_ENTRIES
from tools.catalog_microsoft_entries import MICROSOFT_CATALOG_ENTRIES
from tools.workspace_git import WORKSPACE_GIT_CATALOG_ENTRIES

_Entry = ToolCatalogEntry

POST_UPDATE_SUMMARY = "Leave the user a marked update they see in Focus mode"
POST_UPDATE_WORTH_SENDING = (
    "Send a direct answer to the user's message, a material assumption, a "
    "discovery, a phase result, a blocker, a changed expectation (commitment, "
    "cut-line or schedule change, recurring work stopping), or completion. "
    "Do not send tool-by-tool updates or a nothing-changed update."
)

POST_UPDATE_ATTENTION_GUIDANCE = (
    "Working steps collapse while replies and marked messages show. "
    + POST_UPDATE_WORTH_SENDING
    + " Silence never answers; raise a plan decision for a choice. " + REPLACE_RULE
)

TOOL_CATALOG: dict[str, ToolCatalogEntry] = {
    "continuity_edit": _Entry(
        "memory", status="substrate", authority="continuity-write", core=True,
        activity="Updating continuity",
    ),
    "read_file": _Entry("filesystem", core=True, activity="Reading"),
    "write_file": _Entry(
        "filesystem", authority="write-files", core=True, activity="Writing",
    ),
    "edit_file": _Entry("edit", authority="write-files", core=True, activity="Editing"),
    "multi_edit": _Entry(
        "edit", authority="write-files", core=True, activity="Editing",
    ),
    "list_dir": _Entry("filesystem", core=True, activity="Listing"),
    "glob": _Entry("filesystem", core=True, activity="Finding files"),
    "grep": _Entry("filesystem", core=True, activity="Searching"),
    "bash": _Entry("shell", authority="shell", core=True, activity="Running"),
    "tools_load": _Entry(
        "discovery", status="substrate", core=True, activity="Loading tools",
    ),
    "tool_call": _Entry(
        "discovery", status="substrate", core=True, activity="Calling tool",
    ),
    "web_search": _Entry("web", summary="Search the web", activity="Searching the web"),
    "web_fetch": _Entry(
        "web", summary="Fetch a URL as readable text", activity="Fetching",
    ),
    "search_history": _Entry(
        "history", summary="Keyword search across message history",
        activity="Searching history",
    ),
    "get_thread_history": _Entry(
        "history", summary="Read a thread's messages", activity="Reading history",
    ),
    "lesson_report": _Entry(
        "memory", summary="Read lesson versions, due reviews and recorded exposure",
        activity="Reading lesson evidence",
    ),
    "get_checkpoints": _Entry(
        "history", summary="Read past checkpoint conclusions",
        activity="Reading checkpoints",
    ),
    "request_checkpoint": _Entry(
        "history", summary="Checkpoint 32,768+ tokens after a finished phase",
        activity="Requesting checkpoint",
    ),
    "bulletin_disposition": _Entry(
        "plans", status="substrate", authority="corsia-agent",
        summary="Record a CORSIA agent disposition for a System bulletin",
        activity="Recording bulletin disposition",
    ),
    "agent_roster": _Entry(
        "delegation", status="substrate",
        summary="List the active agents in this thread's scope",
        activity="Reading roster",
    ),
    "agent_roster_entry": _Entry(
        "delegation", status="active", authority="coordination-roster-read",
        summary="Read one scoped roster entry and its current revision",
        activity="Reading roster entry",
    ),
    "agent_roster_update": _Entry(
        "delegation", status="active", authority="coordination-roster-write",
        summary="Edit an agent roster entry in the current coordination scope",
        activity="Updating roster",
    ),
    "corsia_api": _Entry(
        "coordination", status="active", authority="coordination-api",
        summary="Call CORSIA API routes as the CORSIA agent or a project conductor, except the person-only list",
        activity="Calling CORSIA API",
    ),
    "coordination_instruction_file_create": _Entry(
        "coordination", status="active", authority="coordination-instruction-write",
        summary="Create and attach agent responsibility files or thread skills",
        activity="Installing instruction file",
    ),
    "coordination_instruction_file_read": _Entry(
        "coordination", status="active", authority="coordination-instruction-read",
        summary="List or read an agent's attached instruction file with its revision",
        activity="Reading instruction file",
    ),
    "coordination_instruction_file_replace": _Entry(
        "coordination", status="active", authority="coordination-instruction-write",
        summary="Replace one attached instruction file in the current coordination scope",
        activity="Updating instruction file",
    ),
    "read_tool_result": _Entry(
        "history", summary="Page through a large earlier tool result",
        activity="Reading earlier result",
    ),
    "user_presence": _Entry(
        "history",
        summary=(
            "Is the user in this conversation now; have they been here since "
            "your last reply"
        ),
        activity="Checking presence",
    ),
    "post_update": _Entry(
        "history", core=True,
        summary=POST_UPDATE_SUMMARY,
        activity="Posting update",
    ),
    "project_list": _Entry(
        "projects", status="substrate", summary="List projects and their paths",
        activity="Listing projects",
    ),
    "project_repos": _Entry(
        "projects", status="substrate",
        summary="List this project's repositories",
        activity="Listing repositories",
    ),
    "project_repo_register": _Entry(
        "projects", status="substrate", authority="repository-register",
        summary="Register a Git repository with this project",
        activity="Registering repository",
    ),
    **WORKSPACE_GIT_CATALOG_ENTRIES,
    "conversation_set_project": _Entry(
        "projects", status="substrate", authority="project-scope",
        summary="Move a chat to a project, or out of one (the CORSIA agent only)",
        activity="Setting project",
    ),
    "project_create": _Entry(
        "projects", status="substrate", authority="workspace-write",
        summary="Create a new project workspace",
        activity="Creating project",
    ),
    "worktree_create": _Entry(
        "projects", status="substrate", authority="repository-worktree-write",
        summary="Create a Git worktree and branch for a project repository",
        activity="Creating worktree",
    ),
    "write_knowledge": _Entry(
        "memory", status="suspect", authority="durable-memory-write",
        summary="Save a fact, entity, decision or preference",
        activity="Saving knowledge",
    ),
    "search_knowledge": _Entry(
        "memory", status="suspect", summary="Search the knowledge base",
        activity="Searching knowledge",
    ),
    "list_knowledge": _Entry(
        "memory", status="suspect", summary="List knowledge base entries",
        activity="Listing knowledge",
    ),
    "browser_open": _Entry("browser", summary="Open a URL in the browser", activity="Opening"),
    "browser_snapshot": _Entry(
        "browser", summary="Read the page's tree and element refs; list or switch tabs",
        activity="Reading page",
    ),
    "browser_click": _Entry("browser", summary="Click a page element", activity="Clicking"),
    "browser_fill": _Entry("browser", summary="Fill a text input", activity="Filling"),
    "browser_input": _Entry("browser", summary="Press a key, choose a dropdown option, scroll, hover, go back or forward", activity="Using the page"),
    "browser_run_steps": _Entry(
        # In the web pack: the browser pack is at the ten-tool limit a pack may hold, and this tool is only
        # called where a skill names it, so ordinary browser work does not need to load it.
        "web", summary="Run setup steps from a System or installed skill", activity="Running setup",
    ),
    "browser_screenshot": _Entry(
        "browser", summary="Save a page screenshot", activity="Taking screenshot",
    ),
    "browser_eval": _Entry(
        "browser", authority="browser-script", summary="Run JavaScript in the page",
        activity="Running script",
    ),
    "browser_person_step": _Entry(
        "browser", summary="Let the person complete the current browser page", activity="Your turn in the shared browser",
    ),
    "browser_wait": _Entry(
        "browser", summary="Wait for an element or a delay", activity="Waiting",
    ),
    "browser_upload": _Entry(
        # In the web pack: the browser pack is at the ten-tool limit a pack may hold. The tools_load
        # index still lists it, and a call before loading returns its schema.
        "web", summary="Attach files to a page's file upload field", activity="Attaching files",
    ),
    "browser_close": _Entry(
        "browser", summary="Close the browser session", activity="Closing browser",
    ),
    "model_catalog": _Entry(
        "delegation", status="substrate",
        summary="Read the live model catalog before selecting a delegation target",
        activity="Reading model catalog",
    ),
    "model_sources": _Entry(
        "projects", status="substrate",
        summary="Read which model sources are ready, each with its fix, and GitHub",
        activity="Checking model sources",
    ),
    "github_agent_account": _Entry(
        "projects", status="substrate",
        summary="Connect and check the agents' own GitHub account",
        activity="Checking the agents' GitHub account",
    ),
    "email_search": _Entry(
        "email", status="active", authority="conductor-api", account_bound=True,
        summary="Search the person's Gmail or other-host email: headers only, no body text",
        activity="Searching mail",
    ),
    "email_read": _Entry(
        "email", status="active", authority="conductor-api", account_bound=True,
        summary="Read one email as untrusted data, with a notice if flagged or unscreened",
        activity="Reading mail",
    ),
    "google_connect": _Entry(
        "email", status="active", authority="conductor-api",
        summary="Start the person's Google sign-in and get the link they open",
        activity="Starting Google sign-in",
    ),
    "google_status": _Entry(
        "email", status="active", authority="conductor-api",
        summary="Read the Google sign-in's email, scopes and status",
        activity="Checking Google sign-in",
    ),
    "email_draft": _Entry(
        "email", status="active", authority="conductor-api", account_bound=True,
        summary="Save an email as a draft document for the person to review; nothing is sent",
        activity="Drafting email",
    ),
    "email_send": _Entry(
        "email", status="active", authority="conductor-api", serious_effect=True, account_bound=True,
        summary="Send a saved email draft when the person wants it sent",
        activity="Sending email",
    ),
    "calendar_list": _Entry(
        "email", status="active", authority="conductor-api", account_bound=True,
        summary="List the person's Google or other-host calendar events, up to 31 days at a time",
        activity="Reading calendar",
    ),
    "calendar_draft_invite": _Entry(
        "email", status="active", authority="conductor-api", account_bound=True,
        summary="Save a calendar invite as a draft document for the person to review; nothing is sent",
        activity="Drafting invite",
    ),
    "calendar_send_invite": _Entry(
        "email", status="active", authority="conductor-api", serious_effect=True, account_bound=True,
        summary="Send a saved invite draft when the person wants it sent; attendees get emails",
        activity="Sending invite",
    ),
    "google_workspace": _Entry(
        "google_workspace", status="active", authority="conductor-api", account_bound=True,
        summary="Run one Google Workspace CLI (gws) command on a connected Google account: Docs, Sheets, Drive and Calendar",
        activity="Using Google Workspace",
    ),
    "plan_read": _Entry(
        "plans", status="substrate", authority="plan-read", core=True,
        activity="Reading plan",
    ),
    "plan_ensure": _Entry(
        "plans", status="substrate", authority="plan-write",
        summary="Create this thread's plan if missing, then read it",
        activity="Opening plan",
    ),
    "plan_update": _Entry(
        "plans", status="substrate", authority="plan-write", core=True,
        activity="Updating plan",
    ),
    "plan_decision": _Entry(
        "plans", status="substrate", authority="plan-write",
        summary="Draft, review and raise a plan decision for the user",
        activity="Drafting decision",
    ),
    **AUTOMATION_CATALOG_ENTRIES,
    **MEASUREMENT_CATALOG_ENTRIES,
    "restart_resume": _Entry(
        "delegation", status="substrate", authority="restart-continuity",
        summary="Resume this turn after the pending system restart",
        activity="Resuming after restart",
    ),
    "approval_record": _Entry(
        "documents", status="substrate",
        summary="Read the approved document versions tied to a pull request (for a script that stages a review)",
        activity="Reading approved versions",
    ),
    "doc_comments_list": _Entry(
        "documents", status="substrate", summary="List a document's comments",
        activity="Reading comments",
    ),
    "doc_comment_create": _Entry(
        "documents", status="substrate", authority="document-comment-write",
        summary="Comment on, review or reply in a document",
        activity="Commenting",
    ),
    "doc_comment_update": _Entry(
        "documents", status="substrate", authority="document-comment-write",
        summary="Resolve, acknowledge or edit a document comment",
        activity="Updating comment",
    ),
    "doc_review_request": _Entry(
        "documents", status="substrate", authority="document-comment-write",
        summary="Ask an agent whose scope this document touches to review it",
        activity="Requesting review",
    ),
    "doc_feedback_send": _Entry(
        "documents", status="substrate", authority="document-comment-write",
        summary="Send or retry an agent's document feedback batches",
        activity="Sending document feedback",
    ),
    "document_open": _Entry(
        "documents", status="substrate",
        summary="Show a document to the user in this thread's canvas",
        activity="Opening document",
    ),
    "artifact_resolve": _Entry(
        "artifacts", status="substrate",
        summary="Look up an artifact by id, path or external id",
        activity="Looking up artifact",
    ),
    "artifact_list": _Entry(
        "artifacts", status="substrate",
        summary="List accessible shared documents by ownership and freshness",
        activity="Listing artifacts",
    ),
    "artifact_register": _Entry(
        "artifacts", status="substrate", authority="artifact-write",
        summary="Register a file or external object as an artifact",
        activity="Registering artifact",
    ),
    "artifact_update": _Entry(
        "artifacts", status="substrate", authority="artifact-write",
        summary="Change an artifact's description, visibility or pin",
        activity="Updating artifact",
    ),
    "draft_withdraw": _Entry(
        "artifacts", status="active",
        summary="Take back an unsent draft you saved, so the person no longer sees it as an ask",
        activity="Withdrawing draft",
    ),
    "artifact_reconcile": _Entry(
        "artifacts", status="substrate",
        summary="Preview or apply artifact pane repairs",
        activity="Reconciling artifacts",
    ),
    "artifact_relocate": _Entry(
        "artifacts", status="substrate", authority="artifact-write",
        summary="Move an artifact's file, keeping its identity",
        activity="Moving artifact",
    ),
    "promote_artifact": _Entry(
        "artifacts", status="substrate", authority="artifact-write",
        summary="Move a working file into shared/ and register it",
        activity="Promoting artifact",
    ),
    "artifact_rehome": _Entry(
        "artifacts", status="substrate", authority="artifact-ownership",
        summary="Transfer an artifact's ownership to the person or another thread",
        activity="Transferring artifact",
    ),
    "artifact_release": _Entry(
        "artifacts", status="substrate", authority="artifact-ownership",
        summary="Release an artifact's ownership",
        activity="Releasing artifact",
    ),
    "keep_file": _Entry(
        "artifacts", authority="keep-write",
        summary="Keep a file or folder from cleanup",
        activity="Keeping file",
    ),
    **HOST_ACCESS_CATALOG_ENTRIES,
    **MICROSOFT_CATALOG_ENTRIES, **MAILHOST_CATALOG_ENTRIES, **MESSAGES_CATALOG_ENTRIES,
    **LIBRARY_CATALOG_ENTRIES,
    **CONSENT_CATALOG_ENTRIES,
    **DELEGATION_CATALOG_ENTRIES,
}
