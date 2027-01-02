<script module lang="ts">
	/** Rows that grow and shrink as Later opens and closes; past these they come and go still (a known limit). */
	export const LATER_MOVING = 12;
</script>

<!--
	Later, under Today in Your tasks: its row (the plan's Later face and Show/Collapse control) and, once opened, its
	rows in place, drawn by the list's own row snippet. It starts closed every time it mounts, with no setting.
-->
<script lang="ts">
	import { tick, type Snippet } from 'svelte';
	import type { ActivityQueueItem } from '$lib/api/activityQueue';
	import PlanGroupFace from '$lib/components/plans/PlanGroupFace.svelte';
	import PlanLevelToggle from '$lib/components/plans/PlanLevelToggle.svelte';
	import { blockSlot } from '$lib/slotMotion';

	let { rows, motion = $bindable(false), controls, row }: {
		rows: readonly ActivityQueueItem[];
		/** Motion plays only for what the person does, never for the first draw. */
		motion?: boolean;
		/** The rows' element ids, for `aria-controls`. */
		controls: string;
		/** Draws one Later row; `grown` runs once a moving row has finished growing. */
		row: Snippet<[item: ActivityQueueItem, index: number, grown: () => void]>;
	} = $props();

	let open = $state(false);
	/**
	 * Opening Later grows its first screenful of rows; the rest are added, still, once those have grown, so they never sit
	 * on screen while the rows above them open. Closing removes the rest at once, while they are still below the first
	 * rows, then shrinks those; left mounted, they would ride up as the rows above close. A long pile (hundreds of asks) would
	 * otherwise start one height animation per row in a single frame, and the open drops frames.
	 */
	let shown = $state(LATER_MOVING);
	const drawn = $derived(rows.slice(0, shown));
	/** Drop the still rows first, in their own update: inside a closing group they would stay until the moving rows finish. */
	async function collapse() {
		motion = true;
		shown = LATER_MOVING;
		await tick();
		open = false;
	}
</script>

<li class="later-group" in:blockSlot|global={{ off: !motion }} out:blockSlot|global={{ off: !motion }}>
	<div class="group-line">
		<span class="row-body"><PlanGroupFace /></span>
		<PlanLevelToggle
			single shown={open ? rows.length : 0} total={rows.length} page={rows.length} noun="later items" {controls}
			onShow={() => { motion = true; shown = LATER_MOVING; open = true; }}
			onCollapse={collapse}
		/>
	</div>
</li>
{#if open}
	{#each drawn as item, index (item.key)}
		{@render row(item, index, () => (shown = Infinity))}
	{/each}
{/if}

<style>
	.later-group { position: relative; padding: 0; }
	/* The plan's group-row pitch (PlanTree's .group-line), in tokens. */
	.group-line {
		display: flex; flex-wrap: nowrap; align-items: center; gap: var(--space-2);
		min-height: calc(var(--space-7) + var(--space-1) + var(--space-px-2));
		padding: calc(var(--space-1) + var(--space-px-2)) var(--edge); border-radius: var(--radius-xs);
	}
	.row-body { display: flex; flex: 1 1 0; min-width: 0; align-items: center; gap: var(--space-2); }
	/* The Later row is a 44 px phone touch target, like the list's tabs and by-line. */
	:global(.activity.phone) .group-line { min-height: var(--touch-target); }
</style>
