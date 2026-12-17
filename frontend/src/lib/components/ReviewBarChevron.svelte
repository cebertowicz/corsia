<script lang="ts">
	/** The end of a docked question line that collapses text (see ReviewBarDetails): up while it is hidden, down while it is open. */
	let { open }: { open: boolean } = $props();
</script>

<svg class="rb-dock-chev" class:open width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 15l6-6 6 6" /></svg>

<style>
	.rb-dock-chev { flex: none; color: var(--text-tertiary); transition: transform var(--dur-tight); }
	.rb-dock-chev.open { transform: rotate(180deg); }
</style>
