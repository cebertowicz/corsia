<script lang="ts">
	import { onMount, tick, untrack } from 'svelte';
	import { get } from 'svelte/store';
	import { fade, fly } from 'svelte/transition';
	import ActivityItemPane from './activity/ActivityItemPane.svelte';
	import ReviewBarShell from './ReviewBarShell.svelte';
	import Button from './ui/Button.svelte';
	import type { ActivityQueueItem } from '$lib/api/activityQueue';
	import { isPickAny, OTHER_OPTION_ID, readDecision, type AttentionQueueItem, type DecisionDetail, type DecisionRead } from '$lib/api/attentionQueue';
	import { closeArtifactTab } from '$lib/stores/artifactWorkspace';
	import { reload, visibleQueue } from '$lib/stores/attentionQueueState.svelte';
	import { recordTabDecisionDraft, tabViewState } from '$lib/stores/tabViewState';
	import { prefersReducedMotion } from '$lib/stores/viewport';
	import { sheetFly } from '$lib/sheetMotion';
	import { decisionOpenRequest, returnDecisionFocus, takeDecisionOpen } from '$lib/decisionLeafFocus';
	import type { DecisionDraft } from './activity/activityItems';

	/**
	 * A decision the person opened from the lane that raised it. It shows the same pane Activity shows, so answering
	 * it here is the same act with the same result. What it shows is what a read of this decision by its id found
	 * (`readDecision`): the decision, that it no longer waits, or that the read failed. The press that opened it has
	 * just made that read and hands it over, so opening reads nothing more. The Needs-you queue never tells the leaf a
	 * decision closed: it leaves out a paused plan's decisions, which stay answerable. Once the answer lands, the leaf
	 * says so in the band's own receipt rather than offering a control that would act on nothing.
	 */
	let { threadId, instanceId, externalId }: {
		threadId: string;
		instanceId: string;
		externalId: string;
	} = $props();

	/** The pane's row, shaped as Activity's view shapes it from the same queue row (`activity_queue_base.shape`). */
	function activityRow(row: AttentionQueueItem): ActivityQueueItem {
		const detail = row.detail as DecisionDetail;
		return {
			key: `${row.renderer}:${row.external_id}`,
			external_id: row.external_id,
			renderer: row.renderer,
			kind: 'decision',
			title: detail.title || 'Untitled',
			raised_at: detail.raised_at ?? null,
			source: detail.source,
			open: null,
			rank: null,
			detail,
		};
	}

	const waiting = (result: DecisionRead) => (result.status === 'live' ? activityRow(result.row) : null);

	/** The queue's row for this decision, if it lists one: what a returning tab shows while its own read runs. */
	function queued(): ActivityQueueItem | null {
		const row = get(visibleQueue).items.find((candidate) => candidate.external_id === externalId);
		return row && row.renderer === 'decision' ? activityRow(row) : null;
	}

	/** Opened by a press on the plan, which hands over its read; without one, the tab came back on its own. */
	const entering = untrack(() => takeDecisionOpen(threadId, externalId));
	let item = $state<ActivityQueueItem | null>(untrack(() => (entering ? waiting(entering.result) : queued())));
	/**
	 * A tab that comes back without a press (the person went to another tab or chat and back) reads its decision
	 * once, and the queue with it so the plan's rows follow: a decision settled meanwhile then says so. What it held
	 * shows while it reads; with nothing held it says it is loading, and a failed read says so rather than calling the
	 * decision gone.
	 */
	let restore = $state<'reading' | 'failed' | null>(entering?.result.status === 'unavailable' ? 'failed' : null);
	async function readOnRestore(): Promise<void> {
		restore = 'reading';
		const [result] = await Promise.all([readDecision(externalId), reload()]);
		take(result);
	}
	/** Shows what a read found. A failed read keeps what the leaf holds, and with nothing held says it failed. */
	function take(result: DecisionRead): void {
		if (result.status === 'unavailable') { restore = item ? null : 'failed'; return; }
		// A choice made while this read ran stays in front of the person; one carried over from an earlier visit does not.
		if (!chosenHere) item = waiting(result);
		restore = null;
	}
	/** Retry gives way to what the read finds, so focus follows it: the loading line, then the decision or its line. */
	async function retry(): Promise<void> {
		const read = readOnRestore();
		await focusHeading();
		await read;
		await focusHeading();
	}
	/** The tab this instance serves, read once: an answer can land after the person moved on, when the props are another's. */
	const [lane, tab] = untrack(() => [threadId, instanceId]);
	/** The unsent choice is kept for the tab, so it outlasts this instance: another tab or chat in front, then back. */
	let draft = $state<DecisionDraft | undefined>(tabViewState(lane, tab)?.decisionDraft);
	let chosenHere = false;
	function keepDraft(value: DecisionDraft | undefined): void {
		draft = value;
		recordTabDecisionDraft(lane, tab, value);
	}
	/** A final refusal let the item go without settling it: the pane keeps showing it, with the server's reason. */
	let kept = $state(false);
	/** What the answer that landed here chose, for the receipt. */
	let answered = $state<DecisionDraft | null>(null);
	let closeButton = $state<HTMLButtonElement>();
	let leaf = $state<HTMLElement>();

	const receiptLine = $derived.by(() => {
		const decision = item?.detail as DecisionDetail | undefined;
		if (!answered || !decision) return 'Answered.';
		const chosen = isPickAny(decision) ? answered.picked : answered.selected ? [answered.selected] : [];
		const labels = chosen
			.filter((id) => id !== OTHER_OPTION_ID)
			.map((id) => decision.options.find((option) => option.id === id)?.label)
			.filter((label): label is string => !!label);
		if (labels.length) return `Answered: ${labels.join(', ')}.`;
		return answered.other.trim() ? 'Answered with your own reply.' : 'Answered.';
	});

	/** Opened by a press on the plan: the leaf enters as a sheet does, and its heading takes focus. */
	function enter(node: Element) {
		if (!entering) return { duration: 0 };
		return get(prefersReducedMotion) ? fade(node, { duration: tightMs }) : fly(node, sheetFly(false));
	}
	let tightMs = 120;
	onMount(() => {
		tightMs = Number.parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--dur-tight')) || 120;
		if (entering) void focusHeading();
		else void readOnRestore();
	});

	// A press on the plan for this decision while its tab is already open moves focus to it. The leaf shows that
	// press's read too, unless the decision was settled here: an answer's receipt, or a refusal's reason, stays.
	$effect(() => {
		if (!$decisionOpenRequest) return;
		untrack(() => {
			const opened = takeDecisionOpen(threadId, externalId);
			if (!opened) return;
			if (!answered && !kept) take(opened.result);
			void focusHeading();
		});
	});

	async function focusHeading(): Promise<void> {
		await tick();
		const target = leaf?.querySelector<HTMLElement>('h1') ?? leaf?.querySelector<HTMLElement>('[data-decision-state]');
		if (!target) return;
		target.tabIndex = -1;
		target.focus({ preventScroll: true });
	}

	/** Re-read after an act. An item that left the queue was settled, so the leaf stops offering to settle it. */
	async function acted(): Promise<void> {
		// The plan pane's rows read this same queue, so this re-read also takes the row off the plan.
		await reload();
		if (answered) {
			// The receipt replaced the ask: its Close tab is the next thing to do.
			await tick();
			closeButton?.focus();
			return;
		}
		// A read that failed, or a final refusal, keeps what the pane has; its own line reports why.
		if (kept) return;
		const result = await readDecision(externalId);
		if (result.status !== 'unavailable') item = waiting(result);
	}

	async function close(): Promise<void> {
		// Read before closing: once the tab is gone, the pane that passed these props has nothing left to pass.
		const decision = externalId;
		closeArtifactTab(lane, tab);
		await tick();
		returnDecisionFocus(lane, decision);
	}
</script>

<div class="decision-leaf" bind:this={leaf} in:enter|global>
	{#if answered && item}
		<!-- The band's own receipt, as the ask's Answer leaves it behind. -->
		<div class="receipt">
			<ReviewBarShell view="receipt" askLabel="Decision" receipt={{ icon: 'check', label: 'Decision answered', segments: [receiptLine] }}>
				{#snippet actions()}{/snippet}
			</ReviewBarShell>
			<Button size="sm" variant="secondary" bind:el={closeButton} onclick={() => void close()}>Close tab</Button>
		</div>
	{:else if restore === 'reading' && !item}
		<p class="state" aria-live="polite" data-decision-state>Loading…</p>
	{:else if restore === 'failed'}
		<div class="state" role="alert">
			<p data-decision-state>This decision couldn’t load. Try again.</p>
			<Button size="sm" variant="secondary" onclick={() => void retry()}>Retry</Button>
		</div>
	{:else if !item}
		<div class="state">
			<p data-decision-state>This decision no longer needs you.</p>
			<Button size="sm" variant="secondary" onclick={() => void close()}>Close tab</Button>
		</div>
	{:else}
		<!-- A decision's own chat is this lane, already open beside it, and no control on a decision's pane opens a
		     thread, so `onOpenChat` has nothing here to do. -->
		<ActivityItemPane
			{item}
			workspaceKey={`decision:${threadId}:${instanceId}`}
			{draft}
			surface="lane"
			onDraft={(value) => { chosenHere = true; keepDraft(value); }}
			onClearDraft={() => { answered = draft ?? { selected: null, picked: [], other: '' }; keepDraft(undefined); }}
			onActed={() => acted()}
			onKeep={() => { kept = true; }}
			onOpenChat={() => {}}
		/>
	{/if}
</div>

<style>
	.decision-leaf { height: 100%; min-height: 0; }
	/* Focus lands here when the decision opens; from the keyboard it shows where the person now is. */
	.decision-leaf :global(h1:focus-visible), .decision-leaf :global([data-decision-state]:focus-visible) {
		outline: 2px solid var(--accent); outline-offset: 2px; border-radius: var(--radius-xs);
	}
	.state {
		/* Fills the leaf body it sits in, so a short message centers rather than sitting at its top. */
		display: flex; min-height: 100%; flex-direction: column; align-items: center; justify-content: center;
		gap: var(--space-2); margin: 0; color: var(--text-secondary);
		font-size: var(--text-footnote); line-height: var(--lh-normal); text-align: center;
	}
	.state p { margin: 0; }
	.receipt { display: flex; flex-direction: column; align-items: flex-start; gap: var(--space-3); padding: var(--space-2) var(--space-5) var(--space-5); }
</style>
