<script lang="ts">
	import DocOwnerControl from './DocOwnerControl.svelte';
	import type { DocOwnership } from '$lib/api/docOwnership';
	let { initial }: { initial: DocOwnership } = $props();
	// svelte-ignore state_referenced_locally
	let shown = $state<DocOwnership>(initial);
	let artifactId = $state('doc');
	let standIn = $state(false);
	const answers: { id: string; value: DocOwnership }[] = [];
	/** As the document header does: the row stands in while another document loads, and a new document gets a new control. */
	export function open(id: string, value: DocOwnership) { standIn = true; artifactId = id; shown = value; }
	/** The row stands in while this document reloads. */
	export function hold(value: boolean) { standIn = value; }
	/** Every answer the control handed over, with the document its settler was made for. */
	export function answered() { return answers; }
	/** As the document header's settler: made for one document, it keeps the answer for that document and redraws the row only while that document is shown. */
	const settlerFor = (id: string) => (value: DocOwnership) => { answers.push({ id, value }); if (artifactId === id) shown = value; };
</script>

{#key artifactId}<DocOwnerControl {artifactId} ownership={shown} inert={standIn} onChange={settlerFor(artifactId)} />{/key}
