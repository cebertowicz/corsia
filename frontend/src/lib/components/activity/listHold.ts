import { tick } from 'svelte';
import type { ActivityQueueItem } from '$lib/api/activityQueue';
import { isLater } from './activityPlace';

/** Rows above the held one: they come and go without motion, so nothing above it is still growing or closing. */
export interface StillRows { in: Set<string>; out: Set<string> }

/**
 * Keeps the person's place in the list when a read changes it under them. In Your tasks the row held is the open one
 * when they can see it, else the first row in view that stays in its group; it sits at the same height afterwards.
 * Rows below it move as usual. A change the person made themselves plays in full and holds only the open row, as
 * Notifications does.
 */
export function createListHold(scroller: () => HTMLElement | undefined) {
	const still: StillRows = { in: new Set(), out: new Set() };
	/** Each task's group (true: Later) in the order drawn: Today, then Later. */
	let drawn = new Map<string, boolean>();
	let mine: string | null = null;

	const rows = () => [...(scroller()?.querySelectorAll<HTMLElement>('li[data-key]:not([inert])') ?? [])];
	const openRow = () => scroller()?.querySelector<HTMLElement>('[data-activity-row][aria-current="true"]') ?? null;
	const topOf = (el: HTMLElement) => el.getBoundingClientRect().top;

	function above(order: Map<string, boolean>, key: string): string[] {
		const keys = [...order.keys()];
		return keys.slice(0, Math.max(0, keys.indexOf(key)));
	}

	return {
		still,
		/** The person moved, finished or answered this task: the read that shows it, and its Undo, are theirs. */
		own(key: string) { mine = key; },
		/** Call before the list redraws; `kept` says whether the open item is still the same one once it has. */
		take(tasks: readonly ActivityQueueItem[], showing: boolean, kept: () => boolean) {
			const before = drawn;
			drawn = new Map([...tasks.filter((item) => !isLater(item)), ...tasks.filter(isLater)].map((item) => [item.key, isLater(item)]));
			still.in.clear();
			still.out.clear();
			const list = scroller();
			if (!list) return;
			const theirs = mine !== null && before.get(mine) !== drawn.get(mine);
			let find = openRow;
			let row = openRow();
			if (showing && !theirs) {
				const { top, bottom } = list.getBoundingClientRect();
				const seen = rows().filter((el) => topOf(el) >= top && topOf(el) < bottom);
				const open = seen.find((el) => row && el.contains(row));
				const held = [...(open ? [open] : []), ...seen].find((el) => drawn.has(el.dataset.key!) && drawn.get(el.dataset.key!) === before.get(el.dataset.key!));
				if (held) {
					const key = held.dataset.key!;
					row = held;
					find = () => rows().find((el) => el.dataset.key === key) ?? null;
					for (const one of above(before, key)) still.out.add(one);
					for (const one of above(drawn, key)) still.in.add(one);
				}
			}
			const top = row?.getClientRects().length ? topOf(row) : null;
			void tick().then(() => {
				// The rows have come and gone by now; opening or folding Later afterwards plays in full.
				still.in.clear();
				still.out.clear();
				const after = top !== null && kept() ? find() : null;
				if (after) list.scrollTop += topOf(after) - top!;
			});
		},
	};
}
