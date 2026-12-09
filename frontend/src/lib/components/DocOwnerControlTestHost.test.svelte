<script lang="ts">
	import DocOwnerControl from './DocOwnerControl.svelte';
	import type { DocOwnership } from '$lib/api/docOwnership';
	let { initial }: { initial: DocOwnership } = $props();
	// svelte-ignore state_referenced_locally
	let shown = $state<DocOwnership>(initial);
</script>

<DocOwnerControl artifactId="doc" ownership={shown} onChange={(value) => { shown = value; }} />
