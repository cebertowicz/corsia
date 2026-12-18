<script lang="ts">
	import { fitMiddleEllipsis } from '$lib/actions/middleEllipsis';

	/**
	 * The agent's name as the first line of a host-access sheet's body. The pending request sheet, the fill
	 * sheet when it opens in a drawer, and the active lease drawer all draw it from here, so its markup and
	 * look live in one place. In the Activity pane the fill sheet's own head carries the name instead.
	 * The action measures the block, not the span: the span's own box follows its text.
	 */
	let { name }: { name: string } = $props();
</script>

<div class="lease-heading"><div class="lease-owner" title={name}><span class="sr-only">{name}</span><span aria-hidden="true" use:fitMiddleEllipsis={{ text: name, wholeWords: true, measureAgainst: '.lease-owner' }}></span></div></div>

<style>
	/* This is a grid child of the sheet's body, so a nowrap child would widen the grid track past the drawer;
	   min-width: 0 here keeps the track inside it, for every sheet that draws this line. */
	.lease-heading { min-width: 0; }
	/* The agent heads the body, as the script drawer's name does. It stays on one line: a long name shortens
	   in the middle at whole words, so it never wraps down over the sheet's own fields. */
	.lease-owner { color: var(--text-primary); font-size: var(--text-title3); font-weight: var(--fw-semibold); letter-spacing: -0.02em; white-space: nowrap; overflow: hidden; }
	.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; user-select: none; }
</style>