import { onDestroy, untrack } from 'svelte';
import { fromStore, get } from 'svelte/store';
import { endActivityVisit, forgetUnsaved, noteUnsaved, startActivityVisit } from '$lib/activityVisit';
import { watchShownChat } from '$lib/artifactRevisionWatch';
import { sendCommentsOnLeaving } from '$lib/artifactTabClose';
import type { ArtifactTab, OpenArtifactInput } from '$lib/artifactTabs';
import { findDocument, type DocumentLookup } from '$lib/findDocument';
import { openArtifactTab, openBrowserPane, threadWorkspaces } from '$lib/stores/artifactWorkspace';
import { createItemStrip } from './activityItemStrip.svelte';

interface ItemTabPort {
	/** The chat the item came from. Its tabs are the ones the pane shows. */
	thread: string | null;
	/** The thread whose browser a browser step shows; null for every other item. */
	browserThread: string | null;
	/** The item's document. */
	artifactId: () => string | null;
	path: () => string | undefined;
	/** Land on the document's newest unread reply, in this comment's thread. */
	landing: { commentId: string | undefined } | null;
	/** False while a phone shows the list instead: an item not on screen opens nothing in its chat. */
	shown: () => boolean;
}

/**
 * The open item's own tab, among the tabs of the chat it came from. It opens through the calls the chat's own rows
 * use, in a visit: when the person moves on, what they opened here closes and the chat is as it was. If the document was
 * a tab of the chat already, it stays, and only the comments waiting on it go.
 */
export function createItemTab(port: ItemTabPort) {
	const { thread, browserThread, landing } = port;
	const row = createItemStrip(thread, (tab) => isOwn(tab));
	const workspaces = fromStore(threadWorkspaces);
	const workspace = $derived(thread ? workspaces.current[thread] : undefined);
	// Primitives: a re-read of the list hands over new item objects, and the document must not reopen for that.
	const artifactId = $derived(port.artifactId());
	const path = $derived(port.path());
	let lookup = $state<DocumentLookup | { status: 'resolving' } | null>(null);
	let ownTab = $state<string | null>(null);
	let seen = $state(false);
	let opened: OpenArtifactInput | null = null;
	let visit: string | null = null;

	const isOwn = (tab: ArtifactTab) => (browserThread
		? tab.kind === 'browser' && tab.threadId === browserThread
		: tab.instanceId === ownTab || (tab.artifactId !== null && tab.artifactId === artifactId));
	const inFront = $derived(row.leafThread === thread && !!row.front && isOwn(row.front));
	// The browser shows while its tab is open, even with no page in it yet, as in a chat; closing the tab returns to
	// the task.
	const browserShown = $derived(!!browserThread && port.shown() && !!workspace?.tabs.some(isOwn));

	/** The pane is showing the chat's tabs, not a panel of its own. */
	const leafShown = $derived(browserShown || (!browserThread && lookup?.status === 'found'));

	function openDocument(chat: string, input: OpenArtifactInput) {
		visit ??= startActivityVisit(chat);
		row.toItem();
		openArtifactTab(chat, input);
		ownTab = get(threadWorkspaces)[chat]?.activeTabId ?? null;
		if (ownTab) forgetUnsaved({ threadId: chat, instanceId: ownTab });
		opened = { artifactId: input.artifactId, path: input.path, title: input.title };
	}

	/** Bring the item's own tab back in front. */
	function show() {
		if (!thread) return;
		if (browserThread) {
			visit ??= startActivityVisit(thread);
			row.toItem();
			openBrowserPane(thread, false, browserThread);
		} else if (opened) openDocument(thread, opened);
	}

	$effect(() => { if (port.shown()) seen = true; });
	$effect(() => { if (browserThread && port.shown()) untrack(show); });
	// Its files are checked for changes made outside, as when the chat itself is opened.
	$effect(() => {
		const chat = row.leafThread;
		if (chat && leafShown && port.shown()) return untrack(() => watchShownChat(chat));
	});
	$effect(() => {
		if (browserThread || !seen || (!artifactId && !path)) return;
		if (!thread) { lookup = { status: 'missing' }; return; }
		if (!artifactId && path) {
			const title = path.split('/').pop() ?? path;
			lookup = { status: 'found', path, title };
			openDocument(thread, { path, title });
		}
		if (!artifactId) return;
		const id = artifactId;
		lookup = { status: 'resolving' };
		let current = true;
		void findDocument(id).then((found) => {
			if (!current) return;
			lookup = found;
			if (found.status !== 'found') return;
			openDocument(thread, {
				artifactId: id,
				path: found.path,
				title: found.title ?? found.path.split('/').pop() ?? found.path,
				...(landing ? { landOn: 'new-replies' as const, landOnCommentId: landing.commentId } : {}),
			});
		});
		return () => { current = false; };
	});

	onDestroy(() => {
		const own = thread && ownTab ? get(threadWorkspaces)[thread]?.tabs.find((tab) => tab.instanceId === ownTab) : undefined;
		if (thread && own && !own.visitId) void sendCommentsOnLeaving(own).then((saved) => {
			if (!saved) noteUnsaved({ threadId: thread, instanceId: own.instanceId });
		});
		if (visit) endActivityVisit(visit);
	});

	return {
		get lookup() { return lookup; },
		/** The strip also holds the chat's other tabs, so the item's own bars belong over its own tab only. */
		get inFront() { return inFront; },
		/** The tabs the pane lists, the one in front, and the chat that one is from. */
		row,
		get browserShown() { return browserShown; },
		get leafShown() { return leafShown; },
		/** This document is the item's, not another of the chat's: an answer can land after its tab leaves the front. */
		owns: (id: string | null) => id !== null
			&& (id === artifactId || !!workspace?.tabs.some((tab) => isOwn(tab) && tab.artifactId === id)),
		show,
	};
}
