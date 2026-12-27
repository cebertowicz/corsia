<script lang="ts">
	import { onDestroy, tick, untrack } from 'svelte';
	import { get } from 'svelte/store';
	import { isMobile } from '$lib/stores/viewport';
	import { createActivityQueue } from '$lib/stores/activityQueue.svelte';
	import { activityPhoneItem } from '$lib/stores/activityPhoneItem';
	import { emailDraftHeaders } from '$lib/stores/emailDraftHeaders';
	import { emailTabTitle } from '$lib/emailDraft';
	import { activityOpenRequest } from '$lib/stores/activityOpen';
	import { threadWorkspaces, emptyWorkspace, getActiveTab, hasChangedTab, setActiveTab } from '$lib/stores/artifactWorkspace';
	import ArtifactTabSheet from '$lib/components/ArtifactTabSheet.svelte';
	import { activityWorkspaceKey } from '$lib/stores/activityWorkspace';
	import { requestArtifactTabClose } from '$lib/artifactTabClose';
	import { emitProductEvent } from '$lib/product_events';
	import type { ActivityQueueItem } from '$lib/api/activityQueue';
	import ActivityList from './ActivityList.svelte';
	import ActivityItemPane from './ActivityItemPane.svelte';
	import ClosedItemPane from './ClosedItemPane.svelte';
	import { documentDetailOf, documentOf, followerOf, keepInPlace, matchingDocumentRows, paneLine, repliesOf, settledArtifact, tabOf, type ActivityTab, type DecisionDraft } from './activityItems';
	import { isLater } from './activityPlace';
	import { createPlacing } from './activityPlacing.svelte';
	import { createNoteActions } from './activityNoteActions.svelte';
	import { createFinish } from './activityFinish';
	import ActivityHeadAside from './ActivityHeadAside.svelte';
	/**
	 * Activity: two lists beside the pane the chat uses. Your tasks holds everything waiting on the person, ranked by
	 * the scope's conductor (CORSIA in the workspace); Notifications holds documents and closed items where agents answered the
	 * person's comments, newest reply first. The top task opens on arrival; acting re-reads the queue and the item that followed
	 * it in the same list opens. Switching tabs changes only the list. On a phone the list and the item take turns, and
	 * the app's header carries back to the list.
	 */
	let {
		projectId = null,
		onSelectThread,
		onHeaderInset = () => {},
	}: {
		projectId?: string | null;
		onSelectThread: (threadId: string) => void | Promise<void>;
		/** The item pane's width, published as the chat's document column is, so the app header gives that segment to the pane's tab and tools. */
		onHeaderInset?: (width: number | null) => void;
	} = $props();

	let paneWidth = $state(0);
	let paneCol = $state<HTMLElement>();
	$effect(() => {
		onHeaderInset(!$isMobile && paneWidth > 0 ? paneWidth : null);
		return () => onHeaderInset(null);
	});

	const store = createActivityQueue(() => projectId);
	const workspaceKey = $derived(activityWorkspaceKey(projectId));
	/** The item open in the pane; on a phone, the item marked in the list until it is tapped open. */
	let openKey = $state<string | null>(null);
	/** Phone only: the item is on screen instead of the list. */
	let phoneOpen = $state(false);
	let phoneTabsOpen = $state(false);
	/** The tab showing; the open item may belong to the other one. */
	let tab = $state<ActivityTab>('tasks');
	/** Each list's order as the person last saw it, so an item that leaves is followed by what came after it. */
	let seen: Record<ActivityTab, string[]> = { tasks: [], notifications: [] };
	/** Each tab's own scroll, restored when the person comes back to it. */
	const scrolls: Record<ActivityTab, number> = { tasks: 0, notifications: 0 };
	/** The open item, kept where it was while the person reads why the server let it go; released when they move on. */
	let kept = $state<ActivityQueueItem | null>(null);
	let arrived = false;
	let list = $state<ActivityList | undefined>(undefined);
	let listScroll: HTMLElement;
	let paneInstance = $state(0);
	let lastOpen: ActivityQueueItem | null = null;
	let refusedKeep = false, holdOpen = false; // holdOpen: after an approval is answered nothing opens until a row is picked
	let advancing: string | null = null;
	const decisionDrafts = new Map<string, DecisionDraft>();

	$effect(() => {
		void projectId;
		return untrack(() => {
			openKey = null;
			phoneOpen = false;
			tab = 'tasks';
			seen = { tasks: [], notifications: [] };
			notes.reset();
			kept = null;
			lastOpen = null;
			refusedKeep = false;
			advancing = null; holdOpen = false;
			decisionDrafts.clear();
			paneInstance += 1;
			arrived = false;
			emitProductEvent('activity', 'opened', { scope: projectId ? 'project' : 'workspace' });
			return store.start();
		});
	});

	const keptIn = (list: ActivityTab) => (kept && tabOf(kept) === list ? kept : null);
	// The person's moves, sent to the server and read back; setting aside the open item moves on to the next Today item.
	const placing = createPlacing({
		queue: () => store.queue, reload: () => store.reload(), openKey: () => openKey,
		onLeft: (key) => { advance((store.queue?.items ?? []).filter((item) => item.key !== key), key); },
	});
	const todayCount = $derived(store.queue?.count ?? 0);
	const notes = createNoteActions({ notifications: () => notifications, openKey: () => openKey, actOnOpen: () => acted(paneInstance), reload: () => store.reload() });
	const finish = createFinish({ openKey: () => openKey, actOnOpen: () => acted(paneInstance), reload: () => store.reload() });
	const tasks = $derived(keepInPlace(store.queue?.items ?? [], keptIn('tasks'), seen.tasks));
	const notifications = $derived(keepInPlace(store.queue?.notifications.items ?? [], keptIn('notifications'), seen.notifications));
	const loading = $derived(store.status === 'loading');
	const openItem = $derived([...tasks, ...notifications].find((item) => item.key === openKey) ?? null);
	const workspace = $derived($threadWorkspaces[workspaceKey] ?? emptyWorkspace());
	const activeTab = $derived(getActiveTab(workspace));
	// The phone's tab sheet only makes sense over open tabs, as in a thread: closing the last one closes it.
	$effect(() => { if (workspace.tabs.length === 0) phoneTabsOpen = false; });
	/** The open item has left the server's lists and is kept where it was while the person stays on it. */
	const openGone = $derived(!!kept && kept.key === openKey
		&& ![...(store.queue?.items ?? []), ...(store.queue?.notifications.items ?? [])].some((item) => item.key === openKey));
	/** A notification the person still has open after its replies were read: its row reads "All replies read". */
	const allReadKey = $derived(openGone && kept && tabOf(kept) === 'notifications' ? kept.key : null);

	$effect(() => { if (openItem) lastOpen = openItem; });

	// Reconcile before the DOM update, so a vanished row never unmounts its pane or draft.
	// Transition                     | openKey              | kept      | paneInstance remounts
	// First read                     | first key or null    | null      | no
	// Present key                    | unchanged            | null      | no
	// Acted departure                | follower or null     | null      | yes
	// Same document and thread rekey | new key              | null      | no
	// Other departure                | unchanged            | lastOpen  | no
	// Rows arrive in empty pane      | first key            | null      | no
	// Explicit navigation            | selected key         | null      | yes, if changed
	// Refused act                    | unchanged            | open item | no
	// Scope change                   | null, then first key | null      | yes
	$effect.pre(() => {
		const queue = store.queue;
		const request = $activityOpenRequest;
		if (store.status !== 'ready' || !queue) return;
		untrack(() => {
			const row = listScroll?.querySelector<HTMLElement>('[data-activity-row][aria-current="true"]');
			const top = row?.getBoundingClientRect().top;
			const instance = paneInstance;
			const lists = { tasks: queue.items, notifications: queue.notifications.items };
			const current = [...queue.items, ...queue.notifications.items];
			const keys = current.map((item) => item.key);
			// Another surface asked for one of the to-dos: it opens in Your tasks, as a tap on its row would.
			const wanted = request?.externalId ? lists.tasks.find((item) => item.external_id === request.externalId) : undefined;
			if (request) activityOpenRequest.set(null);
			if (wanted) {
				arrived = true;
				tab = 'tasks';
				moveTo(wanted.key);
				if ($isMobile) phoneOpen = true;
			}
			if (!arrived) {
				arrived = true;
				openKey = (lists.tasks.find((item) => !isLater(item)) ?? null)?.key ?? null;
			} else if (openKey && !keys.includes(openKey) && advancing === openKey && lastOpen) {
				advance(lists[tabOf(lastOpen)], openKey);
			} else if (openKey && !keys.includes(openKey) && lastOpen) {
				const matches = matchingDocumentRows(lastOpen, current);
				if (matches.length === 1) {
					openKey = matches[0].key;
					kept = null;
				} else kept = lastOpen;
			} else if (!openKey && !holdOpen) openKey = (lists[tab].find((item) => !isLater(item)) ?? null)?.key ?? null;
			else if (openKey && keys.includes(openKey)) kept = null;
			const keptFor = (list: ActivityTab) => (kept && tabOf(kept) === list ? kept : null);
			seen = {
				tasks: keepInPlace(lists.tasks, keptFor('tasks'), seen.tasks).map((item) => item.key),
				notifications: keepInPlace(lists.notifications, keptFor('notifications'), seen.notifications).map((item) => item.key),
			};
			const listed = new Set(keys);
			notes.keepListed(listed);
			if (row && top !== undefined && row.getClientRects().length) void tick().then(() => {
				if (paneInstance !== instance) return;
				const updated = listScroll?.querySelector<HTMLElement>('[data-activity-row][aria-current="true"]');
				if (updated) listScroll.scrollTop += updated.getBoundingClientRect().top - top;
			});
		});
	});

	/**
	 * After the open item leaves, focus that went with it lands on the row now open, never on the page. A phone
	 * showing the next item hides the list behind it, so there focus lands on that item's own heading.
	 */
	async function refocus() {
		await tick();
		const active = typeof document === 'undefined' ? null : document.activeElement;
		if (active && active !== document.body) return;
		if (get(isMobile) && phoneOpen && openKey) (paneCol?.querySelector<HTMLElement>('h1[tabindex]') ?? paneCol)?.focus();
		else list?.focusOpen();
	}

	/** Opening another row is moving on: a kept item is let go. */
	function moveTo(key: string) {
		if (key !== openKey) {
			advancing = null; holdOpen = false;
			refusedKeep = false;
			kept = null;
			paneInstance += 1;
		}
		openKey = key;
	}

	/** Keep an approved review's unread document open; otherwise advance within its list. A Later item opens only when picked. */
	function advance(current: readonly ActivityQueueItem[], key: string) {
		advancing = null;
		kept = null;
		const artifact = settledArtifact(lastOpen);
		const document = artifact ? store.queue?.notifications.items.find((item) => documentDetailOf(item)?.artifact_id === artifact) : undefined;
		if (document) { openKey = document.key; return; }
		const list = lastOpen ? tabOf(lastOpen) : tab;
		const following = lastOpen?.kind === 'approval' ? null : followerOf(seen[list], key, current.filter((item) => !isLater(item)));
		if (following) moveTo(following);
		else { holdOpen = lastOpen?.kind === 'approval'; openKey = null; phoneOpen = false; paneInstance += 1; }
		void refocus();
	}

	async function acted(instance: number) {
		if (instance !== paneInstance) return;
		const key = openKey;
		const keep = refusedKeep;
		refusedKeep = false;
		// A send claim can remove the draft before its review settles. Read the final lists first,
		// so an unread document that returns to Notifications remains open.
		if (!keep && key && lastOpen?.kind === 'draft') {
			await store.reload();
			await tick();
			if (instance !== paneInstance || openKey !== key || store.failure !== null) return;
			const current = store.queue?.items ?? [];
			if (!current.some((item) => item.key === key)) advance(current, key);
			return;
		}
		if (!keep && key) {
			advancing = key;
			const queue = store.queue;
			const list = lastOpen ? tabOf(lastOpen) : tab;
			const current = (list === 'tasks' ? queue?.items : queue?.notifications.items) ?? [];
			if (!current.some((item) => item.key === key)) advance(current, key);
		}
		await store.reload();
		await tick();
		if (advancing === key) advancing = null;
	}

	function open(key: string) {
		notes.clearMarkAllFailed();
		const kind = [...tasks, ...notifications].find((item) => item.key === key)?.kind;
		moveTo(key);
		if (get(isMobile)) phoneOpen = true;
		emitProductEvent('activity', 'row_opened', { kind });
	}

	/** Keep an open item; otherwise select the destination's first row without leaving the phone list. */
	async function switchTab(to: ActivityTab) {
		if (to === tab) return;
		scrolls[tab] = listScroll?.scrollTop ?? 0;
		tab = to;
		const first = (to === 'tasks' ? tasks : notifications).find((item) => !isLater(item));
		if (!openKey && first && !holdOpen) moveTo(first.key);
		emitProductEvent('activity', 'tab_opened', { tab: to });
		await tick();
		if (listScroll) listScroll.scrollTop = scrolls[to];
	}

	function openChat(threadId: string) {
		void onSelectThread(threadId);
	}

	// The open item's set-aside control, in the app header; a phone's list screen has none (its rows open the menu).
	const asideItem = $derived(openItem && tabOf(openItem) === 'tasks' && !openGone && (!$isMobile || phoneOpen) ? openItem : null);

	// A phone shows one screen at a time; the header gives the open item its way back to the list it came from.
	$effect(() => {
		const showing = $isMobile && phoneOpen && openItem !== null;
		const document = showing && openItem && documentOf(openItem);
		const browserThread = openItem?.kind === 'task' && 'browser_thread_id' in openItem.detail ? openItem.detail.browser_thread_id : null;
		const tabForItem = document && activeTab?.kind === 'document' && activeTab.artifactId === document.artifactId
			? activeTab : browserThread && activeTab?.kind === 'browser' && activeTab.threadId === browserThread ? activeTab : null;
		activityPhoneItem.set(showing
			? {
				backLabel: tab === 'notifications' ? 'Notifications' : 'Your tasks',
				tabsOpen: phoneTabsOpen,
				onBack: () => {
					if (phoneTabsOpen) { phoneTabsOpen = false; return; }
					phoneOpen = false;
					void tick().then(() => { if (listScroll) listScroll.scrollTop = scrolls[tab]; });
				},
				...(tabForItem ? { artifact: {
					title: emailTabTitle(tabForItem.artifactId ? $emailDraftHeaders[tabForItem.artifactId] : undefined, tabForItem.title), tabCount: workspace.tabs.length,
					anyChanged: hasChangedTab(workspace), onTabs: () => { phoneTabsOpen = !phoneTabsOpen; },
				} } : {}),
			}
			: null);
	});

	/** On a phone the list scrolls away while an item is open, so its place is saved as the item opens. */
	$effect.pre(() => {
		if ($isMobile && phoneOpen) untrack(() => { scrolls[tab] = listScroll?.scrollTop ?? scrolls[tab]; });
	});

	onDestroy(() => {
		activityPhoneItem.set(null);
		// Activity's pane closes with it; each document is closed the ordinary way, so a pending edit saves.
		const key = untrack(() => workspaceKey);
		for (const tab of get(threadWorkspaces)[key]?.tabs ?? []) void requestArtifactTabClose(key, tab, () => {});
	});
</script>

{#if asideItem}<ActivityHeadAside item={asideItem} today={placing.today} onChoose={(item, choice) => void placing.choose(item, choice)} />{/if}
<div class="activity" class:phone={$isMobile} class:phone-item={$isMobile && phoneOpen && openItem} class:phone-artifact={$isMobile && phoneOpen && !!$activityPhoneItem?.artifact}>
	<section class="list-col" aria-label="Activity">
		<div class="list-scroll" data-notice-scroll bind:this={listScroll}>
			<ActivityList
				bind:this={list}
				{tab}
				{tasks}
				{notifications}
				taskCount={todayCount}
				today={placing.today}
				onSetAside={(item, choice) => placing.choose(item, choice)}
				onFinish={finish}
				notificationCount={store.queue?.notifications.count ?? 0}
				ranker={store.queue?.ranker ?? null}
				{openKey}
				{allReadKey}
				dismissFailed={notes.dismissFailed}
				markingAll={notes.markingAll}
				markAllFailed={notes.markAllFailed ? 'Couldn’t mark these read. Try again.' : null}
				{loading}
				failure={store.status === 'error' ? store.failure : null}
				stale={store.status === 'ready' && store.failure !== null}
				onTab={(to) => void switchTab(to)}
				onOpen={open}
				onDismiss={(key) => void notes.dismiss(key)}
				onMarkAllRead={() => void notes.markAllRead()}
				onOpenRanker={() => { const ranker = store.queue?.ranker; if (ranker) openChat(ranker.thread_id); }}
				onRetry={() => void store.reload()}
			/>
		</div>
		<p class="nothere">Not gathered here: email you receive, and questions and replies inside chats. Open the chat to see them.</p>
	</section>
	<section class="pane-col" tabindex="-1" data-notice-clear={$isMobile ? undefined : ''} bind:this={paneCol} bind:offsetWidth={paneWidth} aria-label={openItem ? openItem.title : 'Nothing open'}>
		{#if openItem}
			{#key paneInstance}
				{@const mountedInstance = paneInstance}
				{@const closed = repliesOf(openItem)}
				{#if closed}
					<ClosedItemPane item={closed.item} {workspaceKey} phone={$isMobile} onScreen={!$isMobile || phoneOpen} stale={$isMobile && phoneOpen && store.failure !== null} onRead={() => store.reload()} onOpenChat={openChat} />
				{:else}
					<ActivityItemPane item={openItem} {workspaceKey} phone={$isMobile} onScreen={!$isMobile || phoneOpen} draft={decisionDrafts.get(openItem.key)} onDraft={(draft, key) => { if (draft) decisionDrafts.set(key, draft); else decisionDrafts.delete(key); }} onClearDraft={(key) => decisionDrafts.delete(key)} allRead={allReadKey !== null} stale={$isMobile && phoneOpen && store.failure !== null} noLonger={openGone && allReadKey === null} onActed={() => acted(mountedInstance)} onKeep={() => { if (mountedInstance === paneInstance) { kept = openItem; refusedKeep = true; } }} onRead={() => store.reload()} onOpenChat={openChat} />
				{/if}
			{/key}
		{:else if !loading && store.status === 'ready'}
			<div class="nothing">{paneLine(tab, (tab === 'tasks' ? tasks : notifications).length, tab === 'tasks' ? todayCount : undefined)}</div>
		{/if}
	</section>
</div>

{#if $isMobile && phoneOpen && phoneTabsOpen}
	<ArtifactTabSheet tabs={workspace.tabs} activeKey={workspace.activeTabId}
		onSelect={(id) => setActiveTab(workspaceKey, id)}
		onClose={(id) => { const tab = workspace.tabs.find((entry) => entry.instanceId === id); if (tab) void requestArtifactTabClose(workspaceKey, tab, () => { setActiveTab(workspaceKey, id); phoneTabsOpen = false; }, true); }}
		onCloseSheet={() => { phoneTabsOpen = false; }} />
{/if}

<style>
	.activity { flex: 1; min-height: 0; display: flex; overflow: hidden; }
	.list-col {
		display: flex; flex-direction: column; flex: none; width: clamp(320px, 36%, 455px); min-height: 0;
		border-right: 1px solid var(--border-subtle);
		/* The app's header names Activity in the band above the list. */
		padding-top: calc(var(--header-bottom) + var(--status-reading-height, 0px)); box-sizing: border-box;
	}
	.list-scroll { flex: 1; min-height: 0; overflow-y: auto; overscroll-behavior: contain; overflow-anchor: none; }
	/* One footer position on every tab: under the list, outside its scroll. */
	.nothere {
		flex: none; margin: 0; padding: var(--space-3) var(--space-5) var(--space-4);
		border-top: 1px solid var(--border-subtle); color: var(--text-tertiary); font-size: var(--text-caption); line-height: 1.4;
	}
	/* Pane notices render below the pane's own header. */
	.pane-col { position: relative; flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: column; }
	.nothing { margin: auto; color: var(--text-tertiary); font-size: var(--text-subhead); }
	/* A phone shows the list or the item, never both. */
	.phone .list-col { width: 100%; border-right: 0; }
	.phone .pane-col { display: none; }
	.phone.phone-item .list-col { display: none; }
	/* Ordinary items start below the app bar; an artifact leaf provides its own header clearance. */
	.phone.phone-item .pane-col { display: flex; margin-top: calc(var(--header-bottom) + var(--status-reading-height, 0px)); }
	.phone.phone-item.phone-artifact .pane-col { margin-top: 0; }
</style>
