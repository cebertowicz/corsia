<script lang="ts">
	import { prefersReducedMotion } from '$lib/stores/viewport';
	import { ms } from '$lib/popoverMotion';
	import { fade } from 'svelte/transition';

	let { top }: {
		/** The phone keyboard is open, so the notice moves to the top edge where the keyboard can't cover it. */
		top: boolean;
	} = $props();
	// Under reduced motion it still fades, over the tight duration (motion.md: nothing pops), since it comes and goes with the
	// phone keyboard. Svelte runs the fade as a Web Animation, which the app's reduced-motion reset of CSS animations leaves alone.
</script>

<div class="password-notice" class:top role="status" transition:fade={{ duration: $prefersReducedMotion ? ms('--dur-tight') : 160 }}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 11V8a5 5 0 0 1 10 0v3M6 11h12v10H6z" /></svg>Enter your password to continue</div>

<style>
	/* It lies over the page's own controls and has none itself, so a press on it goes to the page, as on the pane's status line. */
	.password-notice { position: absolute; z-index: 1; pointer-events: none; bottom: var(--space-4); left: var(--space-4); right: var(--space-4); margin-inline: auto; display: flex; gap: var(--space-2); width: fit-content; max-width: calc(100% - var(--space-7)); box-sizing: border-box; min-height: var(--touch-target); align-items: center; padding: var(--space-2) var(--space-4); overflow-wrap: anywhere; border: 1px solid color-mix(in srgb, var(--border) 72%, transparent); border-radius: var(--radius-pill); background: var(--glass-regular-thick); box-shadow: var(--glass-elevation-1), var(--glass-rim); backdrop-filter: var(--glass-blur); }
	.password-notice.top { top: calc(var(--space-2) + var(--space-px-2)); bottom: auto; }
	.password-notice svg { flex: none; width: calc(var(--space-4) + var(--space-px-2)); height: calc(var(--space-4) + var(--space-px-2)); fill: none; stroke: currentColor; stroke-width: 2; }
</style>
