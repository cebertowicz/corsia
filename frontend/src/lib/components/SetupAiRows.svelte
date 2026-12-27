<script lang="ts" module>
	export type AiRow = {
		key: string; name: string; meta: string;
		pill?: { state: 'success' | 'loading'; label: string };
		busy?: boolean; error?: boolean; detail?: string; reference?: string;
		/** The spinner stays beside the action (an install under way, with Cancel) instead of giving way to it. */
		spinning?: boolean;
		/** This ready local model is the only configured way to continue. */
		localOnly?: boolean;
		action?: { label: string; run: () => void; loading?: boolean };
		confirm?: { label: string; run: () => void }[];
		/** Extra actions under the detail; one that failed resolves to what to say, or '' when it worked. */
		more?: { label: string; run: () => void | Promise<string> }[];
		/** The row's own recovery copy offers a report; its screen adds the shared `withReportAction`. */
		reportable?: boolean;
		/** On or off for this source; a held switch cannot change and its detail line says why. */
		toggle?: { on: boolean; held?: boolean; run: (next: boolean) => void };
	};
</script>

<script lang="ts">
	import { fade } from 'svelte/transition';
	import { ms } from '$lib/popoverMotion';
	import ErrorReference from '$lib/components/ui/ErrorReference.svelte';
	import { Button, ListRow, Spinner, StatePill, Toggle } from '$lib/components/ui';
	import { LOCAL_ONLY_MODEL_GUIDANCE } from '$lib/setupLocalPresentation';

	const { rows, disableRetry = false }: { rows: AiRow[]; disableRetry?: boolean } = $props();

	// Used as `transition:`, so a change of mind partway runs back from where the piece is instead of starting over.
	const disclosureMotion = (node: Element) => ({ direction }: { direction?: 'in' | 'out' } = {}) => {
		if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return fade(node, { duration: ms('--dur-tight') });
		const duration = ms('--dur-standard');
		return {
			duration: direction === 'out' ? duration * 0.7 : duration,
			// Clipped only while it moves: at rest a button's focus ring reaches past the row's edge.
			css: (t: number) => `grid-template-rows: ${t}fr; opacity: ${t}; overflow: hidden`,
		};
	};

	// A question and the error that follows it are separate pieces, so one closes as the other opens; one piece whose
	// text swapped would jump to its new height.
	const told = (row: AiRow) => (row.detail || row.reference || row.localOnly ? [row.error ? 'error' : 'detail'] : []);
	const offered = (row: AiRow) => (row.confirm ? ['confirm'] : row.more ? ['more'] : []);

	// What an extra action said when it failed, for the failure (its reference) it was pressed on.
	// It stays until the next press is answered; each answer is a new object, so the same words are announced again.
	let moreFailed = $state.raw<{ key: string; reference?: string; text: string } | null>(null);
	async function runMore(row: AiRow, run: () => void | Promise<string>) {
		const text = await run();
		moreFailed = text ? { key: row.key, reference: row.reference, text } : null;
	}

	// A press can remove the control that was pressed; focus then goes to its row's own control, never to the page.
	let list: HTMLElement;
	let focused: { control: HTMLElement; section: HTMLElement } | undefined;
	$effect.pre(() => {
		void rows;
		const control = document.activeElement as HTMLElement | null;
		const section = control?.closest<HTMLElement>('section.item');
		focused = control && section && list?.contains(section) ? { control, section } : undefined;
	});
	$effect(() => {
		void rows;
		if (!focused) return;
		const { control, section } = focused;
		if (control.isConnected && !control.closest<HTMLElement>('.disclosure')?.inert) return;
		section.querySelector<HTMLButtonElement>('.row-actions button:not(:disabled)')?.focus();
	});
</script>

<div class="rows" bind:this={list}>
	{#each rows as row (row.key)}
		<section class="item" aria-label={row.name}>
			<ListRow name={row.name} meta={[row.meta]} centered>
				{#snippet actions()}
					{#if row.action}{#if row.spinning}<Spinner size={14} />{/if}<Button variant="chip" size="sm" loading={row.action.loading && !row.spinning} disabled={row.action.loading || (disableRetry && row.action.label === 'Retry')} onclick={row.action.run}>{row.action.label}</Button>
					{:else if row.pill}<StatePill look="dot" state={row.pill.state} label={row.pill.label} />
					{:else if row.busy}<Spinner size={14} />{/if}
					{#if row.toggle}<Toggle size="sm" touch checked={row.toggle.on} held={row.toggle.held} ariaLabel={row.name} describedBy={row.detail ? `setup-row-detail-${row.key}` : undefined} onchange={row.toggle.run} />{/if}
				{/snippet}
			</ListRow>
			{#each told(row) as kind (kind)}<div class="disclosure" transition:disclosureMotion><div class="disclosure-inner">{#if row.localOnly}<p class="detail">{LOCAL_ONLY_MODEL_GUIDANCE}</p>{/if}{#if row.detail}<p class="detail" class:err={row.error} role={row.error ? 'alert' : undefined} id="setup-row-detail-{row.key}">{row.detail}</p>{/if}{#if row.reference}<ErrorReference reference={row.reference} />{/if}</div></div>{/each}
			{#each offered(row) as kind (kind)}
				<div class="disclosure" transition:disclosureMotion><div class="disclosure-inner"><div class="inrow" class:choice={!!row.confirm}>{#each row.confirm ?? row.more ?? [] as item (item.label)}<Button variant="chip" size="sm" onclick={() => void runMore(row, item.run)}>{item.label}</Button>{/each}</div></div></div>
			{/each}
			{#if moreFailed?.key === row.key && moreFailed.reference === row.reference}
				<div class="disclosure" transition:disclosureMotion><div class="disclosure-inner">{#key moreFailed}<p class="detail err" role="alert" in:fade={{ duration: ms('--dur-tight') }}>{moreFailed.text}</p>{/key}</div></div>
			{/if}
		</section>
	{/each}
</div>

<style>
	/* Rows keep the narrow window's width in a wide one, so an action stays beside its text. */
	.rows { display: flex; flex-direction: column; gap: var(--space-4); width: 100%; max-width: calc(var(--space-8) * 10); }
	.item :global(.row-actions) { width: calc(var(--space-8) * 3); justify-content: flex-end; }
	.disclosure { display: grid; grid-template-rows: 1fr; }
	.disclosure-inner { min-height: 0; }
	.detail { margin: var(--space-2) 0 0; font-size: var(--text-subhead); color: var(--text-secondary); line-height: var(--lh-normal); text-wrap: pretty; }
	.detail.err { color: var(--red-text); }
	/* With reduced motion a leaving piece keeps its place while it fades, and gives it up to a piece that arrives. */
	@media (prefers-reduced-motion: reduce) { .item:has(> .disclosure:not([inert])) > .disclosure:global([inert]) { display: none; } }
	.inrow { display: flex; flex-wrap: wrap; gap: var(--space-4) var(--space-2); margin: var(--space-1) 0 0 calc(var(--space-2) * -1); }
	/* Stopping deletes the download, so a slip off Keep downloading must not land on it. */
	.choice { column-gap: var(--space-7); }
	@media (max-width: 768px), (pointer: coarse) {
		.item { --toggle-hit: var(--touch-target); }
		.choice { column-gap: var(--touch-target); }
	}
</style>
