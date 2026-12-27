// The tabs a person opens in a chat while they are in Activity.
//
// Activity shows an item's document among the tabs of the chat it came from. What the person opens there closes when
// they move on, and the chat is as they left it. A visit is one item's stay: it marks the tabs it opened and keeps the
// chat's own view beside them, so both can be read from the workspace at any moment, a restart included.

import type { ArtifactTab, ThreadArtifactWorkspace } from './artifactTabTypes';

/** `id` while its tab is open, else the first tab. */
function frontOf(tabs: ArtifactTab[], id: string | null): string | null {
	return tabs.some((tab) => tab.instanceId === id) ? id : tabs[0]?.instanceId ?? null;
}

function marked(tab: ArtifactTab, visitId: string | undefined): ArtifactTab {
	return tab.visitId === visitId ? tab : { ...tab, visitId };
}

export function startVisit(ws: ThreadArtifactWorkspace, id: string): ThreadArtifactWorkspace {
	const { activeTabId, visible, activeSurface } = ws;
	return { ...ws, visit: { id, activeTabId, visible, activeSurface } };
}

/** The chat as it is without any visit: its own tabs, and the view it had. */
export function withoutVisit(ws: ThreadArtifactWorkspace): ThreadArtifactWorkspace {
	const { visit, ...rest } = ws;
	const tabs = ws.tabs.filter((tab) => !tab.visitId);
	if (!visit && tabs.length === ws.tabs.length) return ws;
	const { activeTabId, visible, activeSurface } = visit ?? ws;
	const open = tabs.length > 0;
	return {
		...rest,
		tabs,
		activeTabId: frontOf(tabs, activeTabId),
		visible: open && visible,
		activeSurface: open ? activeSurface : 'chat',
	};
}

/** What the views draw. A tab whose visit has ended only waits for its save, so it isn't shown; if the save fails, it is the chat's and shows. */
export function withoutClosing(ws: ThreadArtifactWorkspace): ThreadArtifactWorkspace {
	const tabs = ws.tabs.filter((tab) => !tab.visitId || tab.visitId === ws.visit?.id);
	return tabs.length === ws.tabs.length ? ws : { ...ws, tabs };
}

/** Ends the visit: the chat's view returns at once. Its marked tabs stay, unseen (`withoutClosing`), until each one's save is in. */
export function finishVisit(ws: ThreadArtifactWorkspace, id: string): ThreadArtifactWorkspace | null {
	return ws.visit?.id === id ? { ...withoutVisit(ws), tabs: ws.tabs } : null;
}

/**
 * After the person opened or picked a tab. A new one belongs to the visit under way, or to the chat when there is none;
 * one left by an earlier visit is taken over the same way. The chat's own tab stays the chat's.
 */
export function openedByPerson(before: ThreadArtifactWorkspace, after: ThreadArtifactWorkspace): ThreadArtifactWorkspace {
	const visitId = after.visit?.id;
	const tabs = after.tabs.map((tab) => {
		const known = before.tabs.find((entry) => entry.instanceId === tab.instanceId);
		if (!known) return marked(tab, visitId);
		return marked(tab, known.visitId && tab.instanceId === after.activeTabId ? visitId : known.visitId);
	});
	return tabs.every((tab, index) => tab === after.tabs[index]) ? after : { ...after, tabs };
}

function keptByChat(ws: ThreadArtifactWorkspace, instanceId: string): ThreadArtifactWorkspace {
	if (!ws.tabs.some((tab) => tab.instanceId === instanceId && tab.visitId)) return ws;
	return { ...ws, tabs: ws.tabs.map((tab) => (tab.instanceId === instanceId ? marked(tab, undefined) : tab)) };
}

/** After an agent opened a tab: it is the chat's. When it took the view, that is the view the chat keeps. */
export function openedByAgent(
	ws: ThreadArtifactWorkspace,
	instanceId: string,
	took: { view: boolean; surface: boolean },
): ThreadArtifactWorkspace {
	const kept = keptByChat(ws, instanceId);
	if (!kept.visit || !took.view) return kept;
	const activeSurface = took.surface ? 'artifact' : kept.visit.activeSurface;
	return { ...kept, visit: { ...kept.visit, activeTabId: instanceId, visible: true, activeSurface } };
}

/**
 * A visit's tab whose save failed: it stays in its chat, beside the tab in front. The save can fail long after the person
 * moved on, so it never takes the view or the cursor from what they are doing; the status strip leads them to it.
 */
export function keepUnsavedTab(ws: ThreadArtifactWorkspace, instanceId: string): ThreadArtifactWorkspace {
	const kept = keptByChat(ws, instanceId);
	return kept.visit
		? { ...kept, visit: { ...kept.visit, activeTabId: kept.visit.activeTabId ?? instanceId } }
		: { ...kept, activeTabId: kept.activeTabId ?? instanceId };
}

/** The person asked to see this tab in its chat: that is the view the chat shows, once the visit under way ends. */
export function frontInChat(ws: ThreadArtifactWorkspace, instanceId: string): ThreadArtifactWorkspace {
	const front = { activeTabId: instanceId, visible: true, activeSurface: 'artifact' as const };
	const kept = keptByChat(ws, instanceId);
	return kept.visit ? { ...kept, visit: { ...kept.visit, ...front } } : { ...kept, ...front };
}

/** The person asked for the chat itself: a phone shows it, not the chat's document, once the visit ends. */
export function landOnChat(ws: ThreadArtifactWorkspace): ThreadArtifactWorkspace {
	return { ...ws, activeSurface: 'chat', ...(ws.visit ? { visit: { ...ws.visit, activeSurface: 'chat' as const } } : {}) };
}
