import { afterEach, describe, expect, it } from 'vitest';
import { mount, unmount } from 'svelte';
import MeasurementBarChart from './MeasurementBarChart.svelte';
import { desktopGeometry, niceAxis, phoneGeometry, type BarPoint } from './measurementBarChart';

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
function renderWith(extra: Record<string, unknown>, points: BarPoint[]): HTMLElement {
	host = document.createElement('div');
	document.body.appendChild(host);
	component = mount(MeasurementBarChart, { target: host, props: { ...props(points), ...extra } });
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

	it('draws a bar under the minimum n hollow, explained in the legend, and cuts a taller one at the axis', () => {
		const chart = render([point(0, 40, 90), point(1, 41, 90), point(2, 200, 5)]);
		const phone = chart.querySelector('.mob svg')!;
		expect(phone.querySelectorAll('rect.bar.low')).toHaveLength(1);
		expect(texts(phone, 'vl')).toEqual(['40', '41', '200']);
		expect(phone.querySelector('path.brk')).not.toBeNull();
		expect(chart.querySelector('.lg')?.textContent).toContain('Hollow bar: fewer than 20 outcomes (low n); a bar taller than the axis is cut at the top and keeps its value');
		// The axis is scaled to the bars at or above the minimum (41 needs 60), not to the 200 bar.
		expect(texts(phone, 'tk').at(-1)).toBe('60');
	});

	it('marks a withheld period that has n above 0 with a cross over its own date and n, and writes no word under any bar', () => {
		const chart = render([point(0, 30, 40), point(1, null, 5), point(2, null, 0), { ...point(3, 50, 12), partial: true }]);
		for (const g of ['.mob svg', '.dsk svg']) {
			const svg = chart.querySelector(g)!;
			expect(svg.querySelectorAll('rect.bar')).toHaveLength(2);
			expect(texts(svg, 'nn')).toEqual(['n', '40', '5', '0', '12']);
			const crosses = [...svg.querySelectorAll('path.none')];
			expect(crosses).toHaveLength(1);
			// The cross is centred over the withheld period and stands above the baseline, where a bar of 0 would lie.
			const [x, y] = crosses[0].getAttribute('d')!.match(/^M([\d.]+) ([\d.]+)/)!.slice(1).map(Number);
			expect(Math.abs(x + 3 - Number(svg.querySelectorAll('text.xl')[1].getAttribute('x')))).toBeLessThanOrEqual(0.1);
			expect(y + 6).toBeLessThan(Number(svg.querySelector('line.zero')!.getAttribute('y1')));
			expect([...svg.querySelectorAll('text')].filter((n) => /too few|low n|today|recorded/i.test(n.textContent ?? ''))).toEqual([]);
		}
		const legend = chart.querySelector('.lg')!;
		expect(legend.querySelectorAll('i.m')).toHaveLength(1);
		// With no reason passed, the legend claims none.
		expect(legend.textContent).toContain('No value for that week');
		expect(legend.textContent).toContain('Today so far: the day is still running');
	});

	it('names a workflow value that was not recorded once, in the legend', () => {
		host = document.createElement('div');
		document.body.appendChild(host);
		component = mount(MeasurementBarChart, { target: host, props: { ...props([point(0, null, 1), point(1, null, 2), point(2, null, 3)]), missingText: 'Not recorded' } });
		expect(host.querySelectorAll('.dsk svg path.none')).toHaveLength(3);
		expect(host.querySelector('.lg')!.textContent!.trim()).toBe('Not recorded');
		expect([...host.querySelectorAll('svg text')].filter((n) => /recorded/i.test(n.textContent ?? ''))).toEqual([]);
		// A screen reader hears the reason with the period it belongs to.
		expect([...host.querySelectorAll('tbody td:nth-child(2)')].map((cell) => cell.textContent)).toEqual(Array(3).fill('no value (Not recorded)'));
	});

	it('names a bar colour in the legend only where a bar uses it', () => {
		const legend = (points: BarPoint[]) => {
			const names = [...render(points).querySelectorAll('.lg span')].map((n) => n.textContent);
			unmount(component!);
			component = null;
			host.remove();
			return names.filter((name) => /^(One|Latest) week$/.test(name ?? ''));
		};
		expect(legend([point(0, 8), point(1, 12)])).toEqual(['One week', 'Latest week']);
		expect(legend([point(0, 8), point(1, null, 3)])).toEqual(['One week']);
		expect(legend([point(0, 8, 3), point(1, 12, 3)])).toEqual(['Latest week']);
		expect(legend([point(0, null, 3), point(1, null, 3)])).toEqual([]);
	});

	it('ends a version line above a cross, and still runs it to the baseline over a bar', () => {
		host = document.createElement('div');
		document.body.appendChild(host);
		component = mount(MeasurementBarChart, { target: host, props: { ...props([point(0, null, 3), point(1, 12)]), marks: [{ index: 0, label: 'v1' }, { index: 1, label: 'v2' }] } });
		for (const layout of ['.mob', '.dsk']) {
			const svg = host.querySelector(`${layout} svg`)!;
			const shift = Number(svg.querySelector('path.none')!.getAttribute('transform')!.match(/translate\(0 (\d+)\)/)![1]);
			const crossTop = Number(svg.querySelector('path.none')!.getAttribute('d')!.match(/^M[\d.]+ ([\d.]+)/)![1]) + shift;
			const [overCross, overBar] = [...svg.querySelectorAll('line.version-mark')].map((line) => Number(line.getAttribute('y2')));
			expect(overCross).toBeLessThan(crossTop);
			expect(overBar).toBe(Number(svg.querySelector('line.zero')!.getAttribute('y1')) + shift);
		}
	});

	it('keeps neighbouring crosses apart on a year of weeks', () => {
		const spec = props(Array.from({ length: 52 }, (_, i) => point(i, null, 3)));
		for (const geometry of [phoneGeometry(spec), desktopGeometry(spec)]) {
			const spans = geometry.items.flatMap((item) => (item.kind === 'path' && item.cls === 'none' ? [item.d.match(/^M([\d.]+) [\d.]+ l([\d.]+)/)!.slice(1).map(Number)] : []));
			expect(spans).toHaveLength(52);
			for (let i = 1; i < spans.length; i++) expect(spans[i][0] - (spans[i - 1][0] + spans[i - 1][1])).toBeGreaterThan(1.5);
		}
	});

	it('keeps a hollow and a dashed bar visible at 0, and a solid one flat', () => {
		const spec = props([point(0, 40), point(1, 0), point(2, 0, 3), { ...point(3, 0, 3), partial: true }]);
		for (const geometry of [phoneGeometry(spec), desktopGeometry(spec)]) {
			const bars = geometry.items.flatMap((item) => (item.kind === 'rect' ? [item] : []));
			expect(bars.slice(1).map((bar) => [bar.cls, bar.height])).toEqual([['bar', 0.8], ['bar low cur', 4], ['bar part', 4]]);
			expect(geometry.items.filter((item) => item.kind === 'text' && item.cls === 'vl').map((item) => item.kind === 'text' && item.text)).toEqual(['40', '0', '0', '0']);
		}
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
		expect(phone.querySelector('path.none')).toBeNull();
		expect(chart.querySelector('.lg i.m')).toBeNull();
		expect(texts(phone, 'vl')).toEqual(['30', '50']);
		expect(texts(phone, 'nn')).toEqual(['n', '40', '0', '0', '60']);
	});

	it('sizes the 393 px chart as the render does', () => {
		const spec = { points: [point(0, 30), point(1, 92)], axisTitle: 'x', tickFormat: (v: number) => String(v), valueFormat: (v: number) => String(v), minN: 20 };
		expect(phoneGeometry(spec).width).toBe(335);
		expect(Math.trunc(phoneGeometry(spec).height)).toBe(300);
		expect(desktopGeometry(spec).width).toBe(760);
		expect(desktopGeometry(spec, 1180).width).toBe(1180);
		expect(Math.trunc(desktopGeometry(spec).height)).toBe(224);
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

	it('draws a dotted comparison line in the gap before its bar, on the phone and the desktop chart', () => {
		const chart = renderWith({ breaks: [{ before: period(2), date: '2026-08-24', reason: 'calculation changed' }] }, [point(0, 8), point(1, 12), point(2, 10)]);
		for (const [layout, top] of [['.mob svg', '52'], ['.dsk svg', '28']] as const) {
			const svg = chart.querySelector(layout)!;
			const bars = [...svg.querySelectorAll('rect.bar')];
			const line = svg.querySelector('line.cmp-break')!;
			expect(line).not.toBeNull();
			const x = Number(line.getAttribute('x1'));
			// The line stands in the gap: after the previous bar's right edge, before its own bar's left edge.
			expect(x).toBeGreaterThan(Number(bars[1].getAttribute('x')) + Number(bars[1].getAttribute('width')));
			expect(x).toBeLessThan(Number(bars[2].getAttribute('x')));
			// From the top of the plot to the baseline.
			expect(line.getAttribute('y1')).toBe(top);
			expect(line.getAttribute('x2')).toBe(line.getAttribute('x1'));
			expect(Number(line.getAttribute('y2'))).toBe(Number(svg.querySelector('line.zero')!.getAttribute('y1')));
		}
	});

	it('names the dotted line in the legend after the other keys and lists each drawn mark under it, on weeks and on days', () => {
		const points = [point(0, 8, 100, 8), point(1, 12, 100, 12), point(2, 10, 100, 10)];
		const breaks = [{ before: period(2), date: '2026-08-24', reason: 'calculation changed' }];
		const weeks = renderWith({ breaks }, points);
		const keys = [...weeks.querySelectorAll('.lg > span')].map((span) => span.textContent ?? '');
		expect(keys.find((key) => key.includes('Dotted line'))).toBe("Dotted line: weeks on each side don't compare");
		expect(keys.indexOf(keys.find((key) => key.includes('Dotted line'))!)).toBeLessThan(keys.indexOf(keys.find((key) => key.includes('moving average'))!));
		expect([...weeks.querySelectorAll('.break-list .break-name')].map((name) => name.textContent)).toEqual(['Aug 24: calculation changed']);
		const days = renderWith({ unit: 'day', breaks }, points);
		expect(days.querySelector('.lg')!.textContent).toContain("Dotted line: days on each side don't compare");
		// With no marks, neither the key nor the list shows.
		const plain = render(points);
		expect(plain.querySelector('.lg')!.textContent).not.toContain('Dotted line');
		expect(plain.querySelector('.break-list')).toBeNull();
		expect(plain.querySelector('line.cmp-break')).toBeNull();
	});

	it('draws no line, key or list for a mark on the first drawn bar or one outside the drawn periods', () => {
		const chart = renderWith({ breaks: [{ before: period(0), date: '2026-08-10', reason: 'calculation changed' }, { before: '1999-01-04', date: '1999-01-06', reason: 'calculation changed' }] }, [point(0, 8), point(1, 12), point(2, 10)]);
		for (const layout of ['.mob svg', '.dsk svg']) expect(chart.querySelector(`${layout} line.cmp-break`)).toBeNull();
		expect(chart.querySelector('.lg')!.textContent).not.toContain('Dotted line');
		expect(chart.querySelector('.break-list')).toBeNull();
	});

	it('adds the reason to the screen-reader row of the marked period only', () => {
		const chart = renderWith({ breaks: [{ before: period(2), date: '2026-08-24', reason: 'calculation changed' }] }, [point(0, 8), point(1, 12), point(2, 10)]);
		const headers = [...chart.querySelectorAll('table.sr-only tbody th')].map((th) => th.textContent);
		expect(headers).toEqual([period(0), period(1), `${period(2)}, calculation changed on Aug 24`]);
	});

	it('renders the same geometry and markup with no breaks as with an empty breaks list', () => {
		const points = [point(0, 30), point(1, 31, 100, 31), point(2, 32)];
		const base = { points, axisTitle: 'x', tickFormat: (v: number) => String(v), valueFormat: (v: number) => String(v), minN: 20 };
		expect(phoneGeometry({ ...base, breaks: [] })).toEqual(phoneGeometry(base));
		expect(desktopGeometry({ ...base, breaks: [] })).toEqual(desktopGeometry(base));
		const plain = render(points);
		const markup = plain.innerHTML;
		unmount(component!); component = null; host?.remove();
		expect(renderWith({ breaks: [] }, points).innerHTML).toBe(markup);
	});
});
