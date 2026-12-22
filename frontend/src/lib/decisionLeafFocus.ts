import { get, writable, type Readable } from 'svelte/store';
import type { DecisionRead } from '$lib/api/attentionQueue';

/**
 * Where focus goes around a decision opened from a plan. A press on the plan (its row, or the decision count) opens
 * the decision's tab and asks its leaf to take focus, on its heading, once. Closing the tab from the leaf hands focus
 * back to the control that opened it.
 */
export interface DecisionOpen {
	threadId: string;
	externalId: string;
	/** What the press's read of the decision found, for the leaf to show. */
	result: DecisionRead;
	seq: number;
}

const request = writable<DecisionOpen | null>(null);
let seq = 0;

/** The open the plan just asked for, until the decision's leaf takes it. */
export const decisionOpenRequest: Readable<DecisionOpen | null> = { subscribe: request.subscribe };

export function requestDecisionOpen(threadId: string, externalId: string, result: DecisionRead): void {
	request.set({ threadId, externalId, result, seq: ++seq });
}

/** The leaf for this decision takes the open it was asked for: once per press, so a later re-select is quiet. */
export function takeDecisionOpen(threadId: string, externalId: string): DecisionOpen | null {
	const pending = get(request);
	if (!pending || pending.threadId !== threadId || pending.externalId !== externalId) return null;
	request.set(null);
	return pending;
}

const shown = (el: Element | null): el is HTMLElement =>
	el instanceof HTMLElement && el.isConnected && el.getClientRects().length > 0;

/**
 * Back to what opened the decision: its row while the plan still lists it, else the lane's decision count, else the
 * chat's composer. A phone's plan sheet is closed by then, so there it is the composer.
 */
export function returnDecisionFocus(threadId: string, externalId: string): void {
	if (typeof document === 'undefined') return;
	const marked = (attribute: 'decisionRow' | 'decisionCount', value: string) =>
		[...document.querySelectorAll<HTMLElement>(attribute === 'decisionRow' ? '[data-decision-row]' : '[data-decision-count]')]
			.filter((el) => el.dataset[attribute] === value);
	focusFirstShown([...marked('decisionRow', externalId), ...marked('decisionCount', threadId)]);
}

/** Focus the first of these the person can see, else the chat's composer. */
export function focusFirstShown(candidates: Element[]): void {
	if (typeof document === 'undefined') return;
	[...candidates, ...document.querySelectorAll('[role="textbox"][aria-label="Message CORSIA"]')]
		.find(shown)
		?.focus();
}
