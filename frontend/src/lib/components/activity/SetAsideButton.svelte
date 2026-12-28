<script module lang="ts">
	/** A header choice moves on to the next item, whose header may draw a new button: it takes focus when it mounts. */
	let headFocusPending = false;
</script>

<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import Menu, { type MenuItem } from '$lib/components/ui/Menu.svelte';
	import SnoozeClock from '$lib/components/plans/SnoozeClock.svelte';
	import { isMobile } from '$lib/stores/viewport';
	import type { SetAsideChoice } from './activityPlace';
	import { asideChoice, finishItems, isFinish, PICK_A_DAY, setAsideItems, type FinishAction } from './askMenu';
	import SetAsideDay from './SetAsideDay.svelte';

	/**
	 * The set-aside control: the plan's snooze clock as a button that opens the app's row menu
	 * (`ui/Menu`, as `ArtifactRow` uses it) with the set-aside choices (`askMenu`). A row's long-press, right-click or
	 * Shift+F10 opens the row's whole menu through `openAt` (the app's row-menu pattern, `ui/rowMenu`): the same choices,
	 * then what finishes the ask. While open, the menu follows what it was opened from, so a list that moves under it never
	 * leaves it acting on another row. Focus returns to what opened the menu when the menu or the picker closes.
	 */
	let { title, today, back = false, head = false, finish = [], class: extra = '', onChoose, onFinish = () => {} }: {
		title: string;
		/** The person's day now, `YYYY-MM-DD` in their zone: the menu dates Tomorrow and Next week from it as it opens. */
		today: () => string;
		/** The row is in Later, or has a day: offer Back to Today first. */
		back?: boolean;
		/** In the app header's tool group: the header's icon-button size (36 px, 44 on touch). */
		head?: boolean;
		/** What finishes this ask from its row's menu, where the person can: Done, Won't do. */
		finish?: readonly FinishAction[];
		class?: string;
		onChoose: (choice: SetAsideChoice) => void;
		onFinish?: (action: FinishAction) => void;
	} = $props();

	let button = $state<HTMLButtonElement | undefined>(undefined);
	let menu = $state<{ x: number; y: number } | null>(null);
	let picking = $state(false);
	/** Opened from the row, not the clock: the menu also offers what finishes the ask. */
	let whole = $state(false);
	/** What the menu was opened from, and where it was then: the menu moves with it. */
	let anchor = $state<HTMLElement | null>(null);
	let from = { left: 0, top: 0, x: 0, y: 0 };
	let frame = 0;

	let opened = $state('');
	const items = $derived<MenuItem[]>(!opened ? [] : [...setAsideItems(back, opened), ...(whole ? finishItems(finish) : [])]);

	function follow() {
		frame = requestAnimationFrame(() => {
			if (!menu || !anchor) return;
			if (!anchor.isConnected) { menu = null; anchor = null; return; }
			const box = anchor.getBoundingClientRect();
			const x = from.x + (box.left - from.left);
			const y = from.y + (box.top - from.top);
			if (x !== menu.x || y !== menu.y) menu = { x, y };
			follow();
		});
	}

	/** Opens the row's whole menu at a point, kept beside `at` while it is open. */
	export function openAt(x: number, y: number, at: HTMLElement) {
		show(x, y, at, true);
	}

	function show(x: number, y: number, at: HTMLElement, all: boolean) {
		cancelAnimationFrame(frame);
		whole = all;
		anchor = at;
		const box = at.getBoundingClientRect();
		from = { left: box.left, top: box.top, x, y };
		opened = today();
		menu = { x, y };
		follow();
	}

	function openMenu(event: MouseEvent) {
		event.stopPropagation();
		const box = button!.getBoundingClientRect();
		show(Math.max(8, box.right - 220), box.bottom + 4, button!, false);
	}
	function stop() { cancelAnimationFrame(frame); menu = null; }
	function select(id: string) {
		stop();
		if (id === PICK_A_DAY) { picking = true; return; }
		anchor = null;
		if (isFinish(id)) { onFinish(id); return; }
		const choice = asideChoice(id);
		if (choice) onChoose(choice);
		keepFocus();
	}
	/** In the header the button stays for the item that opens next, so focus stays on it rather than falling to the page. */
	function keepFocus() {
		if (!head) return;
		headFocusPending = true;
		requestAnimationFrame(() => {
			// The same button may stay (left set for a replacement that mounts later in this window).
			if (headFocusPending && button?.isConnected) button.focus();
		});
		// Nothing drew a header button (no next item): focus stays where the page puts it.
		setTimeout(() => { headFocusPending = false; }, 1000);
	}
	onMount(() => {
		if (head && headFocusPending) { headFocusPending = false; button?.focus(); }
	});
	function closeMenu() { stop(); (anchor ?? button)?.focus(); anchor = null; }
	function setDay(day: string) {
		picking = false;
		anchor = null;
		onChoose({ day });
		keepFocus();
	}
	/** The row reads as pressed while its own menu or day picker is open, as a plan row does (`ui/rowMenu`). */
	const pressed = $derived(whole && (menu !== null || picking) ? anchor : null);
	$effect(() => {
		const row = pressed;
		row?.setAttribute('data-menu-open', '');
		return () => row?.removeAttribute('data-menu-open');
	});
	onDestroy(() => cancelAnimationFrame(frame));
</script>

<button
	bind:this={button}
	type="button"
	class="set-aside {extra}"
	class:head
	class:touch={$isMobile}
	aria-label="Set aside {title}"
	aria-haspopup="menu"
	aria-expanded={menu !== null || picking}
	title="Set aside"
	onclick={openMenu}
	onpointerdown={(event) => event.stopPropagation()}
><SnoozeClock /></button>

{#if menu}
	<Menu ariaLabel={whole ? `Actions for ${title}` : `Set aside ${title}`} {items} x={menu.x} y={menu.y} onSelect={select} onClose={closeMenu} />
{/if}
{#if picking}
	<SetAsideDay
		anchor={anchor ?? button ?? null} onDay={setDay}
		restoreFocus={() => { (anchor ?? button)?.focus(); anchor = null; }} onClose={() => { picking = false; }}
	/>
{/if}

<style>
	.set-aside {
		display: inline-flex; align-items: center; justify-content: center; width: var(--space-6); height: var(--space-6);
		padding: 0; border: 0; border-radius: var(--radius-sm); background: none; color: var(--text-tertiary); cursor: pointer;
	}
	.set-aside :global(svg) { width: var(--space-4); height: var(--space-4); }
	.set-aside:hover { background: var(--bg-hover); color: var(--text-primary); }
	.set-aside:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
	/* In the header's tool group it is one of the header's icon buttons (Header.svelte .h-icon). */
	.set-aside.head { width: calc(var(--space-7) + var(--space-1)); height: calc(var(--space-7) + var(--space-1)); color: var(--text-secondary); }
	.set-aside.head :global(svg) { width: calc(var(--space-4) + var(--space-px-2)); height: calc(var(--space-4) + var(--space-px-2)); }
	.set-aside.touch { width: var(--touch-target); height: var(--touch-target); }
</style>
