import { describe, expect, it } from 'vitest';
import { drawnBreaks } from './measurementBarChart';
import { addDays } from './measurementSize';
import { bars, breaksOf, caption, disclosureText, figure, heading, keptLine, narrowPerOutcome, noChart, periodsName, tableRows, type Period, type Trend } from './correctedTrend';

/** Weeks from Monday Nov 2, as the design's sample. */
const SAMPLE: [number, number][] = [[7, 18], [6, 22], [6, 24], [5, 25], [4, 21], [4, 27], [3, 24]];
const weeks = (values: [number, number][], from = '2026-11-02'): Period[] => values.map(([corrections, outcomes], index) => {
	const start = addDays(from, index * 7);
	return { start, end: addDays(start, 6), corrections, rows: corrections, outcomes };
});
const trend = (extra: Partial<Trend> = {}): Trend => ({ since: '2026-11-02', periods: weeks(SAMPLE), pending: null, breaks: [], ...extra });
/** Eight weeks, so both windows are after the first day. */
const eight = (values: [number, number][]) => trend({ since: '2026-11-02', periods: weeks(values) });

describe('the figure', () => {
	it('adds up as the sample does', () => {
		const rows = tableRows(trend(), 'weeks');
		expect(rows.reduce((sum, row) => sum + row.corrections, 0)).toBe(35);
		expect(figure(trend(), 'weeks')).toEqual({ rate: '0.16', text: 'corrections per accepted outcome, Nov 23 to Dec 20 (16 corrections, 97 outcomes). Corrections are recorded from Nov 2, so there is no earlier figure.' });
	});
	const full: [number, number][] = [[5, 20], [5, 20], [5, 20], [5, 20], [4, 25], [4, 25], [4, 25], [4, 25]];
	it('compares with the window before', () => {
		expect(figure(eight(full), 'weeks').text).toBe('corrections per accepted outcome, Nov 30 to Dec 27 (16 corrections, 100 outcomes). Nov 2 to Nov 29: 0.25 (20 corrections, 80 outcomes).');
	});
	it('says when the latest window is under 20 and when the window before is', () => {
		expect(figure(eight([...full.slice(0, 4), [1, 4], [1, 5], [1, 5], [1, 5]]), 'weeks')).toEqual({ rate: null, text: 'Fewer than 20 accepted outcomes from Nov 30 to Dec 27, so there is no figure.' });
		const thin = figure(eight([[2, 4], [2, 5], [2, 5], [2, 5], ...full.slice(4)]), 'weeks');
		expect(thin.text).toBe('corrections per accepted outcome, Nov 30 to Dec 27 (16 corrections, 100 outcomes). Nov 2 to Nov 29 had 19 accepted outcomes, and a figure needs 20.');
		expect(thin.rate).toBe('0.16');
	});
	it('does not compare across a break', () => {
		const text = figure({ ...eight(full), breaks: [{ on: '2026-11-30' }] }, 'weeks').text;
		expect(text).toBe('corrections per accepted outcome, Nov 30 to Dec 27 (16 corrections, 100 outcomes). Nov 2 to Nov 29 is not shown beside it: figures before Nov 30 can’t be compared with these.');
	});
	describe('with a break inside the latest window', () => {
		const inside = (values = full, on = '2026-12-16') => figure({ ...eight(values), breaks: [{ on }] }, 'weeks');
		it('counts from the period its line is drawn on, and says so', () => {
			const lead = 'corrections per accepted outcome, Dec 14 to Dec 27 (8 corrections, 50 outcomes).';
			// The change came on the Monday counting starts from, or later in that week.
			expect(inside(full, '2026-12-14')).toEqual({ rate: '0.16', text: `${lead} Counted from Dec 14. Figures before Dec 14 can’t be compared with these.` });
			const later = `${lead} Counted from Dec 14. Figures before`;
			expect(inside(full, '2026-12-15')).toEqual({ rate: '0.16', text: `${later} Dec 15 can’t be compared with later ones, and this one includes Dec 14.` });
			expect(inside(full, '2026-12-16')).toEqual({ rate: '0.16', text: `${later} Dec 16 can’t be compared with later ones, and this one includes Dec 14 and Dec 15.` });
			expect(inside(full, '2026-12-17')).toEqual({ rate: '0.16', text: `${later} Dec 17 can’t be compared with later ones, and this one includes Dec 14 to Dec 16.` });
		});
		it('has its own words under 20 accepted outcomes in that span', () => {
			const thin: [number, number][] = [...full.slice(0, 6), [1, 9], [1, 10]];
			const lead = 'Fewer than 20 accepted outcomes from Dec 14 to Dec 27, so there is no figure.';
			expect(inside(thin, '2026-12-14')).toEqual({ rate: null, text: `${lead} Counted from Dec 14. Figures before Dec 14 can’t be compared with these.` });
			expect(inside(thin, '2026-12-16')).toEqual({ rate: null, text: `${lead} Counted from Dec 14. Figures before Dec 16 can’t be compared with later ones, and this one includes Dec 14 and Dec 15.` });
		});
		it('is the reason said when another also applies', () => {
			const text = figure(trend({ breaks: [{ on: '2026-12-14' }] }), 'weeks').text;
			expect(text).toBe('corrections per accepted outcome, Dec 14 to Dec 20 (3 corrections, 24 outcomes). Counted from Dec 14. Figures before Dec 14 can’t be compared with these.');
			// Between the windows, with the window before starting before the first day.
			expect(figure(trend({ breaks: [{ on: '2026-11-23' }] }), 'weeks').text).toContain('Oct 26 to Nov 22 is not shown beside it: figures before Nov 23 can’t be compared with these.');
		});
	});
	it('reads seven days at a time on Days', () => {
		const days = Array.from({ length: 14 }, (_, index) => ({ start: addDays('2026-12-10', index), end: addDays('2026-12-10', index), corrections: 1, rows: 1, outcomes: index < 7 ? 5 : 6 }));
		expect(figure(trend({ since: '2026-12-01', periods: days }), 'days').text).toBe('corrections per accepted outcome, Dec 17 to Dec 23 (7 corrections, 42 outcomes). Dec 10 to Dec 16: 0.20 (7 corrections, 35 outcomes).');
		const one = days.map((day, index) => ({ ...day, corrections: index === 7 ? 1 : 0 }));
		expect(figure(trend({ since: '2026-12-01', periods: one }), 'days').text).toContain('(1 correction, 42 outcomes).');
	});
});

describe('what stands in for the chart', () => {
	it('names the first period before it ends', () => {
		expect(noChart(trend({ since: '2026-11-04', periods: [], pending: { start: '2026-11-04', end: '2026-11-08' } }), 'weeks')).toBe('The first bar covers Nov 4 to Nov 8 and is drawn when that week ends.');
		expect(noChart(trend({ periods: [], pending: { start: '2026-11-04', end: '2026-11-04' } }), 'days')).toBe('The first bar covers Nov 4 and is drawn when that day ends.');
	});
	it('says there is no rate when nothing was accepted, and draws "–" for each period', () => {
		const none = trend({ periods: weeks([[2, 0], [1, 0]]) });
		expect(noChart(none, 'weeks')).toBe('No outcomes accepted since Nov 2, so there is no rate to show.');
		expect(tableRows(none, 'weeks').map((row) => row.perOutcome)).toEqual(['–', '–']);
		expect(noChart(trend(), 'weeks')).toBeNull();
	});
	it('dates the no-outcomes sentence from the first drawn period of a longer history', () => {
		const periods = weeks(Array.from({ length: 12 }, () => [0, 0] as [number, number]), '2026-10-05');
		expect(noChart(trend({ since: '2025-01-01', periods }), 'weeks')).toBe('No outcomes accepted since Oct 5, so there is no rate to show.');
	});
});

describe('the chart and the table by period', () => {
	it('draws a rate a period, with n, and nothing for a period with no outcomes', () => {
		const points = bars(trend({ periods: weeks([[7, 14], [1, 0]]) }));
		expect(points).toEqual([{ start: '2026-11-02', value: 0.5, n: 14, ma: null }, { start: '2026-11-09', value: null, n: 0, ma: null }]);
	});
	it('breaks the chart before the period a day falls in, worded as Cost words its own', () => {
		expect(breaksOf(trend({ breaks: [{ on: '2026-11-18' }] }), 'weeks')).toEqual([{ before: '2026-11-16', text: 'corrections recognized differently, week of Nov 16' }]);
		const days = trend({ periods: ['2026-11-17', '2026-11-18'].map((day) => ({ start: day, end: day, corrections: 1, rows: 1, outcomes: 4 })), breaks: [{ on: '2026-11-18' }] });
		expect(breaksOf(days, 'days')).toEqual([{ before: '2026-11-18', text: 'corrections recognized differently, Nov 18' }]);
		expect(breaksOf(trend({ breaks: [{ on: '2027-02-01' }] }), 'weeks')).toEqual([]);
	});
	it('leaves a break in the first period to the chart, which draws no line before its first bar', () => {
		const first = trend({ breaks: [{ on: '2026-11-03' }] });
		expect(drawnBreaks(bars(first), breaksOf(first, 'weeks'))).toEqual([]);
	});
	it('says under the dates that the period counting began inside has fewer outcomes than the page', () => {
		const midweek = trend({ since: '2026-11-04', periods: weeks(SAMPLE).map((period, index) => index ? period : { ...period, start: '2026-11-04' }) });
		expect(tableRows(midweek, 'weeks').map((row) => row.note)).toEqual(['This week is counted from Nov 4, so it has fewer outcomes here than in Outcomes.', null, null, null, null, null, null]);
		expect(tableRows(trend(), 'weeks').every((row) => row.note === null)).toBe(true);
		const days = trend({ since: '2026-11-04', periods: [{ start: '2026-11-04', end: '2026-11-04', corrections: 1, rows: 1, outcomes: 4 }] });
		expect(tableRows(days, 'days')[0].note).toBeNull();
	});
	it('writes the cells, and puts n beside the rate where it has no column', () => {
		const [first, second] = tableRows(trend(), 'weeks');
		expect([first.label, first.perOutcome, first.few]).toEqual(['Nov 2 to Nov 8', '0.39, fewer than 20 outcomes', 'fewer than 20 outcomes']);
		// On a phone the words are a line under the dates, so the cell holds the rate and n alone.
		expect(narrowPerOutcome(first)).toBe('0.39, n\u00a018');
		expect(second.few).toBeNull();
		expect(narrowPerOutcome(second)).toBe('0.27, n\u00a022');
	});
	it('words itself by the unit', () => {
		expect(heading(trend(), 'weeks')).toBe('Corrections listed here per accepted outcome, Nov 2 to Dec 20, by week');
		expect(keptLine('days')).toContain('lowers past days too.');
		expect(caption('weeks')).toBe('Each correction still kept is counted once. Lower is better. n is accepted outcomes per week.');
		expect(caption('days')).toBe('Each correction still kept is counted once. Lower is better. n is accepted outcomes per day.');
		expect(disclosureText('days', false)).toBe('Show corrections by day');
		expect(disclosureText('weeks', true)).toBe('Hide corrections by week');
		expect(periodsName('weeks')).toBe('Corrections by week');
		expect(periodsName('days')).toBe('Corrections by day');
	});
});
