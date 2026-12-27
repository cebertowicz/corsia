/** The last counts and lists "Mistakes you corrected" read, kept while the app is open so a later visit draws at once. */
import { user } from '$lib/stores/auth';
import type { MeasurementScope } from '$lib/stores/measurement';
import { dropReturn, type Flags } from './correctedMistakesRead';
import type { Counts, ListId, Page } from './correctedPoints';

export type Shown = { counts: Counts; scope: MeasurementScope; key: string };
/** One project and agent. */
export const keyFor = (scope: MeasurementScope) => `${scope.project}:${scope.agent ?? 'none'}`;

const counts = new Map<string, Shown>();
const lists = new Map<string, Page>();
export const countsKept = (key: string) => counts.get(key) ?? null;
export const keepCounts = (shown: Shown) => counts.set(shown.key, shown);
export const keepList = (key: string, id: ListId, page: Page) => lists.set(`${key}:${id}`, page);
/** The kept rows of each list in `open`. */
export function listsKept(key: string, open: Flags) {
	const found: Partial<Record<ListId, Page>> = {};
	for (const id of Object.keys(open) as ListId[]) {
		const page = open[id] ? lists.get(`${key}:${id}`) : undefined;
		if (page) found[id] = page;
	}
	return found;
}

let person: string | undefined;
// Signing out does not reload the page, so what was kept goes when someone else signs in.
user.subscribe((signed) => {
	if (!signed || signed.id === person) return;
	if (person) { counts.clear(); lists.clear(); dropReturn(); }
	person = signed.id;
});
