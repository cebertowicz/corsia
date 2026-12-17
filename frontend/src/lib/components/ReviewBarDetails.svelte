<script lang="ts">
	import type { Snippet } from 'svelte';

	/**
	 * The text a docked ask's question line collapses and opens (a task's steps). It rises from the bar's top edge over
	 * what is above it, never pushing it, and scrolls inside at about 40% of the screen's height. The line's button
	 * owns the open state and points here with `aria-controls`.
	 */
	let { id, label, open, children }: { id: string; label: string; open: boolean; children: Snippet } = $props();
</script>

<div class="rb-dock-details" {id} role="region" aria-label={label} hidden={!open}>{@render children()}</div>

<style>
	.rb-dock-details {
		position: absolute; left: 0; right: 0; bottom: 100%; box-sizing: border-box; max-height: 40vh; overflow-y: auto;
		padding: var(--space-3) calc(var(--space-3) + var(--canvas-pad-inline, 0px));
		border: 1px solid var(--border-subtle); border-bottom: 0; background: var(--bg-secondary);
		color: var(--text-primary); font-size: var(--text-subhead);
	}
</style>
