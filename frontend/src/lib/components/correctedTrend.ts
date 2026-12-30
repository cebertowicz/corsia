/** What the trend under the breakdown says and draws, from the periods the read answers. */
import type { BarPoint, ChartBreak } from './measurementBarChart';
import { markText } from './measurementCostRate';
import { MIN_N, addDays, shortDate } from './measurementSize';
import { periodKey } from './correctedOverview';
import { num } from './correctedPoints';

export type Grain = 'days' | 'weeks';
/** One completed period. `end` is its last day; the first can start on a midweek day. `rows`: how many its list holds, one for each point. */
export type Period = { start: string; end: string; corrections: number; rows: number; outcomes: number };
export type Trend = {
	/** The day CORSIA first asked an agent to sort a correction. */
	since: string | null;
	periods: Period[];
	/** The first period when none has ended. */
	pending: { start: string; end: string } | null;
	/** Days from which corrections are recognized differently. */
	breaks: { on: string }[];
};

export const unitOf = (grain: Grain) => grain === 'days' ? 'day' as const : 'week' as const;
/** The latest window: four weeks, or seven days. */
const WINDOW: Record<Grain, number> = { weeks: 4, days: 7 };

export const span = (start: string, end: string) => start === end ? shortDate(start) : `${shortDate(start)} to ${shortDate(end)}`;
const rate = (corrections: number, outcomes: number) => (corrections / outcomes).toFixed(2);

export function heading(trend: Trend | null, grain: Grain): string {
	const range = trend?.periods.length ? `, ${span(trend.periods[0].start, trend.periods[trend.periods.length - 1].end)}` : '';
	return `Corrections listed here per accepted outcome${range}, by ${unitOf(grain)}`;
}
export const keptLine = (grain: Grain) => `Covers only corrections still kept: deleting a chat or a document lowers past ${unitOf(grain)}s too.`;
export const caption = (grain: Grain) => `Each correction still kept is counted once. Lower is better. n is accepted outcomes per ${unitOf(grain)}.`;

/** Said in place of the chart, or null when there is one to draw. */
export function noChart(trend: Trend, grain: Grain): string | null {
	if (!trend.periods.length) {
		const first = trend.pending;
		return first ? `The first bar covers ${span(first.start, first.end)} and is drawn when that ${unitOf(grain)} ends.` : null;
	}
	if (trend.periods.every((period) => !period.outcomes)) return `No outcomes accepted since ${shortDate(trend.periods[0].start)}, so there is no rate to show.`;
	return null;
}

const sum = (periods: Period[], pick: 'corrections' | 'outcomes') => periods.reduce((total, period) => total + period[pick], 0);
const countOf = (count: number, word: string) => `${num(count)} ${count === 1 ? word : `${word}s`}`;
/** Both counts behind a window's rate. */
const behind = (periods: Period[]) => `${countOf(sum(periods, 'corrections'), 'correction')}, ${countOf(sum(periods, 'outcomes'), 'outcome')}`;
/** The first days of a period, up to the day a change came. */
const daysIn = (start: string, last: string) => start === last ? shortDate(start) : addDays(start, 1) === last ? `${shortDate(start)} and ${shortDate(last)}` : span(start, last);

/** `rate` is drawn in bold before `text`; null when the sentence has no figure. */
export function figure(trend: Trend, grain: Grain): { rate: string | null; text: string } {
	const firstAsked = trend.since;
	if (!firstAsked || !trend.periods.length) return { rate: null, text: '' };
	const size = WINDOW[grain] * (grain === 'weeks' ? 7 : 1);
	const end = trend.periods[trend.periods.length - 1].end;
	const latestFrom = addDays(end, 1 - size);
	const previousFrom = addDays(latestFrom, -size);
	const previousTo = addDays(latestFrom, -1);
	const latest = trend.periods.filter((period) => period.end >= latestFrom);
	const previous = trend.periods.filter((period) => period.end >= previousFrom && period.end < latestFrom);
	const before = span(previousFrom, previousTo);
	// A break on or before the first day recorded has nothing before it to differ from.
	const breaks = trend.breaks.map((mark) => mark.on).filter((on) => on > firstAsked && on <= end).sort();
	// One inside the latest window: the figure is counted from the period its mark is drawn on.
	const within = breaks.filter((on) => on > latestFrom).pop();
	const from = within ? periodHolding(trend, within)?.start : undefined;
	const counted = from ? trend.periods.filter((period) => period.start >= from) : latest;
	const shown = span(from ?? (latestFrom > firstAsked ? latestFrom : firstAsked), end);
	const n = sum(counted, 'outcomes');
	// A change that came after the first day counted leaves the days up to it on the other side of it.
	const since = !from ? '' : ` Counted from ${shortDate(from)}. Figures before ${within! > from
		? `${shortDate(within!)} can’t be compared with later ones, and this one includes ${daysIn(from, addDays(within!, -1))}.`
		: `${shortDate(from)} can’t be compared with these.`}`;
	if (n < MIN_N) return { rate: null, text: `Fewer than ${MIN_N} accepted outcomes from ${shown}, so there is no figure.${since}` };
	const value = rate(sum(counted, 'corrections'), n);
	const lead = `corrections per accepted outcome, ${shown} (${behind(counted)}).`;
	if (since) return { rate: value, text: `${lead}${since}` };
	// A break between the windows is said before any other reason not to show the window before.
	const broken = breaks.find((on) => on > previousFrom);
	if (broken) return { rate: value, text: `${lead} ${before} is not shown beside it: figures before ${shortDate(broken)} can’t be compared with these.` };
	if (previousFrom < firstAsked) return { rate: value, text: `${lead} Corrections are recorded from ${shortDate(firstAsked)}, so there is no earlier figure.` };
	const had = sum(previous, 'outcomes');
	if (had < MIN_N) return { rate: value, text: `${lead} ${before} had ${countOf(had, 'accepted outcome')}, and a figure needs ${MIN_N}.` };
	return { rate: value, text: `${lead} ${before}: ${rate(sum(previous, 'corrections'), had)} (${behind(previous)}).` };
}

export function bars(trend: Trend): BarPoint[] {
	return trend.periods.map((period) => ({ start: period.start, value: period.outcomes ? period.corrections / period.outcomes : null, n: period.outcomes, ma: null }));
}

const periodHolding = (trend: Trend, day: string) => trend.periods.find((period) => day >= period.start && day <= period.end);
const BREAK_REASON = 'corrections recognized differently';
/** The chart's `breaks`: a line before the period the day falls in, worded as Cost words its own. The chart draws none before its first bar. */
export function breaksOf(trend: Trend, grain: Grain): ChartBreak[] {
	return trend.breaks.flatMap(({ on }) => {
		const period = periodHolding(trend, on);
		return period ? [{ before: period.start, text: markText({ reason: BREAK_REASON, date: on, period: period.start }, grain) }] : [];
	});
}

/**
 * `note`: said under the dates of the period counting began inside, whose outcomes are only those from that day.
 * `few`: said of a rate from too few outcomes, beside it or, on a phone, under the dates.
 */
export type TableRow = { start: string; label: string; corrections: number; rows: number; outcomes: number; perOutcome: string; few: string | null; note: string | null };
export function tableRows(trend: Trend, grain: Grain): TableRow[] {
	// A day is its own first day; a week begins on Monday.
	const firstAsked = trend.since;
	const midPeriod = !!firstAsked && grain === 'weeks' && new Date(`${firstAsked}T00:00:00Z`).getUTCDay() !== 1;
	return trend.periods.map((period) => {
		const few = period.outcomes && period.outcomes < MIN_N ? `fewer than ${MIN_N} outcomes` : null;
		return {
			start: period.start, label: span(period.start, period.end), corrections: period.corrections, rows: period.rows, outcomes: period.outcomes, few,
			note: midPeriod && period.start <= firstAsked && firstAsked <= period.end ? `This week is counted from ${shortDate(firstAsked)}, so it has fewer outcomes here than in Outcomes.` : null,
			perOutcome: !period.outcomes ? '–' : `${rate(period.corrections, period.outcomes)}${few ? `, ${few}` : ''}`,
		};
	});
}
/** The same cell where accepted outcomes has no column of its own. */
export const narrowPerOutcome = (row: TableRow) => !row.outcomes ? '–' : `${rate(row.corrections, row.outcomes)}, n\u00a0${num(row.outcomes)}`;

export const disclosureText = (grain: Grain, open: boolean) => `${open ? 'Hide' : 'Show'} corrections by ${unitOf(grain)}`;
/** What the opened table is called when spoken: what it holds, not the button that closes it. */
export const periodsName = (grain: Grain) => `Corrections by ${unitOf(grain)}`;

/** Whether this chart still has the period with rows to open. */
export const hasPeriod = (trend: Trend, grain: Grain, id: string) => trend.periods.some((period) => period.rows && periodKey(grain, period.start) === id);
