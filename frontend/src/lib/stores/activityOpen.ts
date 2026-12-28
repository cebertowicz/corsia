import { untrack } from 'svelte';
import { writable } from 'svelte/store';

/**
 * Another surface asks Activity to open. A plan's own and its direct children's decisions open as a tab in that lane,
 * so a plan asks only for what has no tab there: a row that is not a decision, such as a held reply, or a count of
 * decisions it cannot tie to itself (a deeper descendant's). The app switches to Activity; Activity opens the named
 * item once its list has it, then clears the request. `externalId` is null to open Activity on its top to-do.
 */
export const activityOpenRequest = writable<{ externalId: string | null } | null>(null);

export function openActivity(externalId: string | null = null): void {
	activityOpenRequest.set({ externalId });
}

/** Switch to Activity once per request; Activity clears it after opening the item. */
export function watchActivityOpenRequests(open: () => void): () => void {
	let last: object | null = null;
	return activityOpenRequest.subscribe((request) => {
		if (!request || request === last) return;
		last = request;
		untrack(open);
	});
}
