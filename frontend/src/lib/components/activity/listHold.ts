import { tick } from 'svelte';
import type { ActivityQueueItem } from '$lib/api/activityQueue';
import { isLater } from './activityPlace';

/** How the rows a read changes come and go: with motion once the list is drawn, except those already out of sight above. */
export interface ReadMotion { live: boolean; hidden: Set<string> }

/** Longer than any row takes to come or go. */
const MOVING_MS = 1000;
/** What the person does to the list that ends the hold: from then on it scrolls as they say. */
const TAKES_OVER = ['wheel', 'touchmove', 'pointerdown', 'keydown'] as const;

/**
 * Keeps the person's place in the list when a read changes it under them. In Your tasks the row held is the open one
 * when they can see it, else the first row in view that stays in its group. It sits at the same height while the rows
 * around it grow and close, and rises with them only once the list has no scroll left to give. Focus goes with a row
 * that moves, or to its neighbour. A change the person made themselves holds only the open row, as Notifications does.
 */
export function createListHold(scroller: () => HTMLElement | undefined) {
	const motion: ReadMotion = { live: false, hidden: new Set() };
	/** Each task's group (true: Later) in the order drawn: Today, then Later. */
	let drawn = new Map<string, boolean>();
	let mine: string | null = null;
	let release = () => {};

	const rows = () => [...(scroller()?.querySelectorAll<HTMLElement>('li[data-key]:not([inert])') ?? [])];
	const rowOf = (key: string) => rows().find((el) => el.dataset.key === key) ?? null;
	const openRow = () => scroller()?.querySelector<HTMLElement>('[data-activity-row][aria-current="true"]') ?? null;
	const topOf = (el: HTMLElement) => el.getBoundingClientRect().top;

	/** The row holding focus, or whose menu does. */
	function focusedKey(list: HTMLElement): string | null {
		const at = list.contains(document.activeElement) ? document.activeElement : list.querySelector('li[data-key] :is([data-menu-open], [aria-expanded="true"])');
		return at?.closest<HTMLElement>('li[data-key]')?.dataset.key ?? null;
	}

	/** Gives focus that a moved row lost to that row where it is now, else the next one, else the one before, else the list. */
	function refocus(key: string, before: Map<string, boolean>) {
		const active = document.activeElement;
		if (active && active !== document.body && !active.closest('li[inert]')) return;
		const keys = [...before.keys()];
		const at = keys.indexOf(key);
		for (const one of [key, ...keys.slice(at + 1), ...keys.slice(0, at).reverse()]) {
			const row = rowOf(one)?.querySelector<HTMLElement>('[data-activity-row]');
			if (row) { row.focus({ preventScroll: true }); return; }
		}
		scroller()?.querySelector<HTMLElement>('ol, [role="tabpanel"]')?.focus({ preventScroll: true });
	}

	/** Runs `step` each frame while rows are leaving or growing, then `done`; the person's own scroll or press ends the steps. */
	function whileMoving(list: HTMLElement, step: () => void, done: () => void) {
		let frame = 0;
		const until = performance.now() + MOVING_MS;
		let holding = true;
		const letGo = () => { holding = false; };
		for (const type of TAKES_OVER) list.addEventListener(type, letGo, { passive: true });
		release = () => {
			cancelAnimationFrame(frame);
			for (const type of TAKES_OVER) list.removeEventListener(type, letGo);
			release = () => {};
		};
		const next = () => {
			if (holding) step();
			if (performance.now() < until && list.querySelector('li[inert], li[data-key][style*="overflow"]')) { frame = requestAnimationFrame(next); return; }
			// One frame more: a menu whose row has gone closes in it.
			frame = requestAnimationFrame(() => { release(); done(); });
		};
		frame = requestAnimationFrame(next);
	}

	return {
		motion,
		/** The person moved, finished or answered this task: the read that shows it, and its Undo, are theirs. */
		own(key: string) { mine = key; },
		/** Call before the list redraws; `kept` says whether the open item is still the same one once it has. */
		take(tasks: readonly ActivityQueueItem[], showing: boolean, kept: () => boolean) {
			release();
			const before = drawn;
			drawn = new Map([...tasks.filter((item) => !isLater(item)), ...tasks.filter(isLater)].map((item) => [item.key, isLater(item)]));
			motion.hidden.clear();
			motion.live = showing && before.size > 0;
			const list = scroller();
			if (!list) return;
			const theirs = mine !== null && before.get(mine) !== drawn.get(mine);
			const stays = (key: string) => drawn.has(key) && drawn.get(key) === before.get(key);
			let find = openRow;
			let row = openRow();
			let focused: string | null = null;
			if (showing && !theirs) {
				const { top, bottom } = list.getBoundingClientRect();
				const all = rows();
				const seen = all.filter((el) => topOf(el) >= top && topOf(el) < bottom);
				const open = seen.find((el) => row && el.contains(row));
				const held = [...(open ? [open] : []), ...seen].find((el) => stays(el.dataset.key!));
				if (held) {
					const key = held.dataset.key!;
					row = held;
					find = () => rowOf(key);
				}
				const above = all.filter((el) => el.getBoundingClientRect().bottom <= top).map((el) => el.dataset.key!);
				const last = above.findLast(stays);
				for (const key of above) motion.hidden.add(key);
				if (last) for (const key of [...drawn.keys()].slice(0, [...drawn.keys()].indexOf(last))) motion.hidden.add(key);
				const at = focusedKey(list);
				if (at && !stays(at)) focused = at;
			}
			const top = row?.getClientRects().length ? topOf(row) : null;
			void tick().then(() => {
				// The rows have come and gone by now; opening or folding Later afterwards is the person's own.
				motion.hidden.clear();
				motion.live = false;
				const hold = () => {
					const after = top !== null && kept() ? find() : null;
					if (after) list.scrollTop += topOf(after) - top!;
				};
				hold();
				if (focused) refocus(focused, before);
				if (showing && !theirs) whileMoving(list, hold, () => { if (focused) refocus(focused, before); });
			});
		},
	};
}
