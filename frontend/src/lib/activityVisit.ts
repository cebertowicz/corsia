import { get } from 'svelte/store';
import { requestArtifactTabClose } from '$lib/artifactTabClose';
import type { ArtifactTab } from '$lib/artifactTabTypes';
import { newInstanceId } from '$lib/artifactTabs';
import { finishVisit, keepUnsavedTab, startVisit } from '$lib/artifactVisitTabs';
import { mutateWorkspace, threadWorkspaces } from '$lib/stores/artifactWorkspace';

interface Visit {
	threadId: string;
	id: string;
}

/** The item Activity is showing, by its chat. One at a time. */
let current: Visit | null = null;

/** An item is about to open a tab in its chat. Returns the visit's id; the last visit ends here if it hasn't. */
export function startActivityVisit(threadId: string): string {
	endActivityVisit();
	const id = newInstanceId();
	current = { threadId, id };
	mutateWorkspace(threadId, (ws) => startVisit(ws, id));
	return id;
}

/**
 * The person moved on: the chat's own view returns, and what they opened closes. Called by the next visit, by the pane's
 * unmount, which a leave transition can delay, and by the shell; the later ones find nothing to do.
 */
export function endActivityVisit(id?: string): void {
	if (!current || (id && id !== current.id)) return;
	const visit = current;
	current = null;
	mutateWorkspace(visit.threadId, (ws) => finishVisit(ws, visit.id));
	for (const tab of tabsOf(visit)) closeVisitTab(visit, tab);
}

function tabsOf({ threadId, id }: Visit): ArtifactTab[] {
	return (get(threadWorkspaces)[threadId]?.tabs ?? []).filter((tab) => tab.visitId === id);
}

function closeVisitTab(visit: Visit, tab: ArtifactTab): void {
	// A save can take a while. The person may have opened the tab again by then, in the chat or on the next item.
	const stillCloses = () => tabsOf(visit).some((entry) => entry.instanceId === tab.instanceId);
	const keep = () => {
		if (stillCloses()) mutateWorkspace(visit.threadId, (ws) => keepUnsavedTab(ws, tab.instanceId));
	};
	void requestArtifactTabClose(visit.threadId, tab, keep, false, stillCloses);
}
