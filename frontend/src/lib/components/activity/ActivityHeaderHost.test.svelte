<script lang="ts">
	import { headerAside } from '$lib/stores/headerAside';
	import ActivityView from './ActivityView.svelte';
</script>

<!-- Draws the open item's header control ahead of Activity, where the app header sits. -->
<div data-test-header>{#if $headerAside}{@render $headerAside()}{/if}</div>
<ActivityView projectId="project-1" onSelectThread={() => {}} />
