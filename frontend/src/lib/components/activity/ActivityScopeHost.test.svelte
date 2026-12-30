<script lang="ts">
	import ActivityView from './ActivityView.svelte';

	let projectId = $state<string | null>(null);

	export function switchProject(next: string) { projectId = next; }
</script>

<ActivityView {projectId} onSelectThread={() => {}} />
