import { restoreWorkspace, type ThreadArtifactWorkspace } from '$lib/artifactTabs';
import { withoutVisit } from '$lib/artifactVisitTabs';

const STORAGE_KEY = 'corsia:artifactWorkspace:v1';

export interface PersistedShape {
	threads: Record<string, ThreadArtifactWorkspace>;
	splitWidth: number | null;
}

/** The tabs each chat had when the app was last open. */
export function loadPersisted(): PersistedShape {
	if (typeof localStorage === 'undefined') return { threads: {}, splitWidth: null };
	try {
		const raw = localStorage.getItem(STORAGE_KEY);
		if (!raw) return { threads: {}, splitWidth: null };
		const parsed = JSON.parse(raw);
		if (!parsed || typeof parsed !== 'object') return { threads: {}, splitWidth: null };
		const threads: Record<string, ThreadArtifactWorkspace> = {};
		for (const [threadId, value] of Object.entries(parsed.threads ?? {})) {
			const restored = restoreWorkspace(value);
			if (restored && restored.tabs.length) threads[threadId] = restored;
		}
		const splitWidthValue = typeof parsed.splitWidth === 'number' ? parsed.splitWidth : null;
		return { threads, splitWidth: splitWidthValue };
	} catch {
		return { threads: {}, splitWidth: null };
	}
}

function persistentWorkspace(current: ThreadArtifactWorkspace): ThreadArtifactWorkspace | null {
	const workspace = withoutVisit(current);
	// A link still resolving has no file to reopen.
	const tabs = workspace.tabs.filter((tab) => tab.kind === 'document' && !tab.link);
	if (tabs.length === 0) return null;
	const activeTabId = tabs.some((tab) => tab.instanceId === workspace.activeTabId)
		? workspace.activeTabId
		: tabs[0].instanceId;
	return { ...workspace, tabs, activeTabId };
}

export function savePersisted({ threads, splitWidth }: PersistedShape): void {
	if (typeof localStorage === 'undefined') return;
	try {
		const kept: Record<string, ThreadArtifactWorkspace> = {};
		for (const [threadId, workspace] of Object.entries(threads)) {
			const persistent = persistentWorkspace(workspace);
			if (persistent) kept[threadId] = persistent;
		}
		const payload: PersistedShape = { threads: kept, splitWidth };
		localStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
	} catch {
		// Best-effort — quota or private-mode failures leave in-memory state intact.
	}
}
