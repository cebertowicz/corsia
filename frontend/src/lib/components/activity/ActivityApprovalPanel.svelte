<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { ActivityQueueItem } from '$lib/api/activityQueue';
	import HostAccessPendingRequestDrawer from '$lib/components/HostAccessPendingRequestDrawer.svelte';
	import type { HostAccessFill } from '$lib/api/hostAccess';
	import { casReady } from '$lib/hostAccess/leaseFormat';
	import ActivityKindPanel from './ActivityKindPanel.svelte';
	import { approvalOf, titleBreaks } from './activityItems';
	import { decideFillPress, type PressAction, type Pressed } from './activityPress';

	/**
	 * An agent's saved-login or saved-item fill waiting on the person: the chat's own approval panel (the same sheet,
	 * words and Approve and Reject calls). The pane owns the press (its outcome, failure and re-read); this only asks for it.
	 */
	let { item, press, sending, settled, offline, failure, notice, noLonger = false }: {
		item: ActivityQueueItem;
		press: (action: PressAction, verb: string, run: () => Promise<Pressed>) => Promise<void>;
		sending: boolean;
		settled: boolean;
		offline: boolean;
		failure?: string;
		notice?: Snippet;
		/** The server let the ask go: the pane says so (in the notice) and names the ask, with nothing to press. */
		noLonger?: boolean;
	} = $props();

	const approval = $derived(approvalOf(item));
</script>

<ActivityKindPanel {notice} label="Approval" pinned>
	{#snippet body()}
		{#if noLonger}
			<h1 class="dh" tabindex="-1">{#each titleBreaks(item.title) as part, at (at)}{#if at}<wbr />{/if}{part}{/each}</h1>
			<p class="dctx">{item.source.thread_label}</p>
		{:else if approval}
			<div class="in-pane">
				<HostAccessPendingRequestDrawer
					lease={approval} deciding={sending}
					rejectDisabled={sending || settled || offline || !casReady(approval)}
					approveDisabled={sending || settled || offline}
					notice={failure ?? (offline ? 'Approving and rejecting are paused until this reconnects.' : null)}
					onApprove={(_event, choice, seen) => void press('approve', 'approve this request', () => decideFillPress(seen as HostAccessFill, 'approve', choice))}
					onReject={(_event, seen) => void press('reject', 'reject this request', () => decideFillPress(seen as HostAccessFill, 'reject'))}
					inPane
				/>
			</div>
		{/if}
	{/snippet}
</ActivityKindPanel>

<style>
	/* The ended ask's heading and agent line are the Decision and Task panes' (ActivityItemPane .dh and .dctx). */
	.dh { margin: 0 0 var(--space-3); font-size: var(--text-title3); line-height: 1.35; color: var(--text-primary); overflow-wrap: break-word; }
	.dh:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; border-radius: var(--radius-xs); }
	.dctx { margin: 0 0 var(--space-3); color: var(--text-secondary); font-size: var(--text-body); line-height: var(--lh-relaxed); }
	:global(.activity.phone) .dctx { font-size: var(--text-input); }
	/* The sheet in a pane, as the Decision pane beside it is drawn: the head and footer sit on the pane's own surface
	   (still opaque, so scrolled text ends at the edge) with no hairline or band, Reject and Approve are pinned to the
	   pane's bottom edge (the same 8px as the Decision pane's Answer row), and with no Done the status ends at the content's right edge. The chat's drawer keeps its own. */
	.in-pane { flex: 1; display: flex; flex-direction: column; min-height: 0; }
	.in-pane :global(.pending-drawer) { flex: 1; }
	.in-pane :global(.decision-body) { flex: 1; align-content: start; }
	.in-pane :global(.decision-head),
	.in-pane :global(.decision-actions) { background: var(--bg-primary); border: 0; }
	.in-pane :global(.decision-actions) { padding-bottom: max(var(--space-2), env(safe-area-inset-bottom, 0px)); }
	.in-pane :global(.decision-head) {
		grid-template-columns: minmax(0, 1fr) auto;
		grid-template-areas: 'label label' 'title status';
	}
</style>
