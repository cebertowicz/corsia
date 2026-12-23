<script lang="ts">
	/** `space` keeps the line's room when there is no reference, so a block that only sometimes carries one keeps its height. */
	let { reference, space = false }: { reference?: string; space?: boolean } = $props();
</script>

{#if reference}<p class="reference">Reference: {reference}</p>{:else if space}<p class="reference-space" aria-hidden="true"></p>{/if}

<style>
	.reference, .reference-space { margin: var(--space-1) 0 0; font-size: var(--text-subhead); color: var(--text-secondary); }
	/* The room is shaped like a reference (six characters, `failure_reference.new_error_reference`), so it wraps where one would. */
	.reference-space { visibility: hidden; }
	.reference-space::before { content: 'Reference: 000000'; }
</style>
