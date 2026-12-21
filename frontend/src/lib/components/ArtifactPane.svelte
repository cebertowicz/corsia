<script lang="ts">
	import PaneBrowseButton from './PaneBrowseButton.svelte';
	import { onDestroy, onMount } from 'svelte';
	import { afterFirstPage } from '$lib/chatFirstPage';
	import { supersedingRead } from '$lib/messagePager';
	import { get } from 'svelte/store';
	import { token } from '$lib/stores/auth';
	import { on } from '$lib/ws/events';
	import { Button } from '$lib/components/ui';
	import { reconcileArtifactsApply, fetchArtifactPane } from '$lib/api/docs';
	import type { ArtifactNode, PaneData } from '$lib/api/artifactPane';
	import { removeArtifactWithUndo } from '$lib/artifactPaneRemoval';
	import { togglePin } from '$lib/artifactPanePin';
	import { keepArtifact } from '$lib/artifactPaneKeep';
	import { toasts } from '$lib/stores/toast';
	import { openPlanBrowser } from '$lib/planLeafReturn';
	import ArtifactRow from './ArtifactRow.svelte';
	import ArtifactWorktreeGroup from './ArtifactWorktreeGroup.svelte';
	import { failThreadOpen, markArtifactsLoaded, registerArtifactsPane } from '$lib/openTimingRuntime';

	let { threadId = null, demo = null, onBrowseDocuments }: {
		threadId?: string | null;
		demo?: PaneData | null;
		onBrowseDocuments?: (threadId: string) => void;
	} = $props();

	let data = $state<PaneData | null>(null);
	let loaded = $state(false);
	let fetchError = $state(false);
	let expandedGroups = $state<Record<string, boolean>>({});
	let pendingDisplay = $state<Record<string, boolean>>({});
	let retrying = $state(false);
	let retryingLoad = $state(false);
	let paneGeneration = 0;
	// The chat whose rows `data` holds. The pane stays mounted across chat switches.
	let rowsFor: string | null = null;

	// The pane has at most one read of its list in flight. A turn ending, a comment changing on a
	// shown document or a file-change frame joins it: while it runs they only mark one more read
	// due. A chat switch, a reconnect or Retry cancels the running read and starts a new one, so
	// none waits behind a slow or hung read and none runs beside it. paneGeneration alone decides
	// whether a response is shown; the slot decides whether to send.
	const slot = { threadId: null as string | null, running: null as Promise<void> | null, again: false };
	const reads = supersedingRead();
	onDestroy(reads.abort);

	// `afterChat`: wait for the chat's first page first. Retry, an explicit ask, reads at once.
	function load(afterChat = true): Promise<void> {
		paneGeneration++;
		slot.threadId = threadId;
		slot.again = false;
		const signal = reads.start();
		const read: Promise<void> = (async () => {
			try {
				await loadPane(signal, afterChat);
			} finally {
				if (slot.running === read && slot.threadId === threadId) {
					slot.running = null;
					if (slot.again) void load();
				}
			}
		})();
		slot.running = read;
		return read;
	}

	function loadForFrame() {
		if (slot.running && slot.threadId === threadId) slot.again = true;
		else void load();
	}

	async function loadPane(signal: AbortSignal, afterChat: boolean) {
		const requestGeneration = paneGeneration;
		if (demo) return;
		const sid = threadId;
		const tok = get(token);
		if (!sid || !tok) {
			data = null;
			rowsFor = null;
			loaded = true;
			return;
		}
		// Another chat's files never stay on screen, or take Hide and Pin, while this chat's are read.
		if (rowsFor !== sid) {
			rowsFor = sid;
			data = null;
			fetchError = false;
			loaded = false;
		}
		// The chat's messages go first; the list asks once their first page has settled.
		if (afterChat) {
			await afterFirstPage(sid);
			if (requestGeneration !== paneGeneration || signal.aborted) return;
		}
		try {
			const next = await fetchArtifactPane(sid, signal);
			if (requestGeneration !== paneGeneration) return;
			data = next;
			fetchError = false;
			// The thread's artifact list is resolved (possibly empty) — one half of "usable".
			markArtifactsLoaded(sid);
		} catch {
			if (requestGeneration !== paneGeneration || signal.aborted) return;
			// Do NOT clear `data` - a failed refresh must never silently
			// downgrade a populated pane into the "nothing here yet" empty state.
			fetchError = true;
			failThreadOpen(sid);
		}
		if (requestGeneration === paneGeneration) loaded = true;
	}

	$effect(() => {
		if (demo) {
			data = demo;
			loaded = true;
			return;
		}
		threadId;
		load();
	});

	// Whether a pane is on screen is what decides if a thread open waits for its
	// artifact list at all (#2280), so this pane reports its own life to the
	// timing runtime — and stops doing so when it moves to another thread.
	$effect(() => {
		if (demo || !threadId) return;
		return registerArtifactsPane(threadId);
	});

	onMount(() => {
		if (demo) return;
		const mine = (d: any) => !threadId || d?.thread_id === threadId;
		const artifactMine = (d: any) => !threadId || d?.affected_thread_ids?.includes(threadId);
		// A comment change can set or clear a row's reply marker; it reaches the pane only as this frame.
		const shown = (d: any) => !!data?.nodes.some((n) =>
			n.kind === 'artifact' ? n.id === d?.artifact_id : n.children.some((c) => c.id === d?.artifact_id));
		const offs = [
			on('connected', () => load()),
			on('artifacts_changed', (d) => artifactMine(d) && loadForFrame()),
			on('doc_comment_changed', (d) => shown(d) && loadForFrame()),
			on('turn_complete', (d) => mine(d) && loadForFrame()),
		];
		return () => offs.forEach((off) => off && off());
	});

	const hasContent = $derived(
		!!data && (data.nodes.length > 0 || data.needs_attention.length > 0)
	);
	const isEmpty = $derived(!!data && !hasContent);
	// A failed refresh with nothing already on screen is its own state: never
	// render "no artifacts yet" for what is actually an unanswered request.
	const showFetchError = $derived(fetchError && !hasContent);

	// Cross-reference a needs_attention artifact_id against currently-fetched
	// nodes for a display name — the DTO itself carries id + reason only.
	const artifactNames = $derived.by(() => {
		const map = new Map<string, string>();
		if (!data) return map;
		for (const n of data.nodes) {
			if (n.kind === 'artifact') map.set(n.id, n.name);
			else for (const c of n.children) map.set(c.id, c.name);
		}
		// Settled and quiet registrations are intentionally absent from this map.
		return map;
	});
	function attentionName(artifactId: string): string {
		return artifactNames.get(artifactId) ?? 'Artifact';
	}

	function isGroupExpanded(key: string): boolean {
		return expandedGroups[key] ?? false;
	}
	function toggleGroup(key: string) {
		expandedGroups[key] = !isGroupExpanded(key);
	}

	// Rows and groups can be hidden from this live-work projection.
	function hideRow(artifactId: string) {
		void removeRow(artifactId);
	}

	async function removeRow(artifactId: string) {
		if (!threadId || pendingDisplay[artifactId]) return;
		pendingDisplay[artifactId] = true;
		try {
			await removeArtifactWithUndo(artifactId, threadId, load);
		} finally {
			delete pendingDisplay[artifactId];
		}
	}

	// Pinning keeps a row after its originating plan task settles, and floats it
	// to the top. Shares the pending map with removal so a row takes one
	// in-flight mutation at a time.
	function pinRow(artifactId: string, pinned: boolean) {
		void setRowPinned(artifactId, pinned);
	}

	async function setRowPinned(artifactId: string, pinned: boolean) {
		if (!threadId || pendingDisplay[artifactId]) return;
		pendingDisplay[artifactId] = true;
		try {
			await togglePin(artifactId, threadId, pinned, load);
		} finally {
			delete pendingDisplay[artifactId];
		}
	}

	// Keep restarts how long a file lasts, on the same in-flight map as Pin and
	// Remove so a row still takes one mutation at a time. It shows nothing
	// itself: the re-read always runs, and the row's own leave date is the feedback.
	function keepRow(artifactId: string) {
		void setRowKept(artifactId);
	}

	async function setRowKept(artifactId: string) {
		if (!threadId || pendingDisplay[artifactId]) return;
		pendingDisplay[artifactId] = true;
		try {
			await keepArtifact(artifactId, threadId, load);
		} finally {
			delete pendingDisplay[artifactId];
		}
	}

	async function retryReconcile() {
		if (!threadId || retrying) return;
		retrying = true;
		try {
			await reconcileArtifactsApply(threadId);
			await load(false);
			revealRemainingFailures();
		} catch (e) {
			toasts.show('Retry failed — try again', 'error');
		} finally {
			retrying = false;
		}
	}

	// After the user explicitly retries, open any group still holding a failed
	// child so the aggregate dot leads somewhere. Only on that explicit action —
	// groups stay collapsed on an ordinary refresh.
	function revealRemainingFailures() {
		if (!data) return;
		for (const n of data.nodes) {
			if (n.kind === 'worktree-group' && n.attention) expandedGroups[n.key] = true;
		}
	}

	async function retryLoad() {
		if (retryingLoad) return;
		retryingLoad = true;
		try {
			await load(false);
		} finally {
			retryingLoad = false;
		}
	}
</script>

{#if !loaded}
	<div class="muted">Loading…</div>
{:else if showFetchError}
	<div class="pane-error" role="status">
		<span>Couldn’t load this chat’s files.</span>
		<Button variant="secondary" size="sm" loading={retryingLoad} disabled={retryingLoad} onclick={retryLoad}>
			Retry
		</Button>
	</div>
{:else if !data || isEmpty}
	<div class="muted">Files you create, upload, or open in this chat show up here.</div>
{:else}
	{#if fetchError}
		<div class="stale-notice" role="status">
			Couldn’t refresh — showing the last loaded files.
			<button type="button" class="inline-retry" disabled={retryingLoad} onclick={retryLoad}>Retry</button>
		</div>
	{/if}

	{#if data.needs_attention.length}
		<div class="lane-cap needs-attention">Needs attention</div>
		{#each data.needs_attention as item (item.artifact_id)}
			<div class="attn-row">
				<span class="name" title={attentionName(item.artifact_id)}>{attentionName(item.artifact_id)}</span>
				<span class="attn-reason">{item.reason}</span>
			</div>
		{/each}
		{#if data.needs_attention.some((i) => i.retryable)}
			<div class="retry-wrap">
				<Button variant="secondary" size="sm" loading={retrying} disabled={retrying} onclick={retryReconcile}>
					Retry
				</Button>
			</div>
		{/if}
	{/if}

	{#each data.nodes as n (n.kind === 'artifact' ? n.id : n.key)}
		{#if n.kind === 'artifact'}
			<ArtifactRow item={n} {threadId} pending={!!pendingDisplay[n.id]} onHide={hideRow} onPin={pinRow} onKeep={keepRow} />
		{:else}
			<ArtifactWorktreeGroup
				group={n}
				expanded={isGroupExpanded(n.key)}
				onToggle={toggleGroup}
				{threadId}
				{pendingDisplay}
				onHide={hideRow}
				onPin={pinRow}
				onKeep={keepRow}
			/>
		{/if}
	{/each}

{/if}

{#if threadId}
<div class="pane-links">
{#if onBrowseDocuments}
	<PaneBrowseButton kind="documents" onclick={() => onBrowseDocuments(threadId)} />
{/if}
	<PaneBrowseButton kind="browser" onclick={() => openPlanBrowser(threadId, threadId)} />
</div>
{/if}

<style>
	.muted { padding: 10px 14px; font-size: var(--text-subhead, 13px); color: var(--text-tertiary); line-height: 1.5; }

	.lane-cap {
		padding: 8px 8px 3px; font-size: var(--text-footnote); font-weight: 600;
		color: var(--text-tertiary);
	}
	.lane-cap.needs-attention { color: var(--amber-text); }

	/* A failed fetch, distinct from a genuinely empty pane. */
	.pane-error {
		display: flex; flex-direction: column; align-items: flex-start; gap: 8px;
		padding: 10px 14px; font-size: var(--text-subhead); line-height: 1.5;
		color: var(--text-secondary);
	}
	.stale-notice {
		display: flex; align-items: baseline; gap: 6px; flex-wrap: wrap;
		padding: 6px 10px; margin: 2px 0; border-radius: var(--radius-sm);
		background: color-mix(in srgb, var(--amber) 10%, transparent);
		font-size: var(--text-footnote); color: var(--amber);
	}
	.inline-retry {
		background: none; border: 0; padding: 0; font: inherit; color: inherit;
		text-decoration: underline; cursor: pointer;
	}
	.inline-retry:disabled { opacity: 0.6; cursor: default; }

	.name { font-weight: 500; color: var(--text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }

	.attn-row {
		display: flex; align-items: baseline; gap: 8px; padding: 5px 8px;
		font-size: var(--text-subhead);
	}
	.attn-row .name { flex-shrink: 0; max-width: 45%; }
	.attn-reason { color: var(--text-tertiary); font-size: var(--text-footnote); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
	.retry-wrap { margin: 2px 8px 6px; }
	.pane-links { margin-top: var(--space-3); }
</style>
