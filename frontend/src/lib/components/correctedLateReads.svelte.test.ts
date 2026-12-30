/** "Mistakes you corrected" when a read ends after the person has gone on, beside another copy of itself, or after the other part's read failed. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { connectionState } from '$lib/stores/connection';
import { measurementScope } from '$lib/stores/measurement';
import { measurementGrain } from '$lib/stores/measurementGrain';
import { openSubagentRequest } from '$lib/stores/subagents';
import type { Point } from './correctedPoints';
import MeasurementCorrectedMistakes from './MeasurementCorrectedMistakes.svelte';

type Part = 'overview' | 'trend' | 'list';
const point: Point = {
	subject_key: 'c1', point: 1, points: 1, made_at: '2026-12-09T17:20:00+00:00', agent_id: 't1', agent_name: 'Research agent', private: false,
	source: { kind: 'message', thread_id: 't1', message_id: 'm', seq: 1 }, went_wrong: 'I used last year’s address.', about: [],
	instruction_file: null, outcome: 'fixed', outcome_reason: null,
};
/** What each read answers next: what it counts, whether it fails, and what it waits for first. */
let now: Record<Part, { counts: number; fails: boolean; waits: Promise<void> | null }>;
let asked: URL[];
let component: Record<string, unknown> | null = null;
let host: HTMLElement;
let scopes = 0;

/** As the server pages them: `counts` rows, from `offset`, no more than `limit`. */
function rows(counts: number, asks: URLSearchParams) {
	const from = Number(asks.get('offset')), to = from + Number(asks.get('limit'));
	return { items: Array.from({ length: counts }, (_, i) => ({ ...point, subject_key: `c${i + 1}` })).slice(from, to), next_offset: to < counts ? to : null };
}
const body = (part: Part, counts: number, asks: URLSearchParams) => part === 'list' ? rows(counts, asks)
	: part === 'trend' ? { since: '2026-12-03', pending: null, breaks: [], periods: [{ start: '2026-12-07', end: asks.get('grain') === 'weeks' ? '2026-12-13' : '2026-12-07', corrections: counts, rows: counts, outcomes: 25 }] }
		: { since: '2026-12-03T17:20:00+00:00', waiting: counts, sorted_points: Math.min(counts, 1), sorted_corrections: Math.min(counts, 1), set_aside: 0, any_recorded: true, groups: { missed: 0, detail: 0, local: 0, cause: [], ended: [], agent: [] } };

beforeEach(() => {
	now = { overview: { counts: 3, fails: false, waits: null }, trend: { counts: 3, fails: false, waits: null }, list: { counts: 1, fails: false, waits: null } };
	asked = [];
	connectionState.set('disconnected');
	measurementGrain.set('days');
	measurementScope.set({ project: `late-${++scopes}`, agent: null });
	vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
	vi.stubGlobal('fetch', vi.fn(async (address: string) => {
		const url = new URL(address, 'http://x');
		asked.push(url);
		const part = url.pathname.split('/').at(-1) as Part;
		if (!now[part]) return { ok: true, status: 200, json: async () => ({ project_id: 'home' }) };
		const { counts, fails, waits } = now[part];
		if (waits) await waits;
		return fails ? { ok: false, status: 500, json: async () => ({ reference: `ref-${part}` }) } : { ok: true, status: 200, json: async () => body(part, counts, url.searchParams) };
	}));
});
afterEach(async () => {
	await leave();
	document.body.replaceChildren();
	sessionStorage.clear();
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
	measurementScope.set({ project: 'all', agent: null });
	measurementGrain.set('days');
});

function visit(scroller = false) {
	host = document.body.appendChild(document.createElement('div'));
	if (scroller) host.className = 'measurement-scroller';
	component = mount(MeasurementCorrectedMistakes, { target: host });
	flushSync();
}
async function leave() { if (component) await unmount(component); component = null; host?.remove(); }
const until = (holds: () => void) => vi.waitFor(() => { flushSync(); holds(); }, { timeout: 5_000 });
const words = (element: Element | null | undefined) => element?.textContent?.replace(/\s+/g, ' ').trim();
const button = (name: string) => [...host.querySelectorAll('button')].find((item) => words(item)?.startsWith(name));
const opener = (id: string) => host.querySelector<HTMLButtonElement>(`button.count[data-opener="${id}"]`);
const chart = () => host.querySelector('.trend svg[role="img"]');
const notice = () => words(host.querySelector('.old .read-failed'));
const reads = (part: Part) => asked.filter((url) => url.pathname.endsWith(`/${part}`)).length;
const settle = () => new Promise((done) => setTimeout(done, 40)).then(() => flushSync());

/** The section with its figures and the table of periods drawn. */
async function drawn() {
	visit();
	await until(() => { expect(chart()).not.toBeNull(); expect(opener('waiting')).not.toBeNull(); });
	button('Show corrections by day')!.click();
	await until(() => expect(opener('day/2026-12-07')).not.toBeNull());
}
/** Reads the same selection again, these parts failing. */
async function refreshFails(...parts: Part[]) {
	for (const part of parts) now[part].fails = true;
	measurementGrain.set('weeks'); flushSync();
	measurementGrain.set('days'); flushSync();
	await until(() => expect(notice()).toContain('Couldn’t refresh.'));
	await settle();
	for (const part of parts) now[part].fails = false;
}
/** What the counts and the table of periods say. */
const figures = () => ({ overview: words(opener('waiting')), trend: words(opener('day/2026-12-07')) });
const OLD = { overview: '3 corrections', trend: '3' };
const NEW = { overview: '9 corrections', trend: '9' };
function hold(part: Part) {
	const { promise, resolve } = Promise.withResolvers<void>();
	now[part].waits = promise;
	return () => { now[part].waits = null; resolve(); };
}
function goElsewhere() {
	const elsewhere = document.body.appendChild(document.createElement('input'));
	elsewhere.focus();
	return elsewhere;
}
function press(name: string) { button(name)!.focus(); button(name)!.click(); flushSync(); }

describe('a late answer for figures already drawn', () => {
	it.each(['overview', 'trend'] as const)('is offered in the notice’s place once the person has gone on from Retry: %s', async (part) => {
		await drawn();
		await refreshFails(part);
		now[part].counts = 9;
		const answered = hold(part);
		press('Retry');
		const elsewhere = goElsewhere();
		answered();
		await until(() => expect(button('Show updates')).toBeDefined());
		expect(figures()).toEqual(OLD);
		expect(document.activeElement).toBe(elsewhere);
		press('Show updates');
		await until(() => expect(figures()).toEqual({ ...OLD, [part]: NEW[part] }));
		await until(() => expect(notice()).toBeUndefined());
	});
	it.each(['overview', 'trend'] as const)('only clears the notice when it says the same: %s', async (part) => {
		await drawn();
		await refreshFails(part);
		const answered = hold(part);
		press('Retry');
		const elsewhere = goElsewhere();
		answered();
		await until(() => expect(notice()).toBeUndefined());
		expect(figures()).toEqual(OLD);
		expect(document.activeElement).toBe(elsewhere);
	});
	it('draws for someone who pressed Retry and stayed', async () => {
		await drawn();
		await refreshFails('overview', 'trend');
		now.overview.counts = now.trend.counts = 9;
		press('Retry');
		await until(() => expect(figures()).toEqual(NEW));
		await until(() => expect(notice()).toBeUndefined());
		await until(() => expect(document.activeElement?.id).toBe('corrected-title'));
	});
	it.each(['overview', 'trend'] as const)('is offered when nobody pressed: %s', async (part) => {
		await drawn();
		await refreshFails(part);
		now[part].counts = 9;
		connectionState.set('connected');
		await until(() => expect(button('Show updates')).toBeDefined());
		expect(figures()).toEqual(OLD);
		press('Show updates');
		await until(() => expect(figures()).toEqual({ ...OLD, [part]: NEW[part] }));
	});
	it('replaces neither part once the person has gone on while the first was still being read', async () => {
		await drawn();
		await refreshFails('overview', 'trend');
		now.overview.counts = now.trend.counts = 9;
		const counted = hold('overview'), charted = hold('trend');
		press('Retry');
		goElsewhere();
		counted();
		await settle();
		charted();
		await until(() => expect(button('Show updates')).toBeDefined());
		await settle();
		expect(figures()).toEqual(OLD);
	});
	it('keeps the chart of the unit read before, after a failed switch, until a press', async () => {
		await drawn();
		now.trend.fails = true;
		measurementGrain.set('weeks');
		await until(() => expect(notice()).toContain('Couldn’t refresh.'));
		now.trend.fails = false;
		connectionState.set('connected');
		await until(() => expect(button('Show updates')).toBeDefined());
		expect(words(host.querySelector('.trend h4'))).toMatch(/by day$/);
		press('Show updates');
		await until(() => expect(words(host.querySelector('.trend h4'))).toMatch(/by week$/));
	});
});

describe('a press while the same read is already out', () => {
	it.each(['overview', 'trend'] as const)('joins it, for figures already drawn: %s', async (part) => {
		await drawn();
		await refreshFails(part);
		const answered = hold(part);
		const before = reads(part);
		connectionState.set('connected');
		await until(() => expect(reads(part)).toBe(before + 1));
		press('Retry');
		await settle();
		expect(reads(part)).toBe(before + 1);
		answered();
		await until(() => expect(notice()).toBeUndefined());
		expect(reads(part)).toBe(before + 1);
	});
	it('joins it, for a period’s rows that could not be refreshed', async () => {
		await drawn();
		opener('day/2026-12-07')!.click();
		await until(() => expect(host.querySelectorAll('li.point')).toHaveLength(1));
		await refreshFails('list');
		const answered = hold('trend');
		const before = reads('trend');
		connectionState.set('connected');
		await until(() => expect(reads('trend')).toBe(before + 1));
		press('Retry');
		await settle();
		expect(reads('trend')).toBe(before + 1);
		answered();
		await until(() => expect(notice()).toBeUndefined());
	});
	it.each([['overview', '.none', () => opener('waiting')], ['trend', '.trend', chart]] as const)('joins it, for a first read that failed: %s', async (part, place, there) => {
		now[part].fails = true;
		visit();
		await until(() => expect(words(host.querySelector(place))).toContain('Couldn’t load'));
		// The chart says "Trying again" at its first failure, and offers Retry from its second.
		connectionState.set('connected');
		await until(() => expect(host.querySelector(`${place} .read-failed button`)).not.toBeNull());
		await settle();
		now[part].fails = false;
		const answered = hold(part);
		connectionState.set('disconnected');
		const before = reads(part);
		connectionState.set('connected');
		await until(() => expect(reads(part)).toBe(before + 1));
		host.querySelector<HTMLButtonElement>(`${place} .read-failed button`)!.click();
		await settle();
		expect(reads(part)).toBe(before + 1);
		answered();
		await until(() => expect(there()).not.toBeNull());
	});
	it.each(['overview', 'trend'] as const)('joins it after the app’s connection was lost and came back, since the read goes on without it: %s', async (part) => {
		await drawn();
		await refreshFails(part);
		const answered = hold(part);
		const before = reads(part);
		connectionState.set('connected');
		await until(() => expect(reads(part)).toBe(before + 1));
		connectionState.set('disconnected');
		connectionState.set('connected');
		await settle();
		press('Retry');
		await settle();
		expect(reads(part)).toBe(before + 1);
		answered();
		await until(() => expect(notice()).toBeUndefined());
		expect(reads(part)).toBe(before + 1);
	});
});

describe('the open lists a Retry reads with their figures', () => {
	const listed = (id: string) => host.querySelectorAll<HTMLElement>(`[data-list="${id}"] li.point`);
	const parts = [['overview', 'waiting'], ['trend', 'day/2026-12-07']] as const;
	/** `count` rows open under `id`, the last read of its figures failed, and Retry pressed: the figures have answered, the rows not yet. */
	async function retried(part: 'overview' | 'trend', id: string, next: { figures: number; rows: number; fails?: boolean }) {
		await drawn();
		now.list.counts = 2;
		opener(id)!.click();
		await until(() => expect(listed(id)).toHaveLength(2));
		await refreshFails(part);
		now[part].counts = next.figures;
		now.list.counts = next.rows;
		now.list.fails = !!next.fails;
		const answered = hold('list');
		const before = reads('list');
		press('Retry');
		await until(() => expect(reads('list')).toBe(before + 1));
		await settle();
		return answered;
	}
	describe.each(parts)('%s', (part, id) => {
		it('leave a row where it is for someone who went to it while they were still being read', async () => {
			const answered = await retried(part, id, { figures: 3, rows: 1 });
			const row = listed(id)[1].querySelector('button')!;
			row.focus();
			answered();
			await until(() => expect(button('Show updates')).toBeDefined());
			expect(listed(id)).toHaveLength(2);
			expect(document.activeElement).toBe(row);
		});
		it('leave a row where it is for someone who selected text in it', async () => {
			const answered = await retried(part, id, { figures: 3, rows: 1 });
			const row = listed(id)[1];
			getSelection()!.selectAllChildren(row);
			document.dispatchEvent(new Event('selectionchange'));
			answered();
			await until(() => expect(button('Show updates')).toBeDefined());
			// The text itself is checked in a browser: here, any `focus()` empties the selection.
			expect(listed(id)[1]).toBe(row);
			getSelection()!.removeAllRanges();
		});
		it('come in at one moment with them for someone who stayed', async () => {
			const answered = await retried(part, id, { figures: 9, rows: 1 });
			expect(figures()).toEqual(OLD);
			expect(listed(id)).toHaveLength(2);
			answered();
			await until(() => expect(figures()).toEqual({ ...OLD, [part]: NEW[part] }));
			expect(listed(id)).toHaveLength(1);
			await until(() => expect(notice()).toBeUndefined());
		});
		it('hold back nothing that was read when one of them fails', async () => {
			const answered = await retried(part, id, { figures: 9, rows: 1, fails: true });
			answered();
			await until(() => expect(figures()).toEqual({ ...OLD, [part]: NEW[part] }));
			await settle();
			expect(listed(id)).toHaveLength(2);
			expect(notice()).toContain('Couldn’t refresh.');
			expect(words(document.activeElement)).toBe('Retry');
		});
		it('are not tried again for one that could not be opened, once the figures no longer have it', async () => {
			await drawn();
			now.list.fails = true;
			opener(id)!.click();
			await until(() => expect(host.querySelector('.problem')).not.toBeNull());
			await refreshFails(part);
			now[part].counts = 0;
			press('Retry');
			await until(() => expect(notice()).toBeUndefined());
			await settle();
			const before = asked.length;
			connectionState.set('connected');
			await settle();
			expect(asked).toHaveLength(before);
		});
		it('only clear the notice when nothing changed and the person went on', async () => {
			const answered = await retried(part, id, { figures: 3, rows: 2 });
			const elsewhere = goElsewhere();
			answered();
			await until(() => expect(notice()).toBeUndefined());
			expect(document.activeElement).toBe(elsewhere);
		});
		it('do not lose the offer to a list closed while it was being read', async () => {
			const answered = await retried(part, id, { figures: 9, rows: 1 });
			opener(id)!.focus();
			opener(id)!.click();
			window.dispatchEvent(new Event('pointerdown'));
			await until(() => expect(listed(id)).toHaveLength(0));
			answered();
			await until(() => expect(button('Show updates')).toBeDefined());
			expect(figures()).toEqual(OLD);
			expect(listed(id)).toHaveLength(0);
		});
		it('are the same when only the rows folded away were not read again', async () => {
			await drawn();
			now.list.counts = 9;
			opener(id)!.click();
			await until(() => expect(listed(id)).toHaveLength(5));
			button('Show all')!.click();
			await until(() => expect(listed(id)).toHaveLength(9));
			button('Show fewer')!.click();
			await until(() => expect(listed(id)).toHaveLength(5));
			await refreshFails(part);
			press('Retry');
			goElsewhere();
			await until(() => expect(notice()).toBeUndefined());
		});
	});
});

describe('a row opened from a list of the selection before', () => {
	let stop: () => void;
	beforeEach(() => { openSubagentRequest.set(null); stop = openSubagentRequest.subscribe((request) => { if (request && typeof request !== 'string') request.onOpened(); }); });
	afterEach(() => { stop(); openSubagentRequest.set(null); });
	async function openRowAndLeave(id: string) {
		opener(id)!.click();
		await until(() => expect(host.querySelectorAll('li.point')).toHaveLength(1));
		host.querySelector<HTMLButtonElement>('li.point button')!.click();
		await vi.waitFor(() => expect(sessionStorage.getItem('corrected-mistakes-return')).not.toBeNull());
		await settle();
		await leave();
	}
	it.each(['day/2026-12-07', 'waiting'])('is come back to in the project it was read for: %s', async (id) => {
		await drawn();
		const before = get(measurementScope);
		const answered = [hold('overview'), hold('trend')];
		measurementScope.set({ project: `late-${++scopes}`, agent: null });
		flushSync();
		await openRowAndLeave(id);
		for (const answer of answered) answer();
		visit(true);
		expect(get(measurementScope)).toEqual(before);
		// Drawn from what was kept, before any read answers.
		expect(document.activeElement?.closest('li.point')).not.toBeNull();
		expect(document.activeElement?.closest('[data-list]')?.getAttribute('data-list')).toBe(id);
	});
	it('is come back to in the unit its period was read for', async () => {
		await drawn();
		now.trend.fails = true;
		measurementGrain.set('weeks');
		await until(() => expect(notice()).toContain('Couldn’t refresh.'));
		await openRowAndLeave('day/2026-12-07');
		visit(true);
		expect(get(measurementGrain)).toBe('days');
		expect(document.activeElement?.closest('[data-list]')?.getAttribute('data-list')).toBe('day/2026-12-07');
	});
});

describe('a chart whose counts could not be read', () => {
	/** The chart is drawn, one of its periods open, and then the counts' first read fails. */
	async function alone() {
		const answered = hold('overview');
		now.overview.fails = true;
		visit();
		await until(() => expect(chart()).not.toBeNull());
		button('Show corrections by day')!.click();
		await until(() => expect(opener('day/2026-12-07')).not.toBeNull());
		opener('day/2026-12-07')!.click();
		await until(() => expect(host.querySelectorAll('li.point')).toHaveLength(1));
		answered();
		await until(() => expect(words(host.querySelector('.none'))).toContain('Couldn’t load your corrections.'));
	}
	it('stays, with its open period and the focus in it', async () => {
		const answered = hold('overview');
		now.overview.fails = true;
		visit();
		await until(() => expect(chart()).not.toBeNull());
		const said = chart();
		button('Show corrections by day')!.focus();
		answered();
		await until(() => expect(words(host.querySelector('.none'))).toContain('Couldn’t load your corrections.'));
		await settle();
		expect(chart()).toBe(said);
		expect(document.activeElement).toBe(button('Show corrections by day'));
	});
	it('keeps an open period, and says when it could not be refreshed itself', async () => {
		await alone();
		expect(host.querySelectorAll('li.point')).toHaveLength(1);
		expect(notice()).toBeUndefined();
		await refreshFails('trend');
		expect(chart()).not.toBeNull();
		expect(notice()).toContain('ref-trend');
	});
	it('drawn first, leaves the counts’ loading place as it is', async () => {
		const answered = hold('overview');
		visit();
		await until(() => expect(chart()).not.toBeNull());
		expect(host.querySelector('.skeleton')?.classList.contains('leaving')).toBe(false);
		answered();
		await until(() => expect(opener('waiting')).not.toBeNull());
	});
	it('is drawn just the same when it arrives after they failed', async () => {
		const answered = hold('trend');
		now.overview.fails = true;
		visit();
		await until(() => expect(words(host.querySelector('.none'))).toContain('Couldn’t load your corrections.'));
		answered();
		await until(() => expect(chart()).not.toBeNull());
		expect(words(host.querySelector('.none'))).toContain('Couldn’t load your corrections.');
	});
	it('goes when the counts then come with no corrections', async () => {
		await alone();
		now.overview = { counts: 0, fails: false, waits: null };
		press('Retry');
		await until(() => expect(host.querySelector('.nothing')).not.toBeNull());
		expect(chart()).toBeNull();
	});
	it.each(['.none', '.old'])('is read again with the counts by one press, on the line in %s', async (place) => {
		await alone();
		await refreshFails('trend');
		now.overview = { counts: 9, fails: false, waits: null };
		now.trend.counts = 9;
		const before = [reads('overview'), reads('trend')];
		const again = host.querySelector<HTMLButtonElement>(`${place} .read-failed button`)!;
		again.focus(); again.click();
		await until(() => expect(figures()).toEqual(NEW));
		expect([reads('overview'), reads('trend')]).toEqual(before.map((count) => count + 1));
		await until(() => expect(notice()).toBeUndefined());
		expect(document.activeElement?.id).toBe('corrected-title');
	});
	it('that could not be read either leaves one line for both, and one press reads both', async () => {
		now.overview.fails = now.trend.fails = true;
		visit();
		await until(() => expect(words(host.querySelector('.none'))).toContain('Couldn’t load your corrections.'));
		await until(() => expect(host.querySelector('.trend')).toBeNull());
		now.overview.fails = now.trend.fails = false;
		press('Retry');
		await until(() => { expect(chart()).not.toBeNull(); expect(opener('waiting')).not.toBeNull(); });
	});
});
