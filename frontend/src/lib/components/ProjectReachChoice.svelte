<script lang="ts">
	let { name, checked, disabled = false, archived = false, variant = 'scope', onchange }: {
		name: string; checked: boolean; disabled?: boolean; archived?: boolean;
		variant?: 'app' | 'scope'; onchange: () => void;
	} = $props();
</script>

<label class:app={variant === 'app'} class:scope={variant === 'scope'}>
	<input type="checkbox" {checked} {disabled} {onchange} />
	<span>{name}{#if archived}<small>Archived</small>{/if}</span>
</label>

<style>
	label { color: var(--text-primary); }
	input { accent-color: var(--accent); }
	.app { display: grid; grid-template-columns: auto 1fr; column-gap: var(--space-3); align-items: start; cursor: pointer; }
	.app input { margin: 0; margin-top: calc((1lh - var(--space-4)) / 2); width: var(--space-4); height: var(--space-4); line-height: inherit; }
	.app span { font-size: var(--text-body); font-weight: var(--fw-regular); line-height: var(--lh-snug); }
	.scope { display: flex; flex: 1; align-items: center; gap: var(--space-3); min-width: 0; min-height: var(--touch-target); }
	.scope input { flex: none; }
	.scope span { overflow-wrap: anywhere; }
	.scope:has(input:disabled) { color: var(--text-tertiary); }
	small { display: block; color: var(--text-tertiary); font-size: var(--text-caption); }
</style>
