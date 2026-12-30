<script lang="ts" module>
	/** A read that failed. `ready`: a later try nobody pressed for got through. */
	export type Failed = { reference?: string; ready?: boolean };
</script>

<script lang="ts">
	import Button from './ui/Button.svelte';
	import ErrorReference from './ui/ErrorReference.svelte';
	import Spinner from './ui/Spinner.svelte';

	/** `show`: what the button that takes its place says once it can be read, and `of`: what that is, for a screen reader. `again`: a press is being read. `brief`: one short line, ending where it stands. */
	let { problem, what, show, of, again, brief = false, onpress }: { problem: Failed; what: string; show: string; of?: string; again: boolean; brief?: boolean; onpress: () => void } = $props();
	const press = () => { if (!again) onpress(); };
</script>

<!-- What failed stays in the layout, unseen, under the button that takes its place, so the swap changes no height at any width. Nor does a try that fails with a reference after one without. -->
<div class="read-failed" class:brief>
	<div class:gone={problem.ready}>
		<p>{#key problem}<span role="alert">{what}</span>{/key} <Button variant="ghost" size="sm" ariaDisabled={again} onclick={press}>{#if again}<Spinner />{/if}Retry</Button></p>
		<ErrorReference reference={problem.reference} space={!brief} />
	</div>
	{#if problem.ready}<button class="link press-tint" type="button" aria-label={of && `${show}: ${of}`} aria-busy={again} aria-disabled={again} onclick={press}>{#if again}<Spinner />{/if}{show}</button>{/if}
</div>

<style>
	.read-failed{position:relative} .gone{visibility:hidden}
	/* Not its visibility, which every Button fades: Retry would stay drawn for a moment beside the button that takes its place. */
	.read-failed p :global(button){transition-property:background-color,border-color,color,opacity,transform}
	p{margin:0;color:var(--text-primary);font-size:var(--text-subhead);overflow-wrap:anywhere}
	.read-failed > button.link{position:absolute;inset-block:0;inset-inline-start:0;height:fit-content;margin-block:auto;display:inline-flex;align-items:center;gap:var(--space-2);font-size:var(--text-subhead)}
	.brief,.brief > div{height:100%} .brief p{display:flex;align-items:center;height:100%;gap:var(--space-1);font-size:var(--text-footnote)} .brief :global(.reference){margin:0;font-size:var(--text-footnote)}
	.brief > button.link{inset-inline:auto 0;font-size:var(--text-footnote)}
	/* The ring takes the word's place: a wider button would push the line, which ends at the section's edge, over the heading. */
	.brief :global(button:has(.spinner)){-webkit-text-fill-color:transparent} .brief :global(.spinner){position:absolute;inset:0;margin:auto}
</style>
