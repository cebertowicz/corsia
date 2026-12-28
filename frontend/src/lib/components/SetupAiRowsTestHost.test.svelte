<script lang="ts">
	// Test only: swaps the rows the way the setup screen does when an answer lands.
	import { untrack } from 'svelte';
	import SetupAiRows, { type AiRow } from './SetupAiRows.svelte';

	const { initial }: { initial: AiRow[] } = $props();
	let rows = $state.raw(untrack(() => initial));
	export function show(next: AiRow[]) { rows = next; }
</script>

<SetupAiRows {rows} />
