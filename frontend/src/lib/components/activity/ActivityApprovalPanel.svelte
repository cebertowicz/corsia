<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { ActivityQueueItem } from '$lib/api/activityQueue';
	import HostAccessPendingRequestDrawer from '$lib/components/HostAccessPendingRequestDrawer.svelte';
	import { casReady } from '$lib/hostAccess/leaseFormat';
	import ActivityKindPanel from './ActivityKindPanel.svelte';
	import { approvalOf } from './activityItems';
	import { decideFillPress, type PressAction, type Pressed } from './activityPress';

	/**
	 * An agent's saved-login or saved-item fill waiting on the person: the chat's own approval panel (the same sheet,
	 * words and Approve and Reject calls). The pane owns the press (its outcome, failure and re-read); this only asks for it.
	 */
	let { item, press, sending, settled, offline, failure, onActed, notice }: {
		item: ActivityQueueItem;
		press: (action: PressAction, verb: string, run: () => Promise<Pressed>) => Promise<void>;
		sending: boolean;
		settled: boolean;
		offline: boolean;
		failure?: string;
		onActed: () => Promise<void> | void;
		notice?: Snippet;
	} = $props();

	const approval = $derived(approvalOf(item));
</script>

<ActivityKindPanel {notice} label="Approval">
	{#snippet body()}
		{#if approval}
			<div class="in-pane">
				<HostAccessPendingRequestDrawer
					lease={approval} stale={false} deciding={sending}
					rejectDisabled={sending || settled || offline || !casReady(approval)}
					approveDisabled={sending || settled || offline}
					notice={failure ?? (offline ? 'Answering is paused until this reconnects.' : null)}
					onApprove={(_event, choice) => void press('approve', 'approve this request', () => decideFillPress(approval, 'approve', choice))}
					onReject={() => void press('reject', 'reject this request', () => decideFillPress(approval, 'reject'))}
					onRetry={() => void onActed()}
				/>
			</div>
		{/if}
	{/snippet}
</ActivityKindPanel>

<style>
	/* The sheet's head and footer are filled bands in the chat's drawer. In a pane they sit on the pane's own surface,
	   as the Decision pane beside it does: the same opaque colour so scrolled text still ends at the hairline, no band. */
	.in-pane :global(.decision-head),
	.in-pane :global(.decision-actions) { background: var(--bg-primary); }
</style>
