<script lang="ts">
	import type { Snippet } from 'svelte';

	/**
	 * The pane for an item that is not a document (a decision, a task with no document, or a held message):
	 * the same frame as the document pane, its one tab as the first row and its control docked at the bottom edge,
	 * where the document's review bar sits.
	 */
	let { label, body, band, notice, pinned = false }: {
		label: string;
		/** The body's own last row (an action row) sits at the pane's bottom edge, not under the content. */
		pinned?: boolean;
		body: Snippet;
		/** The docked control (a ReviewBarShell in docked mode), placed against the canvas's bottom edge. */
		band?: Snippet;
		notice?: Snippet;
	} = $props();
</script>

<div class="panel">
	<div class="panel-strip">
		<div class="strip" role="tablist" aria-label={label}>
			<span class="tab-wrap active" role="tab" aria-selected="true" tabindex="0">
				<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" /><path d="M14 2v6h6" /></svg>
				<span class="tab-title">{label}</span>
			</span>
		</div>
	</div>
	{#if notice}{@render notice()}{/if}
	<div class="canvas" class:pinned>
		<div class="box">
			<div class="scroll" data-notice-scroll>
				<div class="content" class:pinned>{@render body()}</div>
			</div>
			{#if band}{@render band()}{/if}
		</div>
	</div>
</div>

<style>
	.panel {
		position: relative; height: 100%; display: flex; flex-direction: column; min-width: 0; min-height: 0;
		box-sizing: border-box; padding-top: calc(var(--header-bottom) + var(--panel-notice-room, var(--status-reading-height, 0px))); background: var(--bg-primary);
	}
	/* The tab row sits in the header band, as the document pane's does. */
	.panel-strip {
		position: absolute; inset: 0 var(--header-right-controls-inset, 0px) auto 0;
		height: var(--header-height); z-index: 11; overflow: hidden;
	}
	.strip {
		display: flex; align-items: center; height: 100%; padding: 0 var(--space-2) 0 var(--space-3);
	}
	.tab-wrap {
		/* The document pane's tab size (ArtifactTabStrip). */
		display: flex; align-items: center; gap: var(--space-2); max-width: 16.25rem; height: var(--space-7); padding: 0 var(--space-3);
		border-radius: var(--radius-pill); background: var(--bg-active); color: var(--text-primary);
		font-size: var(--text-footnote); font-weight: var(--fw-medium);
	}
	.tab-wrap:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
	.tab-title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
	/* Named pads so the docked control reaches the canvas's edges, as in the document canvas. */
	.canvas {
		position: relative; flex: 1; min-height: 0; overflow: hidden;
		--canvas-pad-inline: var(--space-5); --canvas-pad-bottom: var(--space-5);
		padding: 0 var(--canvas-pad-inline) var(--canvas-pad-bottom);
	}
	/* The box the docked control is placed against, inside the canvas's padding, as the document's box is. */
	.box { position: relative; height: 100%; --control-clearance: 10rem; }
	/* The comment column (ChatMarginColumn) reads the text's width and the room the docked control takes by the names a chat gives them.
	   It always scrolls, which keeps the scrollbar's room, so cards that make a short item scroll don't move its text;
	   WebKit keeps no room for `scrollbar-gutter`. */
	.scroll { height: 100%; overflow-y: scroll; scroll-padding-bottom: var(--control-clearance); --transcript-max-width: var(--item-max-width); --input-bar-height: var(--control-clearance); }
	/* The docked control covers the canvas bottom; the content keeps its last lines clear of it. */
	.content { max-width: 40rem; margin: var(--space-6) auto 0; padding: 0 var(--space-2) var(--control-clearance); }
	.canvas.pinned { padding-bottom: 0; }
	/* An agent's text can hold a folder path with nowhere to break; it wraps here rather than running past the edge. */
	.content:not(.pinned) { overflow-wrap: anywhere; }
	.content.pinned { display: flex; flex-direction: column; box-sizing: border-box; min-height: calc(100% - var(--space-6)); padding-bottom: 0; }
	:global(.activity.phone) .canvas { --canvas-pad-inline: var(--space-3); }
</style>
