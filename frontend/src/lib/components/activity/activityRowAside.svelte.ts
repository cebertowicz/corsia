import { tick, untrack } from 'svelte';
import { createRowMenu } from '$lib/components/ui/rowMenu.svelte';
import type { ActivityQueueItem } from '$lib/api/activityQueue';
import { isLater, type SetAsideChoice } from './activityPlace';

export type RowAside = { openAt: (x: number, y: number, at: HTMLElement) => void };

/**
 * Set aside from a task row. Its own menu follows the app's row-menu pattern (long-press on touch, right-click,
 * Shift+F10 or the menu key) and opens that row's set-aside menu, so a phone needs no control on every row.
 */
export function createRowAside(options: {
	canAct: (item: ActivityQueueItem) => boolean;
	/** Each row's set-aside button (the list binds them), which draws the menu a row's own menu asks for. */
	asides: Record<string, RowAside | undefined>;
	list: () => HTMLElement | undefined;
	tasks: () => readonly ActivityQueueItem[];
	openKey: () => string | null;
	idOf: (key: string) => string;
	onSetAside: (item: ActivityQueueItem, choice: SetAsideChoice) => void | Promise<void>;
	/** A move is the person's own act: the rows that leave and arrive move. */
	onMotion: () => void;
}) {
	const rowMenu = createRowMenu<ActivityQueueItem>(options.canAct);
	const { asides } = options;
	const rowOf = (key: string) => document.getElementById(options.idOf(key));

	$effect(() => {
		const asked = rowMenu.open;
		if (!asked) return;
		untrack(() => {
			const row = rowOf(asked.item.key)?.querySelector<HTMLElement>('[data-activity-row]');
			rowMenu.close();
			if (row) asides[asked.item.key]?.openAt(asked.x, asked.y, row);
		});
	});

	/**
	 * A choice on a row: once the list is read again, a row that left its section hands focus to the row that took its
	 * place (the next, else the one before, else the Later toggle). A row that stayed (a refusal, or a day already past)
	 * keeps focus on its button. The open row is the view's to move on from, as after answering it.
	 */
	async function chose(item: ActivityQueueItem, choice: SetAsideChoice) {
		options.onMotion();
		const { key } = item;
		const wasOpen = key === options.openKey();
		const wasLater = isLater(item);
		const rows = [...(options.list()?.querySelectorAll<HTMLElement>('[data-activity-row]') ?? [])];
		const at = rows.findIndex((row) => row.closest('li')?.id === options.idOf(key));
		const next = rows[at + 1] ?? rows[at - 1] ?? null;
		// Back to Today keeps focus on the same item, now in Today.
		const nextId = choice === 'today' ? options.idOf(key) : next?.closest('li')?.id ?? null;
		await options.onSetAside(item, choice);
		if (wasOpen) return;
		await tick();
		const now = options.tasks().find((row) => row.key === key);
		if (now && isLater(now) === wasLater && choice !== 'today') {
			rowOf(key)?.querySelector<HTMLElement>('.rowaside')?.focus();
			return;
		}
		const target = (nextId ? document.getElementById(nextId)?.querySelector<HTMLElement>('[data-activity-row]') : null)
			?? options.list()?.querySelector<HTMLElement>('.later-group button');
		target?.focus();
	}

	return { rowMenu, chose };
}
