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
		/** Null once the open item leaves: the header can redraw the control before Activity moves on or takes it back. */
		item: ActivityQueueItem | null;
		today: () => string;
		onChoose: (item: ActivityQueueItem, choice: SetAsideChoice) => void;
	} = $props();

	$effect(() => publishHeaderAside(tool));
</script>

{#snippet tool()}
	{#if item}
		{@const open = item}
		<SetAsideButton head title={open.title} {today} back={isLater(open)} onChoose={(choice) => onChoose(open, choice)} />
	{/if}
{/snippet}
