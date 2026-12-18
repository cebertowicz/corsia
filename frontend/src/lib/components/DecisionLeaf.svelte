<script lang="ts">
	import { onMount } from 'svelte';
	import ActivityItemPane from './activity/ActivityItemPane.svelte';
	import ReviewBarShell from './ReviewBarShell.svelte';
	import Button from './ui/Button.svelte';
	import { fetchActivityQueue, type ActivityQueueItem } from '$lib/api/activityQueue';
	import { uiScope } from '$lib/stores/uiScope';
	import { closeArtifactTab } from '$lib/stores/artifactWorkspace';
	import { reload } from '$lib/stores/attentionQueueState.svelte';
	import type { DecisionDraft } from './activity/activityItems';

	/**
	 * A decision the person opened from the lane that raised it, read from the queue Activity reads. It shows the same
	 * pane Activity shows, so answering it here is the same act with the same result. Once the answer lands the item
	 * leaves the queue, and the leaf says so in the band's own receipt rather than offering a control that would act
	 * on nothing.
	 */
	let { threadId, instanceId, externalId }: {
		threadId: string;
		instanceId: string;
		externalId: string;
	} = $props();

	let status = $state<'loading' | 'ready' | 'answered' | 'closed' | 'failed'>('loading');
	let item = $state<ActivityQueueItem | null>(null);
	/** The leaf's own draft, never the tab's: closing the tab drops an unanswered choice with it. */
	let draft = $state<DecisionDraft | undefined>(undefined);
	/** A final refusal let the item go without settling it: the pane keeps showing it, with the server's reason. */
	let kept = $state(false);

	/**
	 * The workspace this leaf names to the pane it renders. Activity's item pane replaces the tabs of whatever
	 * workspace it is given when the item it shows opens no document, so a decision leaf never names the lane's own:
	 * that would close the tabs the person already had open there. This key belongs to the leaf alone, holds no tabs,
	 * and is never persisted.
	 */
	const paneWorkspace = $derived(`decision:${threadId}:${instanceId}`);

	/** Activity's own scope: the same project Activity reads, never a wider one. */
	async function read(): Promise<ActivityQueueItem | null> {
		const queue = await fetchActivityQueue($uiScope?.id ?? null);
		return queue.items.find((row) => row.external_id === externalId) ?? null;
	}

	async function load(): Promise<void> {
		try {
			const found = await read();
			item = found;
			status = found ? 'ready' : 'closed';
		} catch {
			status = 'failed';
		}
	}

	onMount(() => {
		void load();
	});

	/** Re-read after an act. An item that left the queue was settled, so the leaf stops offering to settle it. */
	async function acted(): Promise<void> {
		// The plan pane's rows read that same queue, so answering here takes the row off the plan too.
		void reload();
		try {
			const found = await read();
			item = found;
			if (!found && !kept) status = 'answered';
		} catch {
			// The pane keeps what it has, and its own line reports the failure.
		}
	}

	function close(): void {
		closeArtifactTab(threadId, instanceId);
	}
</script>

{#if status === 'loading'}
	<p class="state" aria-live="polite">Loading…</p>
{:else if status === 'failed'}
	<!-- A read that never reached the server says so: it is not a decision that closed. -->
	<div class="state" role="alert">
		<p>This decision couldn’t load. Try again.</p>
		<Button size="sm" variant="secondary" onclick={() => { status = 'loading'; void load(); }}>Retry</Button>
	</div>
{:else if status === 'answered'}
	<!-- The band's own receipt, as the ask's Answer leaves it behind. -->
	<div class="receipt">
		<ReviewBarShell view="receipt" askLabel="Decision" receipt={{ icon: 'check', label: 'Decision answered', segments: ['Answered.'] }}>
			{#snippet actions()}{/snippet}
		</ReviewBarShell>
		<Button size="sm" variant="secondary" onclick={close}>Close tab</Button>
	</div>
{:else if status === 'closed' || !item}
	<div class="state">
		<p>This decision is closed.</p>
		<Button size="sm" variant="secondary" onclick={close}>Close tab</Button>
	</div>
{:else if item}
	<!-- A decision's own chat is this lane, already open beside it, and no control on a decision's pane opens a
	     thread, so `onOpenChat` has nothing here to do. -->
	<ActivityItemPane
		{item}
		workspaceKey={paneWorkspace}
		{draft}
		onDraft={(value) => { draft = value; }}
		onClearDraft={() => { draft = undefined; }}
		onActed={() => acted()}
		onKeep={() => { kept = true; }}
		onOpenChat={() => {}}
	/>
{/if}

<style>
	.state {
		/* Fills the leaf body it sits in, so a short message centers rather than sitting at its top. */
		display: flex; min-height: 100%; flex-direction: column; align-items: center; justify-content: center;
		gap: var(--space-2); margin: 0; color: var(--text-secondary);
		font-size: var(--text-footnote); line-height: var(--lh-normal); text-align: center;
	}
	.state p { margin: 0; }
	.receipt { display: flex; flex-direction: column; align-items: flex-start; gap: var(--space-3); }
</style>