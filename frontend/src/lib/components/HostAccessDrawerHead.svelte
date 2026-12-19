<script lang="ts">
	/**
	 * The Activity pane's head for a fill approval: its kind over the agent's name, the status on the
	 * name's line. Everywhere else the sheet opens in a drawer, whose own head carries the kind and Done,
	 * so this head exists only where the sheet is a pane's body.
	 */
	let {
		label,
		title,
		status = null,
	}: {
		label: string;
		title: string;
		status?: string | null;
	} = $props();
</script>

<header class="decision-head">
	<div class="head-label">{label}</div>
	<h2 title={title}>{title}</h2>
	{#if status}<span class="status">{status}</span>{/if}
</header>

<style>
	/* Opaque, in the sheet's own fill, so nothing scrolled shows behind the title; a hairline under it,
	   as the decision drawer draws one, so content scrolling under it ends at a rule. */
	.decision-head {
		position: sticky;
		top: 0;
		z-index: 2;
		display: grid;
		grid-template-columns: minmax(0, 1fr) auto;
		grid-template-areas: 'label label' 'title status';
		align-items: center;
		column-gap: var(--space-3);
		padding: 0 0 var(--space-3);
		border-bottom: 1px solid var(--border-subtle);
		background: var(--bg-secondary);
	}
	.head-label {
		grid-area: label;
		min-width: 0;
		overflow: hidden;
		color: var(--text-tertiary);
		font-size: var(--text-footnote);
		font-weight: var(--fw-semibold);
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	h2 {
		grid-area: title;
		min-width: 0;
		margin: var(--space-1) 0 0;
		overflow: hidden;
		color: var(--text-primary);
		font-size: var(--text-title3);
		font-weight: var(--fw-semibold);
		letter-spacing: -0.02em;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.status {
		grid-area: status;
		margin-top: var(--space-1);
		color: var(--amber-text);
		font-size: var(--text-footnote);
		font-weight: var(--fw-medium);
		white-space: nowrap;
	}
</style>
