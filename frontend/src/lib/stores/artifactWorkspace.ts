import { writable, get } from 'svelte/store';
import {
	applyLoadSignal, applyOwnSave, applyRevisionCheck, closeTab, consumeLanding, emptyWorkspace, newInstanceId, openTab,
	resolveTabArtifact, tabKey, type ArtifactTab, type ArtifactTabStatus,
	type OpenArtifactInput, openLegacyDiscussionTab, type OpenLegacyDiscussionInput,
	openSubagentTab, type OpenSubagentInput, type RevisionCheck, type TabLoadSignal,
	type ThreadArtifactWorkspace,
} from '$lib/artifactTabs';
import { openBrowserTab, openDecisionTab as openAuxiliaryDecisionTab } from '$lib/artifactAuxiliaryTabs';
import { openLinkTab, settleLinkTab } from '$lib/artifactLinkTabs';
import type { ArtifactLink, OpenDecisionInput } from '$lib/artifactTabTypes';
import { openedByAgent, openedByPerson, withoutClosing } from '$lib/artifactVisitTabs';
import { loadPersisted, savePersisted } from '$lib/stores/artifactWorkspaceStorage';
import { clearDraft, existingDraft, relocateDraftTarget } from '$lib/stores/docSaveQueue';
import { closeLiveDocument, liveDocumentBindings } from '$lib/stores/liveDocuments';
import { token } from '$lib/stores/auth';
import { clearTabViewState } from '$lib/stores/tabViewState';

export {
	emptyWorkspace, tabKey, getActiveTab, isTabChanged, hasChangedTab,
} from '$lib/artifactTabs';
export type {
	ArtifactTab, ArtifactTabStatus, OpenArtifactInput, OpenLegacyDiscussionInput, OpenSubagentInput, RevisionCheck, TabLoadSignal,
	ThreadArtifactWorkspace,
} from '$lib/artifactTabs';

const persisted = loadPersisted();

export const threadWorkspaces = writable<Record<string, ThreadArtifactWorkspace>>(persisted.threads);
export const splitWidth = writable<number | null>(persisted.splitWidth);

/** A chat's workspace as a view draws it. Every view that lists, counts or shows its tabs reads it here. */
export function shownWorkspace(all: Record<string, ThreadArtifactWorkspace>, threadId: string | null): ThreadArtifactWorkspace {
	const workspace = threadId ? all[threadId] : undefined;
	return workspace ? withoutClosing(workspace) : emptyWorkspace();
}

function persist(): void {
	savePersisted({ threads: get(threadWorkspaces), splitWidth: get(splitWidth) });
}

/** Through `mutate`, so each stripped tab also takes what was held for it, an unsent answer included. */
function stripAuxiliaryTabs(): void {
	for (const [threadId, workspace] of Object.entries(get(threadWorkspaces))) {
		const tabs = workspace.tabs.filter((tab) => tab.kind === 'document');
		if (tabs.length === workspace.tabs.length) continue;
		const activeTabId = tabs.some((tab) => tab.instanceId === workspace.activeTabId) ? workspace.activeTabId : tabs[0]?.instanceId;
		mutate(threadId, () => (tabs.length ? { ...workspace, tabs, activeTabId } : emptyWorkspace()));
	}
}

threadWorkspaces.subscribe(persist);
splitWidth.subscribe(persist);

// Threads whose browser an agent has revealed since this account signed in to this app session.
const revealedBrowsers = new Set<string>();

let lastToken = get(token);
token.subscribe((value) => {
	if (value === lastToken) return;
	lastToken = value;
	revealedBrowsers.clear();
	stripAuxiliaryTabs();
});

/** Applies one pure reducer to a thread's workspace; `null` means "no change". */
function draftBlocksMerge(instanceId: string): boolean {
	const draft = existingDraft({ instanceId });
	return !!draft && (
		draft.editText !== draft.savedText || draft.status === 'saving' || draft.status === 'error'
	);
}

function canMergeDuplicateTabs(survivorInstanceId: string, duplicateInstanceId: string): boolean {
	return !draftBlocksMerge(survivorInstanceId) && !draftBlocksMerge(duplicateInstanceId);
}

function mutate(
	threadId: string,
	update: (ws: ThreadArtifactWorkspace) => ThreadArtifactWorkspace | null,
): string[] {
	const removed: string[] = [];
	threadWorkspaces.update((all) => {
		const current = all[threadId] ?? emptyWorkspace();
		const next = update(current);
		if (!next || next === current) return all;
		const remaining = new Set(next.tabs.map((tab) => tab.instanceId));
		for (const tab of current.tabs) if (!remaining.has(tab.instanceId)) removed.push(tab.instanceId);
		return { ...all, [threadId]: next };
	});
	// Every tab write passes here, so a draft's path follows its tab's whichever reducer moved it.
	for (const tab of get(threadWorkspaces)[threadId]?.tabs ?? []) {
		if (tab.kind === 'document') relocateDraftTarget(tab, tab.path);
	}
	// Every dropped tab takes its live binding and in-session camera/place with it, however it was removed.
	for (const instanceId of removed) {
		closeLiveDocument(instanceId);
		clearTabViewState(threadId, instanceId);
	}
	return removed;
}
export { mutate as mutateWorkspace };

/** Every open or pick by the person, so a tab they opened in Activity is known as that (`artifactVisitTabs`). */
function mutateByPerson(threadId: string, update: (ws: ThreadArtifactWorkspace) => ThreadArtifactWorkspace | null): void {
	mutate(threadId, (ws) => {
		const next = update(ws);
		return next && openedByPerson(ws, next);
	});
}

export function openArtifactTab(threadId: string, input: OpenArtifactInput): void {
	mutateByPerson(threadId, (ws) => openTab(ws, input));
}

/** Shows a pressed link's tab loading at once; null when that link is already loading (its tab is selected). */
export function openLinkLoadingTab(threadId: string, link: ArtifactLink, title: string): string | null {
	let instanceId: string | null = null;
	mutateByPerson(threadId, (ws) => {
		const opened = openLinkTab(ws, link, title, newInstanceId);
		if (opened.started) instanceId = opened.instanceId;
		return opened.ws;
	});
	return instanceId;
}

/** The pressed link named this document: its loading tab becomes the document's tab. */
export function settleLinkLoadingTab(threadId: string, instanceId: string, input: OpenArtifactInput): void {
	mutateByPerson(threadId, (ws) => settleLinkTab(ws, instanceId, input));
}

/** Applies an agent request without overriding the user's chosen canvas surface. */
export function openAgentDocumentTab(threadId: string, input: OpenArtifactInput): void {
	mutate(threadId, (ws) => {
		const opened = { ...openTab(ws, input), activeSurface: ws.activeSurface };
		return openedByAgent(ws, opened, opened.activeTabId!, { view: true, surface: false });
	});
}

/**
 * Opens a browser pane. Only an agent's first reveal of a thread's browser in this app session takes
 * the view; a later one adds a missing tab in the background, even after the user closed it. A nested
 * subagent's browser (`browserThreadId`) opens in the pane of the thread the person is looking at.
 */
export function openBrowserPane(threadId: string, agentOpened = false, browserThreadId = threadId): void {
	const foreground = !agentOpened || !revealedBrowsers.has(threadId);
	if (agentOpened) revealedBrowsers.add(threadId);
	mutate(threadId, (ws) => {
		const opened = openBrowserTab(ws, { threadId: browserThreadId }, newInstanceId, foreground);
		if (!agentOpened) return openedByPerson(ws, opened);
		const tab = opened.tabs.find((entry) => entry.kind === 'browser' && entry.threadId === browserThreadId)!;
		return openedByAgent(ws, opened, tab.instanceId, { view: foreground, surface: foreground });
	});
}

/**
 * Update every tab showing this thread's browser (its own pane's, and a parent's that opened a nested
 * subagent's) without changing its selection or lifecycle.
 */
export function setBrowserPaneLabel(threadId: string, title: string): void {
	const shows = (tab: ArtifactTab) => tab.kind === 'browser' && tab.threadId === threadId && tab.title !== title;
	for (const [workspaceId, ws] of Object.entries(get(threadWorkspaces))) {
		if (!ws.tabs.some(shows)) continue;
		mutate(workspaceId, (current) => ({ ...current, tabs: current.tabs.map((tab) => (shows(tab) ? { ...tab, title } : tab)) }));
	}
}

/** Opens a canonical child conversation beside its still-mounted parent. */
export function openSubagentConversationTab(threadId: string, input: OpenSubagentInput): void {
	mutateByPerson(threadId, (ws) => openSubagentTab(ws, input));
}

/**
 * Opens one of the person's own decisions in the lane that raised it, as its own leaf. One tab per
 * decision: pressing its row again focuses the tab already open.
 */
export function openDecisionTab(threadId: string, input: OpenDecisionInput): void {
	mutateByPerson(threadId, (ws) => openAuxiliaryDecisionTab(ws, input, newInstanceId));
}

/** Preserves read-only access to a pre-existing plan discussion artifact. */
export function openLegacyDiscussionArchiveTab(threadId: string, input: OpenLegacyDiscussionInput): void {
	mutateByPerson(threadId, (ws) => openLegacyDiscussionTab(ws, input));
}

export function closeArtifactTab(threadId: string, instanceId: string): void {
	mutate(threadId, (ws) => closeTab(ws, instanceId));
}

export function setActiveTab(threadId: string, instanceId: string): void {
	mutateByPerson(threadId, (ws) => {
		if (ws.activeTabId === instanceId || !ws.tabs.some((t) => t.instanceId === instanceId)) return null;
		return { ...ws, activeTabId: instanceId, activeSurface: 'artifact' };
	});
}

/** Set only by click/typing inside a pane — never hover, scroll, or programmatic focus. */
export function setActiveSurface(threadId: string, surface: 'chat' | 'artifact'): void {
	mutate(threadId, (ws) => {
		if (ws.activeSurface === surface) return null;
		if (surface === 'artifact' && ws.tabs.length === 0) return null;
		return { ...ws, activeSurface: surface };
	});
}

export function setLeafVisible(threadId: string, visible: boolean): void {
	mutate(threadId, (ws) => {
		if (ws.visible === visible) return null;
		return { ...ws, visible };
	});
}

/** Applies an async load result to the tab that initiated it, never the active one. */
function mutateWithDraftAwareMerge(
	threadId: string,
	update: (ws: ThreadArtifactWorkspace) => ThreadArtifactWorkspace | null,
): void {
	// A successful safe merge retires any settled dropped draft with its tab.
	for (const instanceId of mutate(threadId, update)) clearDraft({ instanceId });
}

export function applyTabLoadSignal(threadId: string, signal: TabLoadSignal): void {
	mutateWithDraftAwareMerge(threadId, (ws) => applyLoadSignal(ws, signal, canMergeDuplicateTabs));
}

/**
 * Whether a tab's text stays beside the message saying where its file went. Typing gets the refusal of its save.
 * An open live document gets the file-gone line, which is never shown for a move CORSIA made itself.
 */
function tabKeepsText(instanceId: string, gone: RevisionCheck['gone']): boolean {
	if (!gone) return false;
	return draftBlocksMerge(instanceId) || (gone === 'missing' && !!get(liveDocumentBindings)[instanceId]);
}

export function applyTabRevisionCheck(threadId: string, instanceId: string, check: RevisionCheck): void {
	if (!check.exists && tabKeepsText(instanceId, check.gone)) return;
	mutateWithDraftAwareMerge(threadId, (ws) => applyRevisionCheck(ws, instanceId, check, canMergeDuplicateTabs));
}

/** Propagates an artifact id resolved outside the load path (e.g. by commenting). */
export function resolveArtifactTab(threadId: string, instanceId: string, artifactId: string): void {
	mutateWithDraftAwareMerge(threadId, (ws) => resolveTabArtifact(ws, instanceId, artifactId, canMergeDuplicateTabs));
}

/** Rebaselines the tab that performed a save, so only it stops showing a dot. */
export function markTabSaved(threadId: string, instanceId: string, revision: string | null): void {
	if (!revision) return;
	mutate(threadId, (ws) => applyOwnSave(ws, instanceId, revision));
}

/** The viewer has landed (or found nothing to land on) for this tab's open. */
export function consumeTabLanding(threadId: string, instanceId: string): void {
	mutate(threadId, (ws) => consumeLanding(ws, instanceId));
}

export function markTabStatus(threadId: string, instanceId: string, status: ArtifactTabStatus): void {
	mutate(threadId, (ws) => {
		const idx = ws.tabs.findIndex((t) => t.instanceId === instanceId);
		if (idx < 0 || ws.tabs[idx].status === status) return null;
		const tabs = ws.tabs.slice();
		tabs[idx] = { ...tabs[idx], status };
		return { ...ws, tabs };
	});
}
