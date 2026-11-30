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
			<HostAccessPendingRequestDrawer
				lease={approval} stale={false} deciding={sending}
				rejectDisabled={sending || settled || offline || !casReady(approval)}
				approveDisabled={sending || settled || offline}
				notice={failure ?? (offline ? 'Answering is paused until this reconnects.' : null)}
				onApprove={(_event, choice) => void press('approve', 'approve this request', () => decideFillPress(approval, 'approve', choice))}
				onReject={() => void press('reject', 'reject this request', () => decideFillPress(approval, 'reject'))}
				onRetry={() => void onActed()}
			/>
		{/if}
	{/snippet}
</ActivityKindPanel>
