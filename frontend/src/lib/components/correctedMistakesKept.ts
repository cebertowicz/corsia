/** The last counts and lists "Mistakes you corrected" read, kept while the app is open so a later visit draws at once. */
import { user } from '$lib/stores/auth';
import type { MeasurementScope } from '$lib/stores/measurement';
import { dropReturn, type Flags } from './correctedMistakesRead';
import type { Page } from './correctedPoints';
import type { Overview } from './correctedOverview';
import type { Grain, Trend } from './correctedTrend';

/** `grain`: the page's when the counts were read, which the words on each group's recent points follow. */
export type Shown = { counts: Overview; scope: MeasurementScope; key: string; grain: Grain };
/** The periods last read, with the grain and selection they were read for. */
export type ShownTrend = { trend: Trend; grain: Grain; key: string };
/** One project and agent. */
export const keyFor = (scope: MeasurementScope) => `${scope.project}:${scope.agent ?? 'none'}`;

const counts = new Map<string, Shown>();
const lists = new Map<string, Page>();
const trends = new Map<string, ShownTrend>();
export const countsKept = (key: string) => counts.get(key) ?? null;
export const keepCounts = (shown: Shown) => counts.set(shown.key, shown);
export const keepList = (key: string, id: string, page: Page) => lists.set(`${key}:${id}`, page);
export const trendKept = (key: string, grain: Grain) => trends.get(`${key}:${grain}`) ?? null;
export const keepTrend = (shown: ShownTrend) => trends.set(`${shown.key}:${shown.grain}`, shown);
/** The kept rows of each list in `open`. */
export function listsKept(key: string, open: Flags) {
	const found: Record<string, Page | undefined> = {};
	for (const id of Object.keys(open)) {
		const page = open[id] ? lists.get(`${key}:${id}`) : undefined;
		if (page) found[id] = page;
	}
	return found;
}

let person: string | undefined;
// Signing out does not reload the page, so what was kept goes when someone else signs in.
user.subscribe((signed) => {
	if (!signed || signed.id === person) return;
	if (person) { counts.clear(); lists.clear(); trends.clear(); dropReturn(); }
	person = signed.id;
});
