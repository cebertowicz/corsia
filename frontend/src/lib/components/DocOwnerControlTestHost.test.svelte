<script lang="ts">
	import DocOwnerControl from './DocOwnerControl.svelte';
	import type { DocOwnership } from '$lib/api/docOwnership';
	let { initial }: { initial: DocOwnership } = $props();
	// svelte-ignore state_referenced_locally
	let shown = $state<DocOwnership>(initial);
	let artifactId = $state('doc');
	let standIn = $state(false);
	/** As the document header does: the row stands in while another document loads, and a new document gets a new control. */
	export function open(id: string, value: DocOwnership) { standIn = true; artifactId = id; shown = value; }
	/** The row stands in while this document reloads. */
	export function hold(value: boolean) { standIn = value; }
</script>

{#key artifactId}<DocOwnerControl {artifactId} ownership={shown} inert={standIn} onChange={(value) => { if (artifactId === 'doc') shown = value; }} />{/key}
