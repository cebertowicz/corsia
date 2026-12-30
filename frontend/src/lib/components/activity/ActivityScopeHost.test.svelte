<script lang="ts">
	import { uiScope } from '$lib/stores/uiScope';
	import ActivityView from './ActivityView.svelte';
</script>

<ActivityView projectId={$uiScope?.id ?? null} onSelectThread={() => {}} />
