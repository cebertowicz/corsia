<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import { on } from '$lib/ws/events';
	import { Button } from '$lib/components/ui';
	import ErrorReference from '$lib/components/ui/ErrorReference.svelte';
	import { ActivityQueueError, type ActivityQueueItem } from '$lib/api/activityQueue';
	import { fetchActivityItem } from '$lib/api/activityRead';
	import ActivityItemPane from './ActivityItemPane.svelte';
	import ActivityKindPanel from './ActivityKindPanel.svelte';
	import { answeredDraft, KIND_LABEL } from './activityItems';

	/** A closed task or decision whose comments have an answer to read, in the pane it was open in, with nothing to act on it with. */
	let { item, workspaceKey, phone, onScreen, stale, onRead, onOpenChat }: {
		/** The item's Activity key. */
		item: string;
		workspaceKey: string;
		phone: boolean;
		onScreen: boolean;
		stale: boolean;
		onRead: () => Promise<void> | void;
		onOpenChat: (threadId: string) => void;
	} = $props();

	const key = untrack(() => item);
	const kind = key.startsWith('decision:') ? 'decision' : 'task';
	let found = $state.raw<ActivityQueueItem | 'reading' | 'gone' | 'failed'>('reading');
	let reference = $state<string>();
	async function read() {
		found = 'reading';
		try { found = (await fetchActivityItem(key)) ?? 'gone'; } catch (error) {
			reference = error instanceof ActivityQueueError ? error.reference : undefined;
			found = 'failed';
		}
	}
	onMount(() => {
		void read();
		return on('connected', () => { if (found === 'failed') void read(); });
	});
</script>

{#if found === 'reading'}
	<div aria-busy="true"></div>
{:else if typeof found === 'string'}
	<ActivityKindPanel label={KIND_LABEL[kind]}>
		{#snippet body()}
			{#if found === 'gone'}<p class="line" role="status">This {kind} is no longer available.</p>
			{:else}<div class="line" role="alert">This {kind} couldn’t load. Try again.<ErrorReference {reference} /></div><Button size="sm" variant="secondary" onclick={() => void read()}>Retry</Button>{/if}
		{/snippet}
	</ActivityKindPanel>
{:else}
	<ActivityItemPane item={found} closed noLonger {workspaceKey} {phone} {onScreen} {stale} draft={answeredDraft(found)} onDraft={() => {}} onClearDraft={() => {}} onActed={() => {}} onKeep={() => {}} {onRead} {onOpenChat} />
{/if}

<style>
	.line { margin: 0 0 var(--space-3); color: var(--text-secondary); font-size: var(--text-body); line-height: var(--lh-relaxed); }
	:global(.activity.phone) .line { font-size: var(--text-input); }
</style>
