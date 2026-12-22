<!--
	The open item's set-aside control in the app header's trailing tool group, on every pane kind and width. It draws
	nothing here: the header (or the tab strip, when it holds a document's tools) renders it in this component's scope.
-->
<script lang="ts">
	import type { ActivityQueueItem } from '$lib/api/activityQueue';
	import { publishHeaderAside } from '$lib/stores/headerAside';
	import { isLater, type SetAsideChoice } from './activityPlace';
	import SetAsideButton from './SetAsideButton.svelte';

	let { item, today, onChoose }: {
		item: ActivityQueueItem;
		today: () => string;
		onChoose: (item: ActivityQueueItem, choice: SetAsideChoice) => void;
	} = $props();

	$effect(() => publishHeaderAside(tool));
</script>

{#snippet tool()}
	<SetAsideButton head title={item.title} {today} back={isLater(item)} onChoose={(choice) => onChoose(item, choice)} />
{/snippet}
