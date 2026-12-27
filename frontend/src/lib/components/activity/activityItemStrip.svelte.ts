import { fromStore } from 'svelte/store';
import { coverChat, leftUnsaved } from '$lib/activityVisit';
import type { ArtifactLeafStrip } from '$lib/artifactLeafProps';
import { requestArtifactTabClose } from '$lib/artifactTabClose';
import type { ArtifactTab } from '$lib/artifactTabTypes';
import { getActiveTab, setActiveTab, shownWorkspace, threadWorkspaces } from '$lib/stores/artifactWorkspace';
import { docSaveActivities, draftSaved } from '$lib/stores/docSaveActivity';
import { docSaveDrafts } from '$lib/stores/docSaveDrafts';

/**
 * The tabs the open item's pane lists: its chat's own and, just before the item's, any document from another chat that the
 * person left here and that couldn't be saved. Beside the item it is in view with it, however many files the chat has open.
 * Picking one of those shows it from its own chat, in place of the item's tabs' document, until the person picks a tab of
 * the item's chat again.
 */
export function createItemStrip(thread: string | null, isItem: (tab: ArtifactTab) => boolean) {
	const workspaces = fromStore(threadWorkspaces);
	const left = fromStore(leftUnsaved);
	const drafts = fromStore(docSaveDrafts);
	const saves = fromStore(docSaveActivities);
	/** The last tab picked from another chat. It stays listed while in front, so saving it doesn't take it away. */
	let picked = $state<{ threadId: string; instanceId: string } | null>(null);

	const own = $derived(shownWorkspace(workspaces.current, thread));
	const visitId = $derived(own.visit?.id);

	const isUnsaved = ({ instanceId }: ArtifactTab) => {
		const draft = drafts.current[instanceId];
		return !!draft && !draftSaved(draft, saves.current[instanceId]);
	};
	function listedOf(threadId: string): ArtifactTab[] {
		return shownWorkspace(workspaces.current, threadId).tabs.filter((tab) => {
			// A link pressed in that document opened beside it, in its chat.
			if (tab.visitId) return tab.visitId === visitId;
			if (picked?.instanceId === tab.instanceId) return true;
			return left.current.some((entry) => entry.threadId === threadId && entry.instanceId === tab.instanceId) && isUnsaved(tab);
		});
	}
	const others = $derived([...new Set([...left.current.map((entry) => entry.threadId), ...(picked ? [picked.threadId] : [])])]
		.filter((threadId) => threadId !== thread)
		.flatMap((threadId) => listedOf(threadId).map((tab) => ({ threadId, tab }))));
	/** Closing the picked tab can leave its chat's own document in front there, which isn't listed: the item's shows again. */
	const aside = $derived.by(() => {
		if (!picked) return null;
		const front = getActiveTab(shownWorkspace(workspaces.current, picked.threadId));
		return others.some(({ tab }) => tab.instanceId === front?.instanceId) ? picked.threadId : null;
	});
	const tabs = $derived.by(() => {
		const at = own.tabs.findIndex(isItem);
		const before = at < 0 ? own.tabs.length : at;
		return [...own.tabs.slice(0, before), ...others.map(({ tab }) => tab), ...own.tabs.slice(before)];
	});
	const front = $derived(getActiveTab(aside ? shownWorkspace(workspaces.current, aside) : own));

	const chatOf = (instanceId: string) => others.find(({ tab }) => tab.instanceId === instanceId)?.threadId ?? thread;

	function onSelect(instanceId: string) {
		const threadId = chatOf(instanceId);
		if (!threadId) return;
		picked = threadId === thread ? null : { threadId, instanceId };
		if (picked) coverChat(threadId);
		setActiveTab(threadId, instanceId);
	}

	const strip: ArtifactLeafStrip = {
		get tabs() { return tabs; },
		onSelect,
		/** A close whose save fails brings the tab in front instead, with its text and the reason. */
		onClose(instanceId, onHeld) {
			const threadId = chatOf(instanceId);
			const tab = tabs.find((entry) => entry.instanceId === instanceId);
			if (threadId && tab) void requestArtifactTabClose(threadId, tab, () => { onSelect(instanceId); onHeld?.(); }, true);
		},
	};

	return {
		strip,
		/** The tab in front in the pane. */
		get front() { return front; },
		/** The chat whose document the pane shows: the item's, unless a tab of another is in front. */
		get leafThread() { return aside ?? thread; },
		/** Show the item's own chat again. */
		toItem() { picked = null; },
	};
}
