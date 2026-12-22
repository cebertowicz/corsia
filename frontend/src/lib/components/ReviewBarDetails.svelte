<script lang="ts">
	import type { Snippet } from 'svelte';

	/**
	 * The text a docked ask's question line collapses and opens (a task's steps). It rises from the bar's top edge over
	 * what is above it, never pushing it, and scrolls inside at about 40% of the screen's height. Open, it and the bar
	 * read as one sheet: it takes the rounded top and the shadow, and the bar's top border stays as the line between
	 * them. The line's button owns the open state and points here with `aria-controls`. `heading` is the line's whole text,
	 * given when the line cuts it, so the open details say in full what the line could not.
	 */
	let { id, label, open, heading, children }: { id: string; label: string; open: boolean; heading?: string; children: Snippet } = $props();
</script>

<div class="rb-dock-details" class:open {id} role="region" aria-label={label}>{#if heading}<p class="rb-details-heading">{heading}</p>{/if}{@render children()}</div>

<style>
	/* Outside the bar's 1px top border, so the line's tap area keeps its full height; level with the bar's own sides. */
	.rb-dock-details {
		position: absolute; left: calc(-1 * var(--hairline)); right: calc(-1 * var(--hairline)); bottom: calc(100% + var(--hairline)); box-sizing: border-box; max-height: 40vh; overflow-y: auto;
		padding: var(--space-3) calc(var(--space-3) + var(--canvas-pad-inline, 0px));
		border: 1px solid var(--border-subtle); border-bottom: 0; border-radius: var(--radius-xl) var(--radius-xl) 0 0;
		background: var(--bg-secondary); box-shadow: var(--glass-elevation-1);
		color: var(--text-primary); font-size: var(--text-subhead);
		/* Closed, the clip covers it from the top down; opening uncovers it upward from the bar. The clip's top and sides
		   leave room for the shadow; its bottom edge cuts the shadow, so none falls on the bar. */
		visibility: hidden; clip-path: inset(100% -40px 0 -40px);
		transition: clip-path calc(var(--dur-standard) * 0.7) var(--ease-snap), visibility 0s linear calc(var(--dur-standard) * 0.7);
	}
	.rb-dock-details.open { visibility: visible; clip-path: inset(-40px -40px 0 -40px); transition: clip-path var(--dur-standard) var(--ease-entrance), visibility 0s; }
	.rb-details-heading { margin: 0 0 var(--space-2); font-weight: var(--fw-semibold); overflow-wrap: anywhere; }
	@media (prefers-reduced-motion: reduce) { .rb-dock-details, .rb-dock-details.open { transition: none; } }
</style>
