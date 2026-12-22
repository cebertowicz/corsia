import { afterEach, describe, expect, it } from 'vitest';
import { mount, unmount } from 'svelte';
import MeasurementBarChart from './MeasurementBarChart.svelte';
import { TOO_FEW, alignmentDesktop } from './measurementAlignmentChart';
import { desktopGeometry, niceAxis, phoneGeometry, type BarPoint, type ChartGeometry } from './measurementBarChart';

let component: Record<string, unknown> | null = null;
let host: HTMLElement;

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host?.remove();
});

const period = (i: number) => new Date(Date.parse('2026-08-10T00:00:00Z') + i * 7 * 86_400_000).toISOString().slice(0, 10);
const point = (i: number, value: number | null, n = 100, ma: number | null = null): BarPoint => ({ start: period(i), value, n, ma });
const props = (points: BarPoint[]) => ({
	points, axisTitle: 'Hours of work per hour you spend', unit: 'week', averageName: '4-week moving average', minN: 20, minNText: 'fewer than 20 outcomes',
	caption: 'Estimated hours of work delivered divided by your engaged hours; higher is better. n is size-rated accepted outcomes per week.',
	ariaLabel: 'Hours of work per hour you spend, Aug 10 to Oct 4', tickFormat: (v: number, d: number) => v.toFixed(d), valueFormat: (v: number) => v.toFixed(0),
});
function render(points: BarPoint[]): HTMLElement {
	host = document.createElement('div');
	document.body.appendChild(host);
	component = mount(MeasurementBarChart, { target: host, props: props(points) });
	return host.querySelector('.chart') as HTMLElement;
}
const texts = (root: Element, cls: string) => [...root.querySelectorAll(`text.${cls}`)].map((n) => n.textContent);

describe('MeasurementBarChart', () => {
	it('aligns a version mark with its weekly bar on both layouts', () => {
		host = document.createElement('div');
		document.body.appendChild(host);
		component = mount(MeasurementBarChart, { target: host, props: { ...props([point(0, 8), point(1, 12)]), marks: [{ index: 1, label: 'Version starts' }] } });
		for (const layout of ['.mob', '.dsk']) {
			const svg = host.querySelector(`${layout} svg`)!;
			const bar = svg.querySelectorAll('rect.bar')[1];
			const mark = svg.querySelector('line.version-mark')!;
			const center = Number(bar.getAttribute('x')) + Number(bar.getAttribute('width')) / 2;
			// Geometry rounds the bar's x and width independently to a tenth of a pixel.
			expect(Math.abs(Number(mark.getAttribute('x1')) - center)).toBeLessThanOrEqual(0.15);
			// Value labels and their halos paint over the mark, keeping text readable.
			expect(mark.compareDocumentPosition(svg.querySelector('text.vl')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
		}
	});

	it('keeps small axis ticks distinct', () => {
		const chart = render([point(0, 0.02)]);
		const ticks = texts(chart.querySelector('.dsk svg')!, 'tk');
		expect(new Set(ticks).size).toBe(ticks.length);
	});

	it('labels a weekly calendar date without shifting to the previous day', () => {
		const chart = render([{ start: '2026-11-02', value: 8, n: 20, ma: null }]);
		for (const layout of ['.mob', '.dsk']) {
			const svg = chart.querySelector(`${layout} svg`)!;
			expect(texts(svg, 'xl')).toEqual(['2']);
			expect(texts(svg, 'xm')).toEqual(['Nov']);
		}
	});

	it('keeps a single digit upright on the phone chart', () => {
		const chart = render([point(0, 8, 50), point(1, 12, 50)]);
		const labels = chart.querySelectorAll('.mob svg text.vl');
		expect(labels[0].textContent).toBe('8');
		expect(labels[0].hasAttribute('transform')).toBe(false);
		expect(labels[1].getAttribute('transform')).toMatch(/^rotate\(-90 /);
	});

	it('draws axis title, ticks, a zero baseline, a value on every bar, the n row and a caption', () => {
		const chart = render([point(0, 30, 50), point(1, 45, 80), point(2, 92, 1349)]);
		const phone = chart.querySelector('.mob svg')!;
		expect(texts(phone, 'at')).toEqual(['Hours of work per hour you spend']);
		expect(texts(phone, 'tk')).toEqual(['0', '25', '50', '75', '100']);
		expect(phone.querySelectorAll('line.zero')).toHaveLength(1);
		expect(texts(phone, 'vl')).toEqual(['30', '45', '92']);
		expect(texts(phone, 'nn')).toEqual(['n', '50', '80', '1,349']);
		expect(phone.querySelectorAll('rect.bar')).toHaveLength(3);
		expect(phone.querySelector('rect.bar.cur')).not.toBeNull();
		expect(chart.querySelector('figcaption')?.textContent).toContain('higher is better');
		expect(chart.querySelector('.lg')?.textContent).toContain('One week');
		expect(chart.querySelector('.lg')?.textContent).not.toContain('Hollow bar');
		// Phone labels are rotated; the desktop chart keeps them level.
		expect(phone.querySelector('text.vl')?.getAttribute('transform')).toMatch(/^rotate\(-90 /);
		expect(chart.querySelector('.dsk svg text.vl')?.getAttribute('transform')).toBeNull();
	});

	it('draws a bar under the minimum n hollow, labelled low n, and cuts a taller one at the axis', () => {
		const chart = render([point(0, 40, 90), point(1, 41, 90), point(2, 200, 5)]);
		const phone = chart.querySelector('.mob svg')!;
		expect(phone.querySelectorAll('rect.bar.low')).toHaveLength(1);
		expect(texts(phone, 'lo')).toEqual(['low n']);
		expect(texts(phone, 'vl')).toEqual(['40', '41', '200']);
		expect(phone.querySelector('path.brk')).not.toBeNull();
		expect(chart.querySelector('.lg')?.textContent).toContain('Hollow bar: fewer than 20 outcomes (low n); a bar taller than the axis is cut at the top and keeps its value');
		// The axis is scaled to the bars at or above the minimum (41 needs 60), not to the 200 bar.
		expect(texts(phone, 'tk').at(-1)).toBe('60');
	});

	it('labels a withheld period that has n above 0 as too few, under its own n on one line, never as no data', () => {
		const chart = render([point(0, 30, 40), point(1, null, 5), point(2, null, 0), point(3, 50, 12)]);
		for (const g of ['.mob svg', '.dsk svg']) {
			const svg = chart.querySelector(g)!;
			expect(svg.querySelectorAll('rect.bar')).toHaveLength(2);
			expect(texts(svg, 'lo')).toEqual(['too few', 'low n']);
			expect(texts(svg, 'nn')).toEqual(['n', '40', '5', '0', '12']);
			expect(new Set([...svg.querySelectorAll('text.nn')].map((n) => n.getAttribute('y'))).size).toBe(1);
		}
		expect(chart.querySelector('.lg')?.textContent).toContain('too few');
		// Each state label starts at its own bar's x and reads downward on the phone.
		const phone = chart.querySelector('.mob svg')!;
		const xs = [...phone.querySelectorAll('text.nn')].slice(1).map((n) => Number(n.getAttribute('x')));
		const states = [...phone.querySelectorAll('text.lo')];
		expect(states.map((n) => n.getAttribute('transform'))).toEqual([expect.stringMatching(/^rotate\(90 /), expect.stringMatching(/^rotate\(90 /)]);
		expect(states.map((n) => Number(n.getAttribute('x')))).toEqual([xs[1] - 3.5, xs[3] - 3.5]);
	});

	it('writes desktop states downward only when two of them would run together', () => {
		const drawn = (g: ChartGeometry) => ({ height: g.height, labels: g.items.flatMap((item) => (item.kind === 'text' && item.cls === 'lo' ? [item] : [])) });
		const states = (points: BarPoint[], width: number, missingText?: string) => drawn(desktopGeometry({ ...props(points), missingText }, width));
		// Across the page a downward label takes one line of text; a horizontal one takes its own length.
		const smallestGap = (labels: ReturnType<typeof states>['labels']) => {
			const boxes = labels.map(({ x, text, rotate }) => {
				const half = text.length * 0.53 * 8.5 / 2;
				return rotate ? { left: x, right: x + 8.5 } : { left: x - half, right: x + half };
			});
			return Math.min(...boxes.slice(1).map((box, i) => box.left - boxes[i].right));
		};
		const row = (count: number, at: (i: number) => BarPoint) => Array.from({ length: count }, (_, i) => at(i));
		// Days draws 14 completed days and today; a workflow trend draws one bar a week.
		const lowDays = row(15, (i) => point(i, 5, 3));
		const lowDaysAndToday = row(15, (i) => ({ ...point(i, 5, 3), partial: i === 14 }));
		const withheld = (count: number) => row(count, (i) => point(i, null, 3));
		// The alignment chart on the same page follows the same rule: 14 days too few, and today.
		const alignment = (width: number) => drawn(alignmentDesktop(Array.from({ length: 15 }, (_, i) => ({ start: period(i), n: 3, shares: null, issue: TOO_FEW, partial: i === 14 })), 'Share of answered decisions', width));

		// Overlapping, touching, and only a word space apart.
		for (const tight of [states(withheld(12), 560, 'not recorded'), states(withheld(15), 560), alignment(560)]) {
			expect(tight.labels.length).toBeGreaterThan(1);
			expect(tight.labels.every((label) => label.rotate?.deg === 90)).toBe(true);
			expect(smallestGap(tight.labels)).toBeGreaterThanOrEqual(6);
			// The chart grows to hold the longest word, so none is cut off at the bottom.
			expect(Math.max(...tight.labels.map((label) => label.y + label.text.length * 0.53 * 8.5))).toBeLessThanOrEqual(tight.height);
		}

		// With room between them the labels stay horizontal and the chart keeps its height; today's own label is short enough not to turn its neighbours.
		const plain = states(row(15, (i) => point(i, 5)), 560).height;
		for (const roomy of [states(lowDays, 560), states(lowDaysAndToday, 560), states(withheld(12), 1100, 'not recorded'), states(withheld(15), 1100), alignment(1100)]) {
			expect(roomy.labels.every((label) => !label.rotate && label.anchor === 'middle')).toBe(true);
			expect(smallestGap(roomy.labels)).toBeGreaterThanOrEqual(6);
			expect(roomy.height).toBe(plain);
		}
	});

	it('distinguishes unrecorded workflow values from values withheld for small samples', () => {
		const geometry = phoneGeometry({ ...props([point(0, null, 1)]), missingText: 'not recorded' });
		expect(geometry.items.some((item) => item.kind === 'text' && item.text === 'not recorded')).toBe(true);
	});

	it('draws the moving average only for periods whose window is inside the data, and haloes the labels', () => {
		const chart = render([point(0, 30), point(1, 31), point(2, 32), point(3, 33, 100, 31.5), point(4, 34, 100, 32.5)]);
		const phone = chart.querySelector('.mob svg')!;
		expect(phone.querySelector('polyline.ma')?.getAttribute('points')?.split(' ')).toHaveLength(2);
		expect(chart.querySelector('.lg')?.textContent).toContain('4-week moving average');
		// Labels follow the line in the DOM so the line never strikes through them.
		const order = [...phone.children].map((n) => (n.getAttribute('class') ?? '').split(' ')[0]);
		expect(order.indexOf('ma')).toBeLessThan(order.lastIndexOf('vl'));
		const none = render([point(0, 30), point(1, 31)]);
		expect(none.querySelector('polyline.ma')).toBeNull();
		expect(none.querySelector('.lg')?.textContent).not.toContain('moving average');
	});

	it('breaks the moving average at a period with none, so the line never bridges the gap or falls to zero', () => {
		const chart = render([point(0, 30, 100, 30), point(1, 31, 100, 31), point(2, 32, 100, null), point(3, 33, 100, 33), point(4, 34, 100, 34), point(5, 35, 100, null), point(6, 36, 100, 36)]);
		for (const view of ['.mob svg', '.dsk svg']) {
			const svg = chart.querySelector(view)!;
			expect([...svg.querySelectorAll('polyline.ma')].map((line) => line.getAttribute('points')?.split(' ').length)).toEqual([2, 2]);
			expect(svg.querySelectorAll('circle.ma')).toHaveLength(1);
			// Nothing on the line sits at the baseline, where a null read as zero would put it.
			const baseline = Number(svg.querySelector('line.zero')!.getAttribute('y1'));
			expect([...svg.querySelectorAll('polyline.ma')].flatMap((line) => line.getAttribute('points')!.split(' ')).every((xy) => Number(xy.split(',')[1]) < baseline - 5)).toBe(true);
		}
	});

	it('names the average in the legend and the screen-reader table, with none where the server served none', () => {
		const chart = render([point(0, 30, 100, null), point(1, 31, 100, 30.5), point(2, null, 0, null)]);
		expect(chart.querySelector('.lg')?.textContent).toContain('4-week moving average');
		const rows = [...chart.querySelectorAll('table.sr-only tr')].map((row) => [...row.querySelectorAll('th, td')].map((cell) => cell.textContent));
		expect(rows[0]).toEqual(['Week starting', 'Hours of work per hour you spend', 'n', '4-week moving average']);
		expect(rows.slice(1).map((cells) => cells[3])).toEqual(['none', '31', 'none']);
		const none = render([point(0, 30), point(1, 31)]);
		expect(none.querySelector('table.sr-only thead')?.textContent).not.toContain('moving average');
	});

	it('starts at the first recorded period and shows an unknown period with n 0 as no bar and no label, never a zero bar', () => {
		const chart = render([point(0, 30, 40), point(1, null, 0), point(2, null, 0), point(3, 50, 60)]);
		const phone = chart.querySelector('.mob svg')!;
		expect(phone.querySelectorAll('rect.bar')).toHaveLength(2);
		expect(texts(phone, 'lo')).toEqual([]);
		expect(chart.querySelector('.lg')?.textContent).not.toContain('too few');
		expect(texts(phone, 'vl')).toEqual(['30', '50']);
		expect(texts(phone, 'nn')).toEqual(['n', '40', '0', '0', '60']);
	});

	it('sizes the 393 px chart as the render does', () => {
		const spec = { points: [point(0, 30), point(1, 92)], axisTitle: 'x', tickFormat: (v: number) => String(v), valueFormat: (v: number) => String(v), minN: 20 };
		expect(phoneGeometry(spec).width).toBe(335);
		expect(Math.trunc(phoneGeometry(spec).height)).toBe(343);
		expect(desktopGeometry(spec).width).toBe(760);
		expect(desktopGeometry(spec, 1180).width).toBe(1180);
		expect(Math.trunc(desktopGeometry(spec).height)).toBe(249);
		expect(niceAxis(92)).toEqual({ step: 25, count: 4 });
	});

	it('reads every week to a screen reader with the same formatter as the bar label, never the raw number', () => {
		host = document.createElement('div');
		document.body.appendChild(host);
		component = mount(MeasurementBarChart, { target: host, props: { ...props([point(0, 429.7701192, 50), point(1, null, 3), point(2, 0.855, 10)]), valueFormat: (v: number) => v.toFixed(1) } });
		const rows = [...host.querySelectorAll('table.sr-only tbody tr')].map((tr) => [...tr.children].map((cell) => cell.textContent));
		expect(rows).toEqual([['2026-08-10', '429.8', '50'], ['2026-08-17', 'no value', '3'], ['2026-08-24', '0.9, fewer than 20 outcomes', '10']]);
		expect(host.textContent).not.toContain('429.77');
	});
});
