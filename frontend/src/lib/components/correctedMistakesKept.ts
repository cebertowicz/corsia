/** The last counts and periods "Mistakes you corrected" read, and the lists left open, kept while the app is open so a later visit draws at once. */
import { user } from '$lib/stores/auth';
import type { MeasurementScope } from '$lib/stores/measurement';
import { dropReturn } from './correctedMistakesRead';
import type { Page } from './correctedPoints';
import type { Overview } from './correctedOverview';
import type { Grain, Trend } from './correctedTrend';

/** `grain`: the page's when the counts were read, which the words on each group's recent points follow. */
export type Shown = { counts: Overview; scope: MeasurementScope; key: string; grain: Grain };
/** The periods last read, with the grain and selection they were read for. */
export type ShownTrend = { trend: Trend; scope: MeasurementScope; grain: Grain; key: string };
/** One project and agent. */
export const keyFor = (scope: MeasurementScope) => `${scope.project}:${scope.agent ?? 'none'}`;

const counts = new Map<string, Shown>();
/** The rows of the lists that were open when the person last left, all that a return draws. */
let left: { key: string; rows: Record<string, Page | undefined> } | null = null;
const trends = new Map<string, ShownTrend>();
export const countsKept = (key: string) => counts.get(key) ?? null;
export const keepCounts = (shown: Shown) => counts.set(shown.key, shown);
export const keepRows = (key: string, rows: Record<string, Page | undefined>) => { left = { key, rows }; };
export const rowsKept = (key: string) => left?.key === key ? left.rows : {};
export const trendKept = (key: string, grain: Grain) => trends.get(`${key}:${grain}`) ?? null;
export const keepTrend = (shown: ShownTrend) => trends.set(`${shown.key}:${shown.grain}`, shown);

let person: string | undefined;
// Signing out does not reload the page, so what was kept goes when someone else signs in.
user.subscribe((signed) => {
	if (!signed || signed.id === person) return;
	if (person) { counts.clear(); left = null; trends.clear(); dropReturn(); }
	person = signed.id;
});
