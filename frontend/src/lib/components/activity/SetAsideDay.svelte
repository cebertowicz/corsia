<!--
	Pick a day, from any set-aside menu: a native date input in a popover, a stand-in until the app has a date primitive.
	It sets the day only on Set aside or Enter.
-->
<script lang="ts">
	import Popover, { type Anchor } from '$lib/components/ui/Popover.svelte';
	import Button from '$lib/components/ui/Button.svelte';

	let { anchor, onDay, onClose, restoreFocus }: {
		anchor: Anchor;
		onDay: (day: string) => void;
		onClose: () => void;
		restoreFocus: () => void;
	} = $props();

	let day = $state('');
</script>

<Popover {anchor} open placement="bottom-end" width="15rem" ariaLabel="Pick a day" initialFocus="input" {restoreFocus} {onClose}>
	<form class="pick" onsubmit={(event) => { event.preventDefault(); if (day) onDay(day); }}>
		<label for="set-aside-day">Set aside until</label>
		<input id="set-aside-day" type="date" bind:value={day} />
		<span class="pick-act"><Button variant="primary" size="sm" type="submit" disabled={!day}>Set aside</Button></span>
	</form>
</Popover>

<style>
	.pick { display: flex; flex-direction: column; gap: var(--space-2); padding: var(--space-3); color: var(--text-secondary); font-size: var(--text-footnote); }
	.pick input { font: inherit; color: var(--text-primary); background: var(--bg-primary); border: 1px solid var(--border); border-radius: var(--radius-xs); padding: var(--space-2); }
	.pick input:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; border-color: transparent; }
	.pick-act { display: flex; justify-content: flex-end; }
</style>
