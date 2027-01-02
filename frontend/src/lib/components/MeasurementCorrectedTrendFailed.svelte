<script lang="ts">
	import MeasurementReadFailed, { type Failed } from './MeasurementReadFailed.svelte';
	import Button from './ui/Button.svelte';
	import ErrorReference from './ui/ErrorReference.svelte';

	/** What stands in the chart's place while its read fails. The first failure is tried again before Retry is offered. */
	let { problem, again, onpress }: { problem: Failed & { tries: number }; again: boolean; onpress: () => void } = $props();
</script>

{#if problem.tries > 1 || problem.ready}<MeasurementReadFailed {problem} what="Couldn’t load the chart." show="Show the chart" {again} {onpress} />
{:else}
	<div class="trying">
		<p role="alert">Couldn’t load the chart. Trying again.</p>
		<!-- The room the line with Retry takes, so the change to it moves nothing. -->
		<p class="room" aria-hidden="true" inert>Couldn’t load the chart. <Button variant="ghost" size="sm">Retry</Button></p>
		<ErrorReference reference={problem.reference} space />
	</div>
{/if}

<style>
	p{margin:0;color:var(--text-primary);font-size:var(--text-subhead);overflow-wrap:anywhere}
	.trying{display:grid;grid-template-columns:minmax(0,1fr)} .trying > p{grid-area:1 / 1} .room{visibility:hidden}
</style>
