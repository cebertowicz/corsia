/**
 * What a press on a plan's decision row or count found, said in the pressed control's own place so nothing below it
 * moves: its row (`slot` is the row's id, at `index` among the rows) or the decision count (`COUNT_SLOT`). A row whose
 * decision left the queue keeps its place, holding the note, and the note clears with the next read of the queue the
 * rows come from. Create it while a component initializes: it watches that queue for as long as the component lives.
 */
import { get, type Readable } from 'svelte/store';
import { untrack } from 'svelte';
import type { AttentionQueue, AttentionQueueItem } from '$lib/api/attentionQueue';

export const COUNT_SLOT = '';

export interface DecisionSlot {
	id: string;
	item: AttentionQueueItem | null;
}

export function createDecisionNote(queue: Readable<AttentionQueue>, rows: () => AttentionQueueItem[]) {
	let note = $state<{ slot: string; index: number; text: string; queueRead: AttentionQueue } | null>(null);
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
				if (note && note.queueRead !== read) note = null;
			});
		}),
	);
	return {
		get slots() { return slots; },
		/** The note's text for this slot, if the note is there. */
		at(slot: string): string | null { return note?.slot === slot ? note.text : null; },
		show(slot: string, index: number, text: string): void { note = { slot, index, text, queueRead: get(queue) }; },
		clear(): void { note = null; },
	};
}
