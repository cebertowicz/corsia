import { get, writable } from 'svelte/store';
import { requestArtifactTabClose, sendCommentsOnLeaving } from '$lib/artifactTabClose';
import type { ArtifactTab } from '$lib/artifactTabTypes';
import { newInstanceId } from '$lib/artifactTabs';
import { finishVisit, keepUnsavedTab, startVisit } from '$lib/artifactVisitTabs';
import { mutateWorkspace, threadWorkspaces } from '$lib/stores/artifactWorkspace';

interface Visit {
	id: string;
	/** The item's chat, and any other whose unsaved document the person opened beside the item (`coverChat`). */
	chats: string[];
}

/** The item Activity is showing. One at a time. */
let current: Visit | null = null;

/** A tab, and the chat that holds it. */
export interface TabPlace {
	threadId: string;
	instanceId: string;
}

const unsaved = writable<TabPlace[]>([]);
/**
 * The documents the person left in Activity whose save failed. Each tab stays in its own chat; Activity's strip lists it
 * too until it is saved (`activityItemStrip`), so it can be found where it was left. In memory: after a restart the chat has it.
 */
export const leftUnsaved = { subscribe: unsaved.subscribe };

const isAt = (a: TabPlace, b: TabPlace) => a.threadId === b.threadId && a.instanceId === b.instanceId;

export function noteUnsaved(place: TabPlace): void {
	unsaved.update((all) => (all.some((entry) => isAt(entry, place)) ? all : [...all, place]));
}

/** The tab is saved, or the person has it open again as the item itself. */
export function forgetUnsaved(place: TabPlace): void {
	unsaved.update((all) => (all.some((entry) => isAt(entry, place)) ? all.filter((entry) => !isAt(entry, place)) : all));
}

/** Another item opened: each document left unsaved tries its save again, and its waiting comments go once that is in. Its tab is the sign that it failed, so failing again says nothing. */
export function retryUnsaved(openArtifactId: string | null): void {
	for (const place of get(unsaved)) {
		const tab = get(threadWorkspaces)[place.threadId]?.tabs.find((entry) => entry.instanceId === place.instanceId);
		// The item's own document is open again, not left.
		if (tab?.artifactId && tab.artifactId === openArtifactId) continue;
		void Promise.resolve(tab ? sendCommentsOnLeaving(tab, true) : true).then((done) => {
			if (done) forgetUnsaved(place);
		});
	}
}

/** An item is about to open a tab in its chat. Returns the visit's id; the last visit ends here if it hasn't. */
export function startActivityVisit(threadId: string): string {
	endActivityVisit();
	current = { id: newInstanceId(), chats: [] };
	coverChat(threadId);
	return current.id;
}

/** The visit under way shows this chat's tabs too, so the chat gets its own view back when the visit ends. */
export function coverChat(threadId: string): void {
	const visit = current;
	if (!visit || visit.chats.includes(threadId)) return;
	visit.chats.push(threadId);
	mutateWorkspace(threadId, (ws) => startVisit(ws, visit.id));
}

/**
 * The person moved on: the chat's own view returns, and what they opened closes. Called by the next visit, by the pane's
 * unmount, which a leave transition can delay, and by the shell; the later ones find nothing to do.
 */
export function endActivityVisit(id?: string): void {
	if (!current || (id && id !== current.id)) return;
	const visit = current;
	current = null;
	for (const threadId of visit.chats) {
		mutateWorkspace(threadId, (ws) => finishVisit(ws, visit.id));
		for (const tab of tabsOf(threadId, visit.id)) closeVisitTab(threadId, visit.id, tab);
	}
}

function tabsOf(threadId: string, id: string): ArtifactTab[] {
	return (get(threadWorkspaces)[threadId]?.tabs ?? []).filter((tab) => tab.visitId === id);
}

function closeVisitTab(threadId: string, id: string, tab: ArtifactTab): void {
	// A save can take a while. The person may have opened the tab again by then, in the chat or on the next item.
	const stillCloses = () => tabsOf(threadId, id).some((entry) => entry.instanceId === tab.instanceId);
	const keep = () => {
		if (!stillCloses()) return;
		mutateWorkspace(threadId, (ws) => keepUnsavedTab(ws, tab.instanceId));
		noteUnsaved({ threadId, instanceId: tab.instanceId });
	};
	void requestArtifactTabClose(threadId, tab, keep, false, stillCloses);
}
