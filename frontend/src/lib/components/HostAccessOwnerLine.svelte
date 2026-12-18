<script lang="ts">
	/**
	 * The agent's name as the first line of a host-access sheet's body. The pending request sheet, the fill
	 * sheet when it opens in a drawer, and the active lease drawer all draw it from here, so its markup and
	 * look live in one place. In the Activity pane the fill sheet's own head carries the name instead.
	 */
	let { name }: { name: string } = $props();
</script>

<div class="lease-heading"><div class="lease-owner">{name}</div></div>

<style>
	/* This is a grid child of the sheet's body, so a nowrap child would widen the grid track past the drawer;
	   min-width: 0 here keeps the track inside it, for every sheet that draws this line. */
	.lease-heading { min-width: 0; }
	/* The agent heads the body, and a long name wraps in full: an approval's sheet names what it asks about
	   in full, so nothing about the request is cut short to keep the line short. */
	.lease-owner { color: var(--text-primary); font-size: var(--text-title3); font-weight: var(--fw-semibold); letter-spacing: -0.02em; overflow-wrap: anywhere; }
</style>