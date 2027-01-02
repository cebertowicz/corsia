<script lang="ts">
	import ActivityView from './ActivityView.svelte';

	/** Activity under a scope the test can switch, as the sidebar does. */
	let projectId = $state<string | null>('project-1');

	export function switchProject(next: string | null) { projectId = next; }
</script>

<ActivityView {projectId} onSelectThread={() => {}} />
