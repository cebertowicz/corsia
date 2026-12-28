import { get as getStoreValue, writable } from 'svelte/store';

export const inFlightDecisionAttempts = writable(new Map<string, symbol>());

export function failureLeaseIds(leases: { id: string }[], failedId: string): Set<string> {
	return new Set([...leases.map((lease) => lease.id), failedId]);
}

export function hasNewLease(leases: { id: string }[], existingIds: Set<string>): boolean {
	return leases.some((lease) => !existingIds.has(lease.id));
}

/** A held Enter, the one key a browser presses a button with again on each repeat, is one press until it is let go. */
export function pressOnce(): void {
	const stop = (event: KeyboardEvent) => { if (event.repeat && event.key === 'Enter') event.preventDefault(); };
	document.addEventListener('keydown', stop, true);
	document.addEventListener('keyup', () => document.removeEventListener('keydown', stop, true), { capture: true, once: true });
}

export function claimDecision(leaseId: string): symbol | null {
	const attempt = Symbol(leaseId);
	let claimed = false;
	inFlightDecisionAttempts.update((current) => {
		if (current.has(leaseId)) return current;
		const next = new Map(current);
		next.set(leaseId, attempt);
		claimed = true;
		return next;
	});
	return claimed ? attempt : null;
}

export function isCurrentDecision(leaseId: string, attempt: symbol): boolean {
	return getStoreValue(inFlightDecisionAttempts).get(leaseId) === attempt;
}

export function releaseDecision(leaseId: string, attempt: symbol): void {
	inFlightDecisionAttempts.update((current) => {
		if (current.get(leaseId) !== attempt) return current;
		const next = new Map(current);
		next.delete(leaseId);
		return next;
	});
}
