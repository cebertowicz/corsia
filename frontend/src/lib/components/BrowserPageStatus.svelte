<script module lang="ts">
	/** How the pane's stream stopped: it ended and can be reconnected, it failed, or the person has since opened an address in its place. */
	export type StreamEnd = false | 'ended' | 'failed' | 'replaced';
</script>

<script lang="ts">
	import Button from '$lib/components/ui/Button.svelte';
	import ErrorReference from '$lib/components/ui/ErrorReference.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';

	let { status, reference, streaming, ended, onreconnect, onretry, onundo }: {
		/** What the pane has to say: no browser, opening, an error, or an ended stream; empty when the page is simply there. */
		status: string;
		/** What finds a failure of CORSIA's own in its log, when the status is one. */
		reference?: string;
		/** A live page is on the canvas, so the status sits over its edge instead of replacing it. */
		streaming: boolean;
		/** The stream stopped, leaving its last frame dimmed on the canvas; only an ended one offers Reconnect. */
		ended: StreamEnd;
		onreconnect: () => void;
		onretry: () => void;
		onundo?: () => void;
	} = $props();

	const opening = $derived(status === 'Opening');
	const noBrowser = $derived(status === 'No browser yet');
	const streamEnded = $derived(ended === 'ended');
	const unavailable = $derived(status.startsWith('Browser stream unavailable'));
	// Over a live page, or the stale frame a stopped stream leaves behind.
	const overPage = $derived(streaming || ended !== false);
	const retryable = $derived(unavailable || status.startsWith('Browser could not open'));
</script>

{#if status}
	<div class="page-status" class:over-page={overPage} role="status">
		<div class="surface" class:pill={overPage}>
			{#if opening}
				<Spinner size={20} /><span class="sr-only">Opening</span>
			{:else if noBrowser}
				<p>Type an address above, or ask the agent to open a page.</p>
			{:else}
				<div><p>{status}</p><ErrorReference {reference} /></div>
			{/if}
			{#if streamEnded}<Button onclick={onreconnect}>Reconnect</Button>{/if}
			{#if retryable}<Button onclick={unavailable ? onreconnect : onretry}>Retry</Button>{/if}
			{#if onundo}<Button onclick={onundo}>Undo</Button>{/if}
		</div>
	</div>
{/if}

<style>
	.page-status {
		position: absolute; inset: 0; z-index: 1; display: flex; align-items: center; justify-content: center;
		padding: var(--space-7) var(--space-4); pointer-events: none;
	}
	.surface { display: flex; flex-wrap: wrap; align-items: center; justify-content: center; gap: var(--space-3); max-width: 100%; text-align: center; }
	.surface :global(.btn) { pointer-events: auto; }
	.surface p { margin: 0; max-width: 44ch; color: var(--text-secondary); font-size: var(--text-subhead); line-height: 1.5; overflow-wrap: anywhere; text-wrap: pretty; }
	/* Over a live or stale page the whole status sits on one glass surface at the bottom edge, never a cover. */
	.page-status.over-page { align-items: flex-end; padding: var(--space-4); }
	.surface.pill { padding: var(--space-2) var(--space-4); border: 1px solid color-mix(in srgb, var(--border) 72%, transparent); border-radius: var(--radius-lg); background: var(--glass-regular-thick); box-shadow: var(--glass-elevation-1), var(--glass-rim); backdrop-filter: var(--glass-blur); }
	/* Long errors wrap to several lines; start-aligned reads better than centred. */
	.surface.pill { text-align: start; }
	.surface.pill p { color: var(--text-primary); }
	@media (max-width: 768px) { .surface :global(.btn) { min-height: 44px; } }
	.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0; }
</style>
