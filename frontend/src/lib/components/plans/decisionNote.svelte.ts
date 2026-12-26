/**
 * What a press on a plan's decision row or count found, said in the pressed control's own place so nothing below it
 * moves: its row (`slot` is the row's id, at `index` among the rows) or the decision count (`COUNT_SLOT`). A row whose
 * decision left the queue keeps its place, holding the note. A "couldn't open" note clears with the next read of the
 * queue the rows come from; a note shown for a decision that no longer needs the person (`show`'s `untilListChanges`)
 * stays until a later read finds a different list of waiting decisions, the next press, or a change of chat. Create
 * it while a component initializes: it watches that queue for as long as the component lives.
 *
 * Focus follows the place, not the control: a press that leaves a note keeps focus on the slot that now holds it, and a
 * slot that holds focus and leaves hands it to what takes its place (the row now there, else the count, else the
 * composer), as closing a decision's tab does. `root` is the element the rows and count are drawn in.
 */
import { get, type Readable } from 'svelte/store';
import { tick, untrack } from 'svelte';
import type { AttentionQueue, AttentionQueueItem } from '$lib/api/attentionQueue';
import { focusFirstShown } from '$lib/decisionLeafFocus';

export const COUNT_SLOT = '';

export interface DecisionSlot {
	id: string;
	item: AttentionQueueItem | null;
}

const lost = () => !document.activeElement || document.activeElement === document.body;

export function createDecisionNote(
	queue: Readable<AttentionQueue>,
	rows: () => AttentionQueueItem[],
	root: () => HTMLElement | undefined = () => undefined,
) {
	let note = $state<{ slot: string; index: number; text: string; queueRead: AttentionQueue; ids: string[]; hold: boolean } | null>(null);
	/** The rows, with a row that left the queue on this press held in its place while its note shows. */
	const slots = $derived.by(() => {
		const out: DecisionSlot[] = rows().map((item) => ({ id: item.external_id, item }));
		const held = note;
		if (held && held.slot !== COUNT_SLOT && !out.some((slot) => slot.id === held.slot)) {
			out.splice(Math.min(held.index, out.length), 0, { id: held.slot, item: null });
		}
		return out;
	});
	$effect(() =>
		queue.subscribe((read) => {
			untrack(() => {
				if (!note || note.queueRead === read) return;
				// A held note ("no longer needs you") waits for a different list of waiting decisions, not the next read.
				if (note.hold && note.ids.length === read.items.length && note.ids.every((id, i) => id === read.items[i].external_id)) return;
				note = null;
			});
		}),
	);
	/** The rows and the count, as drawn, in order. */
	const drawn = () => [...(root()?.querySelectorAll<HTMLElement>('[data-decision-row], [data-decision-count]') ?? [])];
	$effect.pre(() => {
		const ids = slots.map((slot) => slot.id);
		untrack(() => {
			const active = document.activeElement;
			const id = active instanceof HTMLElement ? active.dataset.decisionRow : undefined;
			const at = id === undefined || ids.includes(id) ? -1 : drawn().indexOf(active as HTMLElement);
			if (at >= 0) void tick().then(() => { if (lost()) focusFirstShown(drawn().slice(at)); });
		});
	});
	return {
		get slots() { return slots; },
		/** The note's text for this slot, if the note is there. */
		at(slot: string): string | null { return note?.slot === slot ? note.text : null; },
		show(slot: string, index: number, text: string, untilListChanges = false): void {
			const read = get(queue);
			note = { slot, index, text, queueRead: read, ids: read.items.map((item) => item.external_id), hold: untilListChanges };
		},
		clear(): void { note = null; },
		/** After a press that opened nothing: focus, if it fell to the page, goes to the pressed slot's place. */
		async keepFocus(slot: string): Promise<void> {
			await tick();
			if (!lost()) return;
			drawn().find((el) => (slot === COUNT_SLOT ? el.dataset.decisionCount !== undefined : el.dataset.decisionRow === slot))?.focus();
		},
	};
}
