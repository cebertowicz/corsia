import { readFileSync } from 'node:fs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import * as productEvents from '$lib/product_events';
import { user } from '$lib/stores/auth';
import { connectionState } from '$lib/stores/connection';
import { measurementScope } from '$lib/stores/measurement';
import { measurementGrain } from '$lib/stores/measurementGrain';
import { toasts } from '$lib/stores/toast';
import { keyFor, rowsKept } from './correctedMistakesKept';
import { keepReturn } from './correctedMistakesRead';
import type { Counts, ListId, Point } from './correctedPoints';
import MeasurementCorrectedMistakes from './MeasurementCorrectedMistakes.svelte';
import MeasurementWorkflows from './MeasurementWorkflows.svelte';
import type { Groups } from './correctedOverview';
import type { Trend } from './correctedTrend';

const COUNTS: Counts = { since: '2026-12-03T17:20:00+00:00', waiting: 0, sorted_points: 1, sorted_corrections: 1, set_aside: 0, any_recorded: true };
const point = (extra: Partial<Point> = {}): Point => ({
	subject_key: 'c1', point: 1, points: 1, made_at: '2026-12-09T17:20:00+00:00', agent_id: 't1', agent_name: 'Research agent', private: false,
	source: { kind: 'doc_comment', thread_id: 't1', artifact_id: 'a1', path: 'letter.md', title: 'Q3 supplier letter', comment_id: 'm1' },
	went_wrong: 'I copied the address from last year’s letter.', about: [{ task_id: 'k1', title: 'Q3 supplier letter', step_id: null, step_title: null }],
	instruction_file: null, outcome: 'fixed', outcome_reason: null, ...extra,
});
const GROUPS = { missed: 0, detail: 0, local: 0, cause: [], ended: [], agent: [] };
const TREND: Trend = { since: '2026-12-03', periods: [], pending: null, breaks: [] };
/** One period with a chart to draw; the page reads by day unless told otherwise. */
const DRAWN: Trend = { ...TREND, periods: [{ start: '2026-12-07', end: '2026-12-07', corrections: 3, rows: 7, outcomes: 25 }] };
const many = (count: number) => Array.from({ length: count }, (_, index) => point({ subject_key: `c${index}` }));

let component: Record<string, unknown> | null = null;
let host: HTMLElement;
let asked: URL[] = [];
let failList = false;
let failCounts = false;
let failTrend = false;
/** A trend read that never answers. */
let silentTrend = false;
/** What the reads of the trend and of the groups answer. */
let trendAnswer: Trend = TREND;
let groupsAnswer: Groups = GROUPS;
/** Runs after a page of a list has been cut, so a test can change the list between two reads. */
let afterPage: (() => void) | null = null;
/** A list whose reads never answer. */
let silent: ListId | null = null;
/** The failure of a list or of the trend comes without a reference. */
let noReference = false;
/** Lists answer once this has. */
let slow: Promise<void> | null = null;
let scopes = 0;

// Counts and lists are kept for each project while the app is open, so each test looks at a project of its own.
beforeEach(() => { asked = []; trendAnswer = TREND; groupsAnswer = GROUPS; failList = noReference = failCounts = failTrend = silentTrend = false; afterPage = silent = slow = null; connectionState.set('disconnected'); measurementScope.set({ project: `prj-${++scopes}`, agent: null }); });
afterEach(() => {
	vi.useRealTimers();
	vi.restoreAllMocks();
	if (component) unmount(component);
	component = null;
	host?.remove();
	vi.unstubAllGlobals();
	vi.unstubAllEnvs();
	measurementScope.set({ project: 'all', agent: null });
	measurementGrain.set('days');
});

async function shown(counts: Partial<Counts>, lists: Partial<Record<ListId, Point[]>> = {}, scroller = false, settled = '.loaded', reads?: { counts: Promise<void>; trend: Promise<void> }) {
	vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
	vi.stubGlobal('fetch', vi.fn(async (address: string) => {
		const url = new URL(address, 'http://x');
		if (silentTrend && url.pathname.endsWith('/trend')) return new Promise(() => {});
		if (url.pathname.endsWith('/trend')) {
			if (reads) await reads.trend;
			return failTrend ? { ok: false, status: 500, json: async () => noReference ? {} : { reference: 'ref-2' } } : { ok: true, status: 200, json: async () => trendAnswer };
		}
		asked.push(url);
		if (reads && url.pathname.endsWith('/overview')) await reads.counts;
		if (!url.pathname.endsWith('/list') && failCounts) return { ok: false, status: 500, json: async () => ({ reference: 'ref-0' }) };
		if (!url.pathname.endsWith('/list')) return { ok: true, status: 200, json: async () => ({ ...COUNTS, ...counts, groups: groupsAnswer }) };
		if (silent && url.searchParams.get('list') === silent) return new Promise(() => {});
		if (slow) await slow;
		if (failList) return { ok: false, status: 500, json: async () => noReference ? {} : { reference: 'ref-1' } };
		const groupKey = `${url.searchParams.get('breakdown')}/${url.searchParams.get('group')}` as ListId;
		const all = lists[groupKey] ?? lists[(url.searchParams.get('list') ?? 'sorted') as ListId] ?? [];
		const from = Number(url.searchParams.get('offset'));
		const end = from + Number(url.searchParams.get('limit'));
		const body = { items: all.slice(from, end), next_offset: end < all.length ? end : null };
		afterPage?.();
		return { ok: true, status: 200, json: async () => body };
	}));
	host = document.body.appendChild(document.createElement('div'));
	if (scroller) host.className = 'measurement-scroller';
	component = mount(MeasurementCorrectedMistakes, { target: host });
	await vi.waitFor(() => { flushSync(); expect(host.querySelector(settled)).not.toBeNull(); });
}
const count = (id: ListId | `day/${string}` | `week/${string}`) => host.querySelector<HTMLButtonElement>(`button.count[data-opener="${id}"]`)!;
const rows = () => [...host.querySelectorAll<HTMLElement>('li.point')];
const words = (element: Element | null) => element?.textContent?.replace(/\s+/g, ' ').trim();
async function opened(id: Parameters<typeof count>[0]) {
	count(id).click();
	await vi.waitFor(() => { flushSync(); expect(rows().length).toBeGreaterThan(0); });
}
/** jsdom lays nothing out: here each row is 100 px tall, nothing else has a height, and the window shows eight rows. */
const layOut = () => vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
	if (this === host) return { top: 0, bottom: 800 } as DOMRect;
	const above = rows().filter((row) => row !== this && row.compareDocumentPosition(this) & Node.DOCUMENT_POSITION_FOLLOWING).length;
	const top = above * 100 - host.scrollTop;
	return { top, bottom: top + (this.matches('li.point') ? 100 : 0) } as DOMRect;
});
/** Puts the rows 100 px apart. jsdom lays nothing out, so every one of them would count as in view, and close up in motion. */
const spread = () => rows().forEach((row, index) => { row.getBoundingClientRect = () => ({ top: index * 100 }) as DOMRect; });
const names = () => [...host.querySelectorAll('.name')].map(words);
const button = (name: string) => [...host.querySelectorAll('button')].find((item) => words(item)?.startsWith(name));

describe('MeasurementCorrectedMistakes, the counts', () => {
	it('says each count above zero as a sentence, from the day counting began, and reads no list', async () => {
		await shown({ waiting: 3, sorted_points: 4, sorted_corrections: 3, set_aside: 1 });
		expect([...host.querySelectorAll('.line')].map(words)).toEqual([
			'3 corrections are waiting for their agent to work out what to change.',
			'4 points, from 3 corrections, were sorted.',
			'1 point was set aside by its agent as not a correction: a new request, or a change of mind.',
		]);
		expect(words(host.querySelector('.note'))).toBe('Since Dec 3:');
		expect(asked.map((url) => url.pathname)).toEqual(['/api/measurement/corrected-mistakes/overview']);
	});

	it.each([[false, 'No corrections recorded.'], [true, 'No agent has been asked to sort a correction.']])('with none to list and any recorded %s, says which', async (any_recorded, sentence) => {
		trendAnswer = { since: null, periods: [], pending: null, breaks: [] };
		await shown({ since: null, sorted_points: 0, sorted_corrections: 0, any_recorded });
		expect(words(host.querySelector('.loaded'))).toBe(sentence);
		expect(host.querySelector('.trend, [role="alert"]')).toBeNull();
	});
});

describe('MeasurementCorrectedMistakes, a list', () => {
	it('shows five, then all in pages of 200 with the focus on the first new one, then five again', async () => {
		await shown({ sorted_points: 450, sorted_corrections: 450 }, { sorted: many(450) });
		await opened('sorted');
		expect(rows()).toHaveLength(5);
		button('Show all 450')!.click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(450); });
		expect(asked.slice(2).map((url) => [url.searchParams.get('offset'), url.searchParams.get('limit')])).toEqual([['0', '200'], ['200', '200'], ['400', '200']]);
		await vi.waitFor(() => expect(document.activeElement).toBe(rows()[5]));
		spread();
		button('Show fewer')!.click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(5); });
		await vi.waitFor(() => expect(document.activeElement).toBe(count('sorted')));
	});

	it('shows each row once when one is added at the top between two reads', async () => {
		const sorted = many(260);
		await shown({ sorted_points: 260, sorted_corrections: 260 }, { sorted });
		await opened('sorted');
		afterPage = () => { afterPage = null; sorted.unshift(point({ subject_key: 'new' })); };
		button('Show all 260')!.click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(260); });
		expect(button('Show fewer')).toBeDefined();
	});

	it('goes back to five when most of the rows are below the window', async () => {
		await shown({ sorted_points: 60, sorted_corrections: 60 }, { sorted: many(60) });
		await opened('sorted');
		button('Show all 60')!.click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(60); });
		spread();
		button('Show fewer')!.click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(5); });
	});

	it('offers no "Show all" for a sixth row alone', async () => {
		await shown({ sorted_points: 6, sorted_corrections: 6 }, { sorted: many(6) });
		await opened('sorted');
		expect(rows()).toHaveLength(6);
		expect(button('Show all')).toBeUndefined();
	});

	it('that fails says so under its own line, and Retry reads it again', async () => {
		await shown({}, { sorted: [point()] });
		failList = true;
		count('sorted').click();
		await vi.waitFor(() => { flushSync(); expect(words(host.querySelector('[data-list="sorted"] .under'))).toContain('Couldn’t load this list. Retry Reference: ref-1'); });
		// The same button stays through a Retry that fails, so the focus stays on it.
		const pressed = button('Retry')!;
		pressed.focus();
		const reads = asked.length;
		pressed.click();
		await vi.waitFor(() => { flushSync(); expect(asked.length).toBe(reads + 1); expect(pressed.getAttribute('aria-disabled')).not.toBe('true'); });
		expect(document.activeElement).toBe(pressed);
		// The reference's room is there with one and without, so a try that fails without one moves nothing below.
		const room = host.querySelector('[data-list="sorted"] .reference.room');
		expect(room).not.toBeNull();
		noReference = true;
		pressed.click();
		await vi.waitFor(() => { flushSync(); expect(words(host.querySelector('[data-list="sorted"] .under'))).not.toContain('ref-1'); });
		expect(host.querySelector('[data-list="sorted"] .reference.room')).toBe(room);
		failList = false;
		pressed.click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(1); });
		await vi.waitFor(() => expect(document.activeElement).toBe(count('sorted')));
		expect(host.textContent).not.toContain('Couldn’t load this list.');
	});
});

describe('MeasurementCorrectedMistakes, a later visit whose read fails', () => {
	const leave = async () => { await unmount(component!); component = null; host.remove(); };
	const visitAgain = (open: Partial<Record<ListId, boolean>> = {}) => shownAgain({}, { sorted: many(3) }, open);
	const shownAgain = async (counts: Partial<Counts>, lists: Partial<Record<ListId, Point[]>>, open: Partial<Record<ListId, boolean>>) => {
		const none = { waiting: false, sorted: false, set_aside: false };
		keepReturn({ scope: get(measurementScope), opener: 'sorted:c0#1', top: 0, sectionTop: 0, open: { ...none, ...open }, full: none, names: {} });
		await shown(counts, lists);
	};

	it('keeps the counts and says they are old, until Retry works', async () => {
		await shown({});
		await leave();
		failCounts = true;
		await visitAgain();
		await vi.waitFor(() => { flushSync(); expect(words(host.querySelector('.old'))).toBe('Couldn’t refresh. Retry Reference: ref-0'); });
		// Beside the heading, so nothing under it moves.
		expect(host.querySelector('.loaded')!.textContent).not.toContain('Couldn’t refresh');
		expect(count('sorted')).not.toBeNull();
		failCounts = false;
		button('Retry')!.click();
		await vi.waitFor(() => { flushSync(); expect(host.textContent).not.toContain('Couldn’t refresh'); });
		await vi.waitFor(() => expect(document.activeElement?.id).toBe('corrected-title'));
	});
	it('leaves the focus where the person has gone while its Retry was being read', async () => {
		const reads = { counts: Promise.resolve(), trend: Promise.resolve() };
		await shown({}, {}, false, '.loaded', reads);
		failCounts = true;
		measurementGrain.set('weeks');
		await vi.waitFor(() => { flushSync(); expect(host.textContent).toContain('Couldn’t refresh'); });
		const answered = Promise.withResolvers<void>();
		reads.counts = answered.promise;
		failCounts = false;
		button('Retry')!.focus();
		button('Retry')!.click();
		const elsewhere = document.body.appendChild(document.createElement('input'));
		elsewhere.focus();
		answered.resolve();
		await vi.waitFor(() => { flushSync(); expect(host.textContent).not.toContain('Couldn’t refresh'); });
		await new Promise((done) => setTimeout(done, 20));
		expect(document.activeElement).toBe(elsewhere);
		elsewhere.remove();
	});
	it('keeps the rows of the lists left open, and of no other', async () => {
		await shown({ waiting: 2 }, { sorted: many(3), waiting: many(2) });
		await opened('sorted');
		await opened('waiting');
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(5); });
		count('waiting').click();
		flushSync();
		await leave();
		expect(Object.keys(rowsKept(keyFor(get(measurementScope))))).toEqual(['sorted']);
	});
	it('keeps an open list’s rows and says it could not be refreshed', async () => {
		await shown({}, { sorted: many(3) });
		await opened('sorted');
		await leave();
		failList = true;
		await visitAgain({ sorted: true });
		await vi.waitFor(() => { flushSync(); expect(words(host.querySelector('[role="alert"]'))).toBe('Couldn’t refresh.'); });
		// Beside the heading, so the rows under it do not move.
		expect(host.querySelector('.loaded [role="alert"]')).toBeNull();
		expect(rows()).toHaveLength(3);
		failList = false;
		button('Retry')!.click();
		await vi.waitFor(() => { flushSync(); expect(host.querySelector('[role="alert"]')).toBeNull(); });
	});
	it('reads again when the connection comes back, and moves no focus that is somewhere else', async () => {
		await shown({}, { sorted: many(3) });
		await opened('sorted');
		await leave();
		failCounts = true;
		await visitAgain({ sorted: true });
		await vi.waitFor(() => { flushSync(); expect(host.textContent).toContain('Couldn’t refresh.'); });
		count('sorted').focus();
		failCounts = false;
		connectionState.set('connected');
		await vi.waitFor(() => { flushSync(); expect(host.textContent).not.toContain('Couldn’t refresh'); });
		expect(rows()).toHaveLength(3);
		expect(document.activeElement).toBe(count('sorted'));
	});
	it('puts the focus on the heading when it was on a Retry that a reconnect took away', async () => {
		await shown({});
		await leave();
		failCounts = true;
		await visitAgain();
		await vi.waitFor(() => { flushSync(); expect(button('Retry')).toBeDefined(); });
		button('Retry')!.focus();
		failCounts = false;
		connectionState.set('connected');
		await vi.waitFor(() => { flushSync(); expect(document.activeElement?.id).toBe('corrected-title'); });
	});
	it('reads nothing on a reconnect when nothing failed', async () => {
		await shown({});
		const before = asked.length;
		connectionState.set('connected');
		await new Promise((done) => setTimeout(done, 50));
		expect(asked).toHaveLength(before);
	});
	it('says a "Show all" that failed could not load the rest, after the rows', async () => {
		await shown({ sorted_points: 9 }, { sorted: many(9) });
		await opened('sorted');
		failList = true;
		button('Show all')!.click();
		await vi.waitFor(() => { flushSync(); expect(words(host.querySelector('[role="alert"]'))).toBe('Couldn’t load the rest of this list.'); });
		expect(rows()).toHaveLength(5);
		expect(rows()[4].compareDocumentPosition(host.querySelector('[role="alert"]')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
		failList = false;
		button('Retry')!.click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(9); });
	});
	it('offers "Show all" again once a "Show all" that failed can be read, and adds no row until it is pressed', async () => {
		await shown({ sorted_points: 9 }, { sorted: many(9) });
		await opened('sorted');
		failList = true;
		button('Show all')!.click();
		await vi.waitFor(() => { flushSync(); expect(host.textContent).toContain('Couldn’t load the rest of this list.'); });
		button('Retry')!.focus();
		failList = false;
		connectionState.set('connected');
		await vi.waitFor(() => { flushSync(); expect(button('Show all 9')).toBeDefined(); });
		expect(rows()).toHaveLength(5);
		// The failure keeps its height, unseen, under the button.
		expect(host.querySelector('.problem .gone [role="alert"]')).not.toBeNull();
		expect(document.activeElement).toBe(button('Show all 9'));
		button('Show all 9')!.click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(9); });
		expect(host.querySelector('.problem')).toBeNull();
		await vi.waitFor(() => expect(document.activeElement).toBe(rows()[5]));
	});
	it.each(['its button', 'its count'])('offers a list that never opened once it can be read, and %s opens it', async (by) => {
		await shown({}, { sorted: many(3) });
		failList = true;
		count('sorted').click();
		await vi.waitFor(() => { flushSync(); expect(host.textContent).toContain('Couldn’t load this list.'); });
		failList = false;
		connectionState.set('connected');
		await vi.waitFor(() => { flushSync(); expect(button('Show this list')).toBeDefined(); });
		expect(button('Show this list')!.getAttribute('aria-label')).toBe(`Show this list: ${words(count('sorted'))}`);
		expect(rows()).toHaveLength(0);
		const pressed = by === 'its count' ? count('sorted') : button('Show this list')!;
		pressed.focus(); pressed.click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(3); });
		expect(button('Show this list')).toBeUndefined();
		await vi.waitFor(() => expect(document.activeElement).toBe(count('sorted')));
	});
	describe('a press whose read fails, and whose button goes with it, leaves the focus on the Retry said there', () => {
		/** Presses `name` with the focus on it while every read fails. */
		const pressAndFail = async (name: string, place: string) => {
			failList = failCounts = true;
			button(name)!.focus();
			button(name)!.click();
			await vi.waitFor(() => { flushSync(); expect(button(name)).toBeUndefined(); });
			await vi.waitFor(() => expect(document.activeElement).toBe(host.querySelector(`${place} .read-failed button`)));
			expect(words(document.activeElement)).toBe('Retry');
		};
		const recovered = async (name: string) => {
			failList = failCounts = false;
			connectionState.set('connected');
			await vi.waitFor(() => { flushSync(); expect(button(name)).toBeDefined(); });
		};
		it('Show all, then the Show all 9 that takes its place', async () => {
			await shown({ sorted_points: 9 }, { sorted: many(9) });
			await opened('sorted');
			await pressAndFail('Show all 9', '[data-list="sorted"]');
			await recovered('Show all 9');
			await pressAndFail('Show all 9', '[data-list="sorted"]');
		});
		it('Show this list', async () => {
			await shown({}, { sorted: many(3) });
			failList = true;
			count('sorted').click();
			await vi.waitFor(() => { flushSync(); expect(host.textContent).toContain('Couldn’t load this list.'); });
			await recovered('Show this list');
			await pressAndFail('Show this list', '[data-list="sorted"]');
		});
		it('Show updates', async () => {
			await shown({ waiting: 1 });
			await leave();
			failCounts = true;
			await shownAgain({ waiting: 2 }, {}, {});
			await vi.waitFor(() => { flushSync(); expect(host.textContent).toContain('Couldn’t refresh.'); });
			await recovered('Show updates');
			await pressAndFail('Show updates', '.old');
		});
	});
	it('takes no focus back from where the person has gone while a press was failing', async () => {
		await shown({ waiting: 1, sorted_points: 9 }, { sorted: many(9) });
		await opened('sorted');
		failList = true;
		button('Show all')!.focus();
		button('Show all')!.click();
		count('waiting').focus();
		await vi.waitFor(() => { flushSync(); expect(host.textContent).toContain('Couldn’t load the rest of this list.'); });
		await new Promise((done) => setTimeout(done, 20));
		expect(document.activeElement).toBe(count('waiting'));
	});
	it('puts the focus on the count when the list a "Show all" reads has shrunk to its first rows', async () => {
		const sorted = many(9);
		await shown({ sorted_points: 9 }, { sorted });
		await opened('sorted');
		sorted.length = 4;
		button('Show all')!.focus();
		button('Show all')!.click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(4); });
		await vi.waitFor(() => expect(document.activeElement).toBe(count('sorted')));
	});
	it('puts no failed list on the page when the heading’s Retry is pressed', async () => {
		await shown({ waiting: 3 }, { waiting: many(3), sorted: many(3) });
		await opened('sorted');
		await leave();
		failList = true;
		await shownAgain({ waiting: 3 }, { waiting: many(3), sorted: many(3) }, { sorted: true });
		await vi.waitFor(() => { flushSync(); expect(host.textContent).toContain('Couldn’t refresh.'); });
		count('waiting').click();
		await vi.waitFor(() => { flushSync(); expect(host.textContent).toContain('Couldn’t load this list.'); });
		failList = false;
		host.querySelector<HTMLButtonElement>('.old button')!.click();
		await vi.waitFor(() => { flushSync(); expect(host.querySelector('.old button')).toBeNull(); });
		expect(rows()).toHaveLength(3);
		expect(host.querySelector('[data-list="waiting"] .problem')).not.toBeNull();
	});
	it('says "Couldn’t refresh." steadily while the counts can be read and an open list cannot', async () => {
		await shown({}, { sorted: many(3) });
		await opened('sorted');
		await leave();
		failList = true;
		await visitAgain({ sorted: true });
		await vi.waitFor(() => { flushSync(); expect(host.textContent).toContain('Couldn’t refresh.'); });
		const said = host.querySelector('.old [role="alert"]');
		let left = false;
		const watch = new MutationObserver(() => { left ||= host.querySelector('.old [role="alert"]') !== said; });
		watch.observe(host, { childList: true, subtree: true });
		for (let turn = 0; turn < 3; turn++) {
			const before = asked.length;
			connectionState.set('disconnected');
			connectionState.set('connected');
			await vi.waitFor(() => expect(asked.slice(before).filter((url) => url.pathname.endsWith('/list'))).toHaveLength(1));
			await new Promise((done) => setTimeout(done, 20));
			flushSync();
		}
		watch.disconnect();
		expect(left).toBe(false);
	});
	it('changes nothing by itself when what it reads again has changed, and shows it on a press', async () => {
		await shown({ waiting: 1 }, { sorted: many(3) });
		await opened('sorted');
		await leave();
		failCounts = true;
		await shownAgain({ waiting: 2 }, { sorted: many(4) }, { sorted: true });
		await vi.waitFor(() => { flushSync(); expect(host.textContent).toContain('Couldn’t refresh.'); });
		button('Retry')!.focus();
		const before = words(host.querySelector('.loaded'));
		failCounts = false;
		connectionState.set('connected');
		await vi.waitFor(() => { flushSync(); expect(button('Show updates')).toBeDefined(); });
		expect(words(host.querySelector('.loaded'))).toBe(before);
		expect(document.activeElement).toBe(button('Show updates'));
		button('Show updates')!.click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(4); });
		await vi.waitFor(() => { flushSync(); expect(host.querySelector('.read-failed')).toBeNull(); });
		expect(document.activeElement?.id).toBe('corrected-title');
	});
	it('offers the counts once a first load that failed can be read, and shows them on a press', async () => {
		failCounts = true;
		await shown({}, {}, false, '.none .btn');
		failCounts = false;
		connectionState.set('connected');
		await vi.waitFor(() => { flushSync(); expect(button('Show your corrections')).toBeDefined(); });
		expect(host.querySelector('.loaded')).toBeNull();
		// The press draws the counts that were read, so a read that would fail now can't bring Retry back.
		failCounts = true;
		const reads = asked.length;
		button('Show your corrections')!.click();
		await vi.waitFor(() => { flushSync(); expect(host.querySelector('.loaded')).not.toBeNull(); });
		expect(asked).toHaveLength(reads);
		expect(button('Retry')).toBeUndefined();
	});
	it('presses nothing for an Enter still held down when the button it offers takes the focus', async () => {
		failCounts = true;
		await shown({}, {}, false, '.none .btn');
		button('Retry')!.focus();
		failCounts = false;
		connectionState.set('connected');
		await vi.waitFor(() => { flushSync(); expect(document.activeElement).toBe(button('Show your corrections')); });
		// A browser presses a button for each keydown of Enter that nothing prevented, repeats included.
		const enter = (repeat: boolean) => document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', repeat, bubbles: true, cancelable: true }));
		expect(enter(true)).toBe(false);
		expect(enter(false)).toBe(true);
	});
	it('offers the counts a slow Retry read once the person has gone on to something else, and draws those on a press', async () => {
		failCounts = true;
		const slowCounts = { counts: Promise.resolve(), trend: Promise.resolve() };
		await shown({}, {}, false, '.none .btn', slowCounts);
		const answered = Promise.withResolvers<void>();
		slowCounts.counts = answered.promise;
		failCounts = false;
		button('Retry')!.focus();
		button('Retry')!.click();
		const elsewhere = document.body.appendChild(document.createElement('input'));
		elsewhere.focus();
		answered.resolve();
		await vi.waitFor(() => { flushSync(); expect(button('Show your corrections')).toBeDefined(); });
		expect(host.querySelector('.loaded')).toBeNull();
		expect(document.activeElement).toBe(elsewhere);
		// Those counts are drawn, so a read that would fail again can't bring Retry back.
		failCounts = true;
		button('Show your corrections')!.focus();
		button('Show your corrections')!.click();
		await vi.waitFor(() => { flushSync(); expect(host.querySelector('.loaded')).not.toBeNull(); });
		await vi.waitFor(() => expect(document.activeElement?.id).toBe('corrected-title'));
		elsewhere.remove();
	});
	it('reads the counts again when a list it opens has emptied', async () => {
		const lists = { sorted: many(3) };
		const counts: Partial<Counts> = {};
		await shown(counts, lists);
		lists.sorted = []; counts.sorted_points = counts.sorted_corrections = 0;
		count('sorted').click();
		await vi.waitFor(() => { flushSync(); expect(count('sorted')).toBeNull(); });
	});
	it('loads a failed list between two rows at once when Retry is pressed', async () => {
		await shown({ waiting: 3, set_aside: 1 }, { waiting: many(3), sorted: many(2), set_aside: [point({ subject_key: 'read' })] }, true);
		await opened('waiting');
		failList = true;
		count('sorted').click();
		await vi.waitFor(() => { flushSync(); expect(button('Retry')).toBeDefined(); });
		failList = false;
		count('set_aside').click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(4); });
		layOut();
		button('Retry')!.click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(6); });
	});
	it('tries again by itself, for as long as it fails, without saying so again or taking Retry away', async () => {
		await shown({});
		await leave();
		vi.useFakeTimers();
		failCounts = true;
		await visitAgain();
		await vi.waitFor(() => { flushSync(); expect(button('Retry')).toBeDefined(); });
		const said = host.querySelector('.old [role="alert"]');
		const pressable = button('Retry');
		const before = asked.length;
		await vi.advanceTimersByTimeAsync(5_000 + 15_000 + 45_000 * 3);
		flushSync();
		expect(asked.length).toBe(before + 5);
		expect(host.querySelector('.old [role="alert"]')).toBe(said);
		expect(button('Retry')).toBe(pressable);
		expect(pressable!.getAttribute('aria-disabled')).not.toBe('true');
		failCounts = false;
		await vi.advanceTimersByTimeAsync(45_000);
		flushSync();
		expect(button('Retry')).toBeUndefined();
		const after = asked.length;
		await vi.advanceTimersByTimeAsync(200_000);
		expect(asked.length).toBe(after);
	});
	it('tries a failed list again by itself, and stops when the person leaves', async () => {
		vi.useFakeTimers();
		await shown({}, { sorted: many(3) });
		failList = true;
		count('sorted').click();
		await vi.waitFor(() => { flushSync(); expect(host.textContent).toContain('Couldn’t load this list.'); });
		failList = false;
		await vi.advanceTimersByTimeAsync(5_000);
		flushSync();
		expect(button('Show this list')).toBeDefined();
		const recovered = asked.length;
		await vi.advanceTimersByTimeAsync(200_000);
		expect(asked.length).toBe(recovered);
		failList = true;
		button('Show this list')!.click();
		await vi.waitFor(() => { flushSync(); expect(host.querySelector('[role="alert"]')).not.toBeNull(); });
		await leave();
		const after = asked.length;
		await vi.advanceTimersByTimeAsync(200_000);
		expect(asked.length).toBe(after);
	});
	it('says a counts Retry that fails again a second time', async () => {
		await shown({});
		await leave();
		failCounts = true;
		await visitAgain();
		await vi.waitFor(() => { flushSync(); expect(button('Retry')).toBeDefined(); });
		const said = host.querySelector('.old [role="alert"]');
		const pressed = button('Retry')!;
		pressed.focus(); pressed.click();
		await vi.waitFor(() => { flushSync(); expect(host.querySelector('.old [role="alert"]')).not.toBe(said); });
		expect(words(host.querySelector('.old [role="alert"]'))).toBe('Couldn’t refresh.');
		expect(document.activeElement).toBe(pressed);
	});
	it('says so when an open list had no rows to keep', async () => {
		failList = true;
		await visitAgain({ sorted: true });
		await vi.waitFor(() => { flushSync(); expect(words(host.querySelector('[data-list="sorted"] .under'))).toContain('Couldn’t load this list. Retry Reference: ref-1'); });
	});
	it('keeps nothing for someone else who signs in on the same page', async () => {
		user.set({ id: 'one', name: 'One' });
		await shown({}, { sorted: many(3) });
		await opened('sorted');
		await leave();
		user.set(null);
		user.set({ id: 'two', name: 'Two' });
		failCounts = true;
		component = mount(MeasurementCorrectedMistakes, { target: host = document.body.appendChild(document.createElement('div')) });
		await vi.waitFor(() => { flushSync(); expect(host.textContent).toContain('Couldn’t load your corrections.'); });
		expect(host.querySelector('.loaded')).toBeNull();
		user.set(null);
	});
});

describe('MeasurementCorrectedMistakes, what a row says', () => {
	const said = async (extra: Partial<Point>) => { await shown({}, { sorted: [point(extra)] }); await opened('sorted'); return words(rows()[0]); };

	it('says what went wrong, the work and how it ended, and no number for an only point', async () => {
		expect(await said({})).toBe('Dec 9 · Research agent · on “Q3 supplier letter” What went wrong: “I copied the address from last year’s letter.” AboutQ3 supplier letterResolutionFixed.');
	});
	it('numbers a point whose correction has more than one', async () => {
		expect(await said({ point: 2, points: 2 })).toContain('on “Q3 supplier letter” · point 2');
	});
	it('shortens a long name in the middle, wherever it is shown', async () => {
		const long = (end: string) => `Community events venue booking and holiday closure checks, ${end}`;
		const row = await said({
			source: { kind: 'doc_comment', thread_id: 't1', artifact_id: 'a1', path: 'letter.md', title: long('letter 7'), comment_id: 'm1' },
			about: [{ task_id: 'k1', title: long('part 9'), step_id: 's1', step_title: long('step 4') }],
			instruction_file: { path: 'standards/departments/parks-and-recreation/facilities/community-centers/north-side/opening-hours.md', name: null },
		});
		for (const end of ['letter 7”', 'step 4)', 'opening-hours.md']) expect(row).toContain(end);
		expect(row?.match(/…/g)).toHaveLength(3);
	});
	it('names an instruction file by its path, since every skill shares one name', async () => {
		await said({ instruction_file: { path: 'skills/price-comparison/SKILL.md', name: 'SKILL.md' } });
		expect(names()).toContain('skills/price-comparison/SKILL.md');
	});
	it('gives each task its own line, and shows three of many until asked', async () => {
		await said({ about: Array.from({ length: 9 }, (_, index) => ({ task_id: `k${index}`, title: `Letter ${index + 1}`, step_id: null, step_title: null })) });
		expect(names()).toEqual(['Letter 1', 'Letter 2', 'Letter 3', 'Fixed.']);
		const all = button('Show all 9')!;
		all.click();
		flushSync();
		expect(names()).toHaveLength(10);
		expect(words(all)).toBe('Show fewer');
	});
	it('still shows every task it showed when the person comes back', async () => {
		const about = Array.from({ length: 9 }, (_, index) => ({ task_id: `k${index}`, title: `Letter ${index + 1}`, step_id: null, step_title: null }));
		await said({ about });
		const none = { waiting: false, sorted: false, set_aside: false };
		keepReturn({ scope: get(measurementScope), opener: 'sorted:c1#1', top: 0, sectionTop: 0, open: { ...none, sorted: true }, full: none, names: { 'sorted:c1#1': true } });
		await unmount(component!);
		host.remove();
		await shown({}, { sorted: [point({ about })] });
		expect(names()).toHaveLength(10);
		expect(button('Show fewer')).toBeDefined();
	});
	it('offers no "Show all" for a fourth task alone', async () => {
		await said({ about: Array.from({ length: 4 }, (_, index) => ({ task_id: `k${index}`, title: `Letter ${index + 1}`, step_id: null, step_title: null })) });
		expect(names()).toHaveLength(5);
		expect(button('Show all')).toBeUndefined();
	});
	it('says the day where the person is, not the day in UTC', async () => {
		vi.stubEnv('TZ', 'America/Los_Angeles');
		await shown({ since: '2026-12-04T04:00:00+00:00' }, { sorted: [point({ made_at: '2026-12-10T05:30:00+00:00' })] });
		await opened('sorted');
		expect(words(host.querySelector('.note'))).toBe('Since Dec 3:');
		expect(words(rows()[0])).toMatch(/^Dec 9 · /);
	});
	it('names its link by its agent and day too, so links read apart', async () => {
		await said({ source: { kind: 'message', thread_id: 't1', message_id: 'm', seq: 1 } });
		expect(rows()[0].querySelector('button')!.getAttribute('aria-label')).toBe('in chat, Research agent, Dec 9');
	});
	it('says what is not recorded for one sorted before this was kept', async () => {
		const text = await said({ went_wrong: null, about: null });
		expect(text).toContain('What went wrong: not recorded');
		expect(text).not.toContain('About');
	});
	it('says a stated rule had no wrong call', async () => {
		expect(await said({ went_wrong: null, about: [], outcome: 'instruction' })).toContain('You stated a rule. No mistake was recorded.');
	});
	it('names no task or file from Local only work', async () => {
		const text = await said({ about: [{ task_id: 'k1', title: 'Welcome letters', step_id: 's', step_title: 'Draft' }, { task_id: 'k2', title: null, step_id: null, step_title: null, private: true }], instruction_file: { path: null, name: null, private: true } });
		expect(names()).toEqual(['Welcome letters (Draft)', '1 task in Local only work', 'a file in Local only work', 'Fixed.']);
		expect(text).toContain('Instruction written ina file in Local only work');
	});
	it.each<[Partial<Point>, string]>([
		[{ outcome: 'instruction' }, 'Written into an instruction.'], [{ outcome: 'workflow' }, 'Written into a workflow.'], [{ outcome: 'lesson' }, 'Saved as a lesson.'],
		[{ outcome: 'watch' }, 'Watched for a repeat.'], [{ outcome: 'dropped', outcome_reason: 'it was right.' }, 'Dropped: it was right.'], [{ outcome: null }, 'Not recorded.'],
	])('ended %o', async (extra, sentence) => {
		expect(await said(extra)).toContain(`Resolution${sentence}`);
	});

	it('made in Local only work gives its date, its agent and the way there, and nothing else', async () => {
		await shown({}, { sorted: [{ subject_key: 'c1', point: 1, made_at: '2026-12-09T17:20:00+00:00', agent_id: 't1', agent_name: 'Research agent', private: true, source: { kind: 'message', thread_id: 't1', message_id: 'm1', seq: 4 } }] });
		await opened('sorted');
		expect(words(rows()[0])).toBe('Dec 9 · Research agent · in Local only work Open it to read it.');
	});

	it('made in an ordinary Local only chat leaves out the name, which may repeat what was said there', async () => {
		await shown({}, { sorted: [{ subject_key: 'c1', point: 1, made_at: '2026-12-09T17:20:00+00:00', agent_id: 't1', agent_name: null, private: true, source: { kind: 'message', thread_id: 't1', message_id: 'm1', seq: 4 } }] });
		await opened('sorted');
		expect(words(rows()[0])).toBe('Dec 9 · in Local only work Open it to read it.');
		expect(rows()[0].querySelector('button')!.getAttribute('aria-label')).toBe('in Local only work, Dec 9');
	});
});

describe('MeasurementCorrectedMistakes, coming back to a row that is not drawn any more', () => {
	const some = (total: number) => ({ sorted_points: total, sorted_corrections: total });
	/** Leaves by the row `key`, then comes back to `after`. */
	async function back(before: Point[], key: string, after: Point[]) {
		await shown(some(before.length), { sorted: before });
		await opened('sorted');
		const none = { waiting: false, sorted: false, set_aside: false };
		keepReturn({ scope: get(measurementScope), opener: `sorted:${key}#1`, top: 0, sectionTop: 0, open: { ...none, sorted: true }, full: none, names: {} });
		await unmount(component!);
		host.remove();
		await shown(some(after.length), { sorted: after }, true);
	}
	const row = (key: string) => host.querySelector(`[data-opener="sorted:${key}#1"]`);

	it('puts the focus on the row while it is there', async () => {
		await back(many(3), 'c1', [point({ subject_key: 'new' }), ...many(3)]);
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(4); });
		expect(document.activeElement).toBe(row('c1'));
	});
	it('puts it on the count when the row left', async () => {
		await back(many(3), 'c1', many(3).filter((item) => item.subject_key !== 'c1'));
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(2); });
		await vi.waitFor(() => expect(document.activeElement).toBe(count('sorted')));
	});
	it('puts it on the count when a new correction moved the row behind "Show all"', async () => {
		await back(many(6), 'c5', [point({ subject_key: 'new' }), ...many(6)]);
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(5); expect(row('c5')).toBeNull(); });
		await vi.waitFor(() => expect(document.activeElement).toBe(count('sorted')));
	});
	it('puts it on the heading when the count left too', async () => {
		await back(many(1), 'c0', []);
		await vi.waitFor(() => { flushSync(); expect(count('sorted')).toBeNull(); });
		await vi.waitFor(() => expect(document.activeElement?.id).toBe('corrected-title'));
	});
	it('leaves it where the person has put it since', async () => {
		const elsewhere = document.body.appendChild(document.createElement('button'));
		await back(many(3), 'c1', many(1));
		elsewhere.focus();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(1); });
		await new Promise((done) => setTimeout(done, 20));
		expect(document.activeElement).toBe(elsewhere);
		elsewhere.remove();
	});
});

describe('MeasurementCorrectedMistakes, a row whose chat is gone', () => {
	const inChat = (key: string, thread: string) => point({ subject_key: key, agent_id: thread, source: { kind: 'message', thread_id: thread, message_id: 'm', seq: 1 } });
	/** The status read says the chat is gone; `after` is what the server lists from then on. */
	async function pressed(before: Point[], after: Point[]) {
		await shown({ sorted_points: before.length, sorted_corrections: before.length }, { sorted: before });
		await opened('sorted');
		vi.stubGlobal('fetch', vi.fn(async (address: string) => {
			const url = new URL(address, 'http://x');
			if (url.pathname.includes('/status')) return { ok: false, status: 404, json: async () => ({}) };
			if (url.pathname.endsWith('/list')) return { ok: true, status: 200, json: async () => ({ items: after, next_offset: null }) };
			if (url.pathname.endsWith('/trend')) return failTrend ? { ok: false, status: 500, json: async () => ({ reference: 'ref-2' }) } : { ok: true, status: 200, json: async () => trendAnswer };
			return { ok: true, status: 200, json: async () => ({ ...COUNTS, sorted_points: after.length, sorted_corrections: after.length, groups: GROUPS }) };
		}));
		rows()[0].querySelector('button')!.click();
	}
	const told = () => get(toasts).map((toast) => toast.message);
	beforeEach(() => { for (const toast of get(toasts)) toasts.dismiss(toast.id); });

	it('keeps the rows being read in place when the waiting list above leaves with the same press', async () => {
		const sorted = [inChat('a', 't1'), inChat('b', 'gone'), inChat('c', 't1')], left = [sorted[0], sorted[2]];
		await shown({ waiting: 1, sorted_points: 3, sorted_corrections: 3 }, { waiting: [point({ subject_key: 'w', point: null })], sorted }, true);
		await opened('waiting');
		count('sorted').click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(4); });
		layOut();
		// What closes up is still closing when the section measures.
		vi.spyOn(Element.prototype, 'animate').mockImplementation(() => ({ cancel() {}, currentTime: 0 }) as unknown as Animation);
		host.scrollTop = 150;
		vi.stubGlobal('fetch', vi.fn(async (address: string) => {
			const url = new URL(address, 'http://x');
			if (url.pathname.includes('/status')) return { ok: false, status: 404, json: async () => ({}) };
			if (url.pathname.endsWith('/list')) return { ok: true, status: 200, json: async () => ({ items: left, next_offset: null }) };
			return { ok: true, status: 200, json: async () => ({ ...COUNTS, waiting: 0, sorted_points: 2, sorted_corrections: 2, groups: GROUPS }) };
		}));
		rows()[2].querySelector('button')!.click();
		await vi.waitFor(() => { flushSync(); expect(told()).toHaveLength(1); });
		expect(count('waiting')).toBeNull();
		expect(host.scrollTop).toBe(50);
	});

	it('keeps them in place too when the pressed row was the last of its list, so both lists leave', async () => {
		const sorted = [inChat('a', 't1'), inChat('b', 't1')];
		await shown({ waiting: 1, sorted_points: 2, sorted_corrections: 2, set_aside: 1 }, { waiting: [point({ subject_key: 'w', point: null })], sorted, set_aside: [inChat('c', 'gone')] }, true);
		await opened('waiting');
		count('sorted').click(); count('set_aside').click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(4); });
		layOut();
		vi.spyOn(Element.prototype, 'animate').mockImplementation(() => ({ cancel() {}, currentTime: 0 }) as unknown as Animation);
		host.scrollTop = 150;
		vi.stubGlobal('fetch', vi.fn(async (address: string) => {
			const url = new URL(address, 'http://x');
			if (url.pathname.includes('/status')) return { ok: false, status: 404, json: async () => ({}) };
			if (url.pathname.endsWith('/list')) return { ok: true, status: 200, json: async () => ({ items: sorted, next_offset: null }) };
			return { ok: true, status: 200, json: async () => ({ ...COUNTS, waiting: 0, sorted_points: 2, sorted_corrections: 2, groups: GROUPS }) };
		}));
		rows()[3].querySelector('button')!.click();
		await vi.waitFor(() => { flushSync(); expect(told()).toHaveLength(1); });
		expect(count('waiting')).toBeNull();
		expect(count('set_aside')).toBeNull();
		expect(host.scrollTop).toBe(50);
	});

	it('takes the row out with its count, says why, and puts the focus on the count', async () => {
		await pressed([inChat('a', 'gone'), inChat('b', 't1')], [inChat('b', 't1')]);
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(1); expect(words(count('sorted'))).toBe('1 point'); });
		await vi.waitFor(() => expect(told()).toEqual(['That chat was deleted, so its corrections are no longer listed.']));
		expect(host.querySelector('[role="alert"]')).toBeNull();
		expect(document.activeElement).toBe(count('sorted'));
	});
	it('that was the last one takes the count with it and puts the focus on the heading', async () => {
		await pressed([inChat('a', 'gone')], []);
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(0); expect(count('sorted')).toBeNull(); });
		await vi.waitFor(() => expect(document.activeElement?.id).toBe('corrected-title'));
	});
	it('that the server still lists keeps the row, and says there what happens next', async () => {
		await pressed([inChat('a', 'gone')], [inChat('a', 'gone')]);
		await vi.waitFor(() => { flushSync(); expect(words(host.querySelector('[role="alert"]'))).toBe('That chat was deleted. Its corrections leave this list when it next loads.'); });
		expect(rows()).toHaveLength(1);
		expect(told()).toEqual([]);
	});
});

describe('MeasurementCorrectedMistakes, opening a row', () => {
	it('that the server fails shows its reference on the row, and records the list opened and the failure', async () => {
		const recorded = vi.spyOn(productEvents, 'emitProductEvent').mockImplementation(() => {});
		await shown({}, { sorted: [point()] });
		await opened('sorted');
		vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 500, json: async () => ({ reference: 'ref-2' }) })));
		rows()[0].querySelector('button')!.click();
		await vi.waitFor(() => { flushSync(); expect(words(rows()[0])).toContain('Couldn’t open it. Try again.Reference: ref-2'); });
		expect(recorded.mock.calls).toEqual([
			['measurement', 'corrected_list_opened', { list: 'sorted' }],
			['measurement', 'corrected_point_opened', { list: 'sorted', opened: 'correction', outcome: 'failed', why: 'unreachable' }],
		]);
		recorded.mockRestore();
	});
});

describe('MeasurementCorrectedMistakes, the trend', () => {
	const trendBox = () => host.querySelector('.trend')!;
	it('shows the waiting count without a trend before the first sorting request', async () => {
		trendAnswer = { since: null, periods: [], pending: null, breaks: [] };
		await shown({ since: null, waiting: 3, sorted_points: 0, sorted_corrections: 0 });
		await vi.waitFor(() => { flushSync(); expect(trendBox()).toBeNull(); });
		expect(words(count('waiting'))).toBe('3 corrections');
		expect(host.querySelector('[role="alert"]')).toBeNull();
	});
	it('leaves the trend out when its empty reply arrives before the counts', async () => {
		trendAnswer = { since: null, periods: [], pending: null, breaks: [] };
		const countsRead = Promise.withResolvers<void>();
		const trendRead = Promise.withResolvers<void>();
		await shown({ since: null, sorted_points: 0, sorted_corrections: 0, any_recorded: false }, {}, false, '.trend .skeleton', { counts: countsRead.promise, trend: trendRead.promise });
		trendRead.resolve();
		await vi.waitFor(() => { flushSync(); expect(trendBox()).toBeNull(); });
		expect(host.querySelector('.loaded, [role="alert"]')).toBeNull();
		countsRead.resolve();
		await vi.waitFor(() => { flushSync(); expect(words(host.querySelector('.loaded'))).toBe('No corrections recorded.'); });
		expect(host.querySelector('.trend, [role="alert"]')).toBeNull();
	});
	it('holds the loading unit’s height while its first read is out: not once it fails out of the window, nor once drawn', async () => {
		const held = () => ['holding', 'by-day'].map((name) => trendBox().classList.contains(name));
		const again = async () => { await unmount(component!); component = null; host.remove(); measurementScope.set({ project: `prj-${++scopes}`, agent: null }); await shown({}); };
		silentTrend = true;
		await shown({});
		await vi.waitFor(() => { flushSync(); expect(trendBox().querySelector('.skeleton')).not.toBeNull(); });
		expect(held()).toEqual([true, true]);
		measurementGrain.set('weeks');
		flushSync();
		expect(held()).toEqual([true, false]);
		silentTrend = false; failTrend = true;
		await again();
		await vi.waitFor(() => { flushSync(); expect(host.textContent).toContain('Couldn’t load the chart.'); });
		expect(trendBox().classList.contains('holding')).toBe(false);
		failTrend = false; trendAnswer = DRAWN;
		await again();
		await vi.waitFor(() => { flushSync(); expect(host.querySelector('.trend svg[role="img"]')).not.toBeNull(); });
		expect(trendBox().classList.contains('holding')).toBe(false);
		const source = readFileSync('src/lib/components/MeasurementCorrectedTrend.svelte', 'utf8');
		expect(source).toContain('.holding{--chart-loading-block-size:402px;min-height:var(--chart-loading-block-size);');
		expect(source).toContain('@container corrected (max-width:30rem){ .holding{--chart-loading-block-size:674px} .holding.by-day{--chart-loading-block-size:613px} }');
	});
	const chart = () => host.querySelector('.trend svg[role="img"]');
	/** jsdom lays nothing out, so nothing is in the window unless a test says so. */
	const allInWindow = () => {
		Element.prototype.scrollTo = vi.fn();
		vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue({ top: 0, bottom: 100 } as DOMRect);
	};
	it('shows the first failure’s reference while it tries again, and a blank line in its place when there is none', async () => {
		failTrend = true;
		await shown({});
		await vi.waitFor(() => { flushSync(); expect(words(trendBox())).toContain('Trying again.'); });
		const line = () => trendBox().querySelector('.trying > .reference');
		expect(words(line())).toBe('Reference: ref-2');
		expect(line()!.closest('[aria-hidden="true"], [inert]')).toBeNull();
		noReference = true;
		measurementScope.set({ project: `prj-${++scopes}`, agent: null });
		await vi.waitFor(() => { flushSync(); expect(words(line())).toBe(''); });
	});
	it('offers a chart that can be read again where its failure is in the window, and draws it on a press', async () => {
		allInWindow();
		failTrend = true;
		await shown({}, {}, true);
		await vi.waitFor(() => { flushSync(); expect(words(trendBox())).toContain('Couldn’t load the chart.'); });
		failTrend = false; trendAnswer = DRAWN;
		connectionState.set('connected');
		await vi.waitFor(() => { flushSync(); expect(button('Show the chart')).toBeDefined(); });
		expect(chart()).toBeNull();
		// It failed in the window, so it keeps the loading height until the chart is drawn.
		expect(trendBox().classList.contains('holding')).toBe(true);
		// The failure keeps its height, unseen, under the button.
		expect(trendBox().querySelector('.gone [role="alert"]')).not.toBeNull();
		// The press draws the chart that was read, so a read that would fail again can't bring Retry back.
		failTrend = true;
		button('Show the chart')!.focus();
		button('Show the chart')!.click();
		await vi.waitFor(() => { flushSync(); expect(chart()).not.toBeNull(); });
		expect(button('Retry')).toBeUndefined();
		expect(trendBox().classList.contains('holding')).toBe(false);
		await vi.waitFor(() => expect(document.activeElement).toBe(trendBox().querySelector('h4')));
	});
	it('goes to the chart’s own heading after a Retry that drew it, and never draws one read for another project', async () => {
		allInWindow();
		failTrend = true;
		await shown({}, {}, true);
		await vi.waitFor(() => { flushSync(); expect(words(trendBox())).toContain('Couldn’t load the chart.'); });
		failTrend = false; trendAnswer = DRAWN;
		connectionState.set('connected');
		await vi.waitFor(() => { flushSync(); expect(button('Show the chart')).toBeDefined(); });
		connectionState.set('disconnected');
		failTrend = true;
		measurementScope.set({ project: `prj-${++scopes}`, agent: null });
		await vi.waitFor(() => { flushSync(); expect(button('Show the chart')).toBeUndefined(); expect(words(trendBox())).toContain('Couldn’t load the chart. Trying again.'); });
		connectionState.set('connected');
		await vi.waitFor(() => { flushSync(); expect(trendBox().querySelector('.read-failed button')).not.toBeNull(); });
		trendBox().querySelector<HTMLButtonElement>('.read-failed button')!.click();
		await new Promise((done) => setTimeout(done, 50));
		flushSync();
		expect(chart()).toBeNull();
		failTrend = false;
		const retry = trendBox().querySelector<HTMLButtonElement>('.read-failed button')!;
		retry.focus();
		retry.click();
		await vi.waitFor(() => { flushSync(); expect(chart()).not.toBeNull(); });
		await vi.waitFor(() => expect(document.activeElement).toBe(trendBox().querySelector('h4')));
	});
	it('offers what a slow Retry read, without taking the focus, once the person has gone on to something else', async () => {
		allInWindow();
		failTrend = true;
		const slowTrend = { counts: Promise.resolve(), trend: Promise.resolve() };
		await shown({}, {}, true, '.loaded', slowTrend);
		await vi.waitFor(() => { flushSync(); expect(words(trendBox())).toContain('Couldn’t load the chart.'); });
		connectionState.set('connected');
		await vi.waitFor(() => { flushSync(); expect(trendBox().querySelector('.read-failed button')).not.toBeNull(); });
		const answered = Promise.withResolvers<void>();
		slowTrend.trend = answered.promise;
		failTrend = false; trendAnswer = DRAWN;
		const retry = trendBox().querySelector<HTMLButtonElement>('.read-failed button')!;
		retry.focus();
		retry.click();
		const elsewhere = document.body.appendChild(document.createElement('input'));
		elsewhere.focus();
		answered.resolve();
		await vi.waitFor(() => { flushSync(); expect(button('Show the chart')).toBeDefined(); });
		expect(chart()).toBeNull();
		expect(document.activeElement).toBe(elsewhere);
		failTrend = true;
		button('Show the chart')!.focus();
		button('Show the chart')!.click();
		await vi.waitFor(() => { flushSync(); expect(chart()).not.toBeNull(); });
		await vi.waitFor(() => expect(document.activeElement).toBe(trendBox().querySelector('h4')));
		elsewhere.remove();
	});
	it('draws a chart that can be read again with no press where its failure is out of the window', async () => {
		failTrend = true;
		await shown({}, {}, true);
		await vi.waitFor(() => { flushSync(); expect(words(trendBox())).toContain('Couldn’t load the chart.'); });
		expect(trendBox().classList.contains('holding')).toBe(false);
		failTrend = false; trendAnswer = DRAWN;
		connectionState.set('connected');
		await vi.waitFor(() => { flushSync(); expect(chart()).not.toBeNull(); });
		expect(button('Show the chart')).toBeUndefined();
		expect(host.querySelector('[role="alert"]')).toBeNull();
	});
	it('offers "Show all" for a period by its rows, not its corrections', async () => {
		trendAnswer = DRAWN;
		await shown({ sorted_points: 7, sorted_corrections: 3 }, { sorted: many(7) });
		await vi.waitFor(() => { flushSync(); expect(button('Show corrections by day')).toBeDefined(); });
		const recorded = vi.spyOn(productEvents, 'emitProductEvent').mockImplementation(() => {});
		button('Show corrections by day')!.click();
		flushSync();
		expect(recorded).toHaveBeenCalledWith('measurement', 'corrected_periods_opened');
		const week = host.querySelector<HTMLButtonElement>('[data-opener="day/2026-12-07"]')!;
		expect(words(week)).toBe('3');
		week.click();
		await vi.waitFor(() => { flushSync(); expect(button('Show all 7')).toBeDefined(); });
		expect(rows()).toHaveLength(5);
	});

	/** A visit that drew a chart, then one whose reads answer as set. */
	async function again(fail: () => void) {
		trendAnswer = DRAWN;
		await shown({});
		await vi.waitFor(() => { flushSync(); expect(host.querySelector('.trend svg[role="img"]')).not.toBeNull(); });
		await unmount(component!); component = null; host.remove();
		fail();
		await shown({});
	}
	const refreshLines = () => [...host.querySelectorAll('[role="alert"]')].map(words);
	const refreshing = () => host.querySelector('.refreshing')!.classList.contains('on');
	const lastList = () => asked.filter((url) => url.pathname.endsWith('/list')).at(-1)!;
	/** A project's chart is on screen with its periods shown, then another project is chosen, whose reads answer when told to. */
	async function switched() {
		trendAnswer = DRAWN;
		const reads = { counts: Promise.resolve(), trend: Promise.resolve() };
		await shown({}, { sorted: [point()] }, false, '.loaded', reads);
		await vi.waitFor(() => { flushSync(); expect(button('Show corrections by day')).toBeDefined(); });
		button('Show corrections by day')!.click();
		flushSync();
		const counts = Promise.withResolvers<void>(), chart = Promise.withResolvers<void>();
		Object.assign(reads, { counts: counts.promise, trend: chart.promise });
		const before = get(measurementScope).project, after = `prj-${++scopes}`;
		measurementScope.set({ project: after, agent: null });
		flushSync();
		return { before, after, counts, chart };
	}
	it('opens a period for the project its chart was read for, when the new chart lands before the new counts', async () => {
		const { after, counts, chart } = await switched();
		const old = count('day/2026-12-07');
		trendAnswer = { ...DRAWN, periods: [{ ...DRAWN.periods[0], corrections: 9 }] };
		chart.resolve();
		await vi.waitFor(() => { flushSync(); expect(words(count('day/2026-12-07'))).toBe('9'); });
		expect(old).toBeDefined();
		expect(refreshing()).toBe(true);
		await opened('day/2026-12-07');
		expect(lastList().searchParams.get('project')).toBe(after);
		// The counts landing closes their own lists only: this one is already the new project's.
		counts.resolve();
		await vi.waitFor(() => { flushSync(); expect(refreshing()).toBe(false); }, { timeout: 5_000 });
		expect(rows()).toHaveLength(1);
	});
	it('says it is refreshing until the chart has landed too, and opens the old chart’s periods for the old project', async () => {
		const { before, counts, chart } = await switched();
		counts.resolve();
		await vi.waitFor(() => { flushSync(); expect(asked.filter((url) => url.pathname.endsWith('/overview'))).toHaveLength(2); });
		await new Promise((done) => setTimeout(done, 1_000));
		flushSync();
		expect(refreshing()).toBe(true);
		await opened('day/2026-12-07');
		expect(lastList().searchParams.get('project')).toBe(before);
		chart.resolve();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(0); });
		await vi.waitFor(() => { flushSync(); expect(refreshing()).toBe(false); }, { timeout: 5_000 });
	});
	describe('with an open period that could not be refreshed', () => {
		const trendReads = () => vi.mocked(fetch).mock.calls.filter(([address]) => String(address).includes('/trend')).map(([, init]) => init!.signal!);
		beforeEach(async () => {
			trendAnswer = DRAWN;
			await shown({}, { sorted: [point()] });
			await vi.waitFor(() => { flushSync(); expect(button('Show corrections by day')).toBeDefined(); });
			button('Show corrections by day')!.click();
			flushSync();
			await opened('day/2026-12-07');
			// The same selection read again, its list failing.
			failList = true;
			measurementScope.set({ ...get(measurementScope) });
			measurementGrain.set('weeks'); flushSync();
			measurementGrain.set('days'); flushSync();
			await vi.waitFor(() => { flushSync(); expect(refreshLines()).toEqual(['Couldn’t refresh.']); });
			silentTrend = true;
		});
		it('Retry stops the chart’s read already out before it starts its own', async () => {
			const before = trendReads().length;
			connectionState.set('connected');
			await vi.waitFor(() => expect(trendReads()).toHaveLength(before + 1));
			button('Retry')!.click();
			await vi.waitFor(() => expect(trendReads()).toHaveLength(before + 2));
			expect(trendReads().filter((signal) => !signal.aborted && trendReads().indexOf(signal) >= before)).toHaveLength(1);
		});
		it('and a chart that then fails too, it is one read that tries again, not two', async () => {
			silentTrend = false; failTrend = true;
			button('Retry')!.click();
			await vi.waitFor(() => { flushSync(); expect(host.querySelector('.old')?.textContent).toContain('ref-2'); });
			const before = trendReads().length;
			connectionState.set('connected');
			await new Promise((done) => setTimeout(done, 100));
			expect(trendReads()).toHaveLength(before + 1);
		});
	});
	it('drops the previous period refresh notice when a new selection’s chart fails', async () => {
		trendAnswer = DRAWN;
		await shown({}, { sorted: [point()] });
		await vi.waitFor(() => { flushSync(); expect(button('Show corrections by day')).toBeDefined(); });
		button('Show corrections by day')!.click();
		flushSync();
		await opened('day/2026-12-07');

		failTrend = true;
		measurementGrain.set('weeks');
		await vi.waitFor(() => { flushSync(); expect(host.querySelector('.old')?.textContent).toContain('ref-2'); });
		failTrend = false;
		failList = true;
		measurementGrain.set('days');
		await vi.waitFor(() => { flushSync(); expect(host.querySelector('.old')?.textContent).toContain('ref-1'); });
		expect(rows()).toHaveLength(1);

		failTrend = true;
		measurementScope.set({ ...get(measurementScope), agent: 'another-agent' });
		await vi.waitFor(() => { flushSync(); expect(words(trendBox())).toContain('Couldn’t load the chart.'); });
		expect(host.querySelector('.trend svg[role="img"]')).toBeNull();
		expect(rows()).toHaveLength(0);
		expect(refreshLines()).not.toContain('Couldn’t refresh.');
	});
	it('says once that a chart it still draws could not be refreshed, and Retry reads it', async () => {
		await again(() => { failTrend = true; });
		await vi.waitFor(() => { flushSync(); expect(refreshLines()).toEqual(['Couldn’t refresh.']); });
		expect(host.querySelector('.old')!.textContent).toContain('ref-2');
		expect(host.querySelector('.trend svg[role="img"]')).not.toBeNull();
		failTrend = false;
		button('Retry')!.click();
		await vi.waitFor(() => { flushSync(); expect(refreshLines()).toEqual([]); });
		expect(document.activeElement?.id).toBe('corrected-title');
	});
	it('says it once when every read failed, and one Retry reads them all', async () => {
		await again(() => { failTrend = failCounts = true; });
		await vi.waitFor(() => { flushSync(); expect(refreshLines()).toEqual(['Couldn’t refresh.']); });
		await new Promise((done) => setTimeout(done, 50));
		flushSync();
		expect(refreshLines()).toEqual(['Couldn’t refresh.']);
		expect([...host.querySelectorAll('button')].filter((item) => words(item) === 'Retry')).toHaveLength(1);
		failTrend = failCounts = false;
		button('Retry')!.click();
		await vi.waitFor(() => { flushSync(); expect(refreshLines()).toEqual([]); });
	});
});

describe('MeasurementCorrectedMistakes, a switch of Days or Weeks that fails', () => {
	it('keeps the chart on screen under its own unit and says it could not be refreshed', async () => {
		trendAnswer = DRAWN;
		await shown({});
		await vi.waitFor(() => { flushSync(); expect(host.querySelector('.trend svg[role="img"]')).not.toBeNull(); });
		const unit = () => words(host.querySelector('.trend h4'));
		const before = unit();
		expect(before).toMatch(/by day$/);
		failTrend = true;
		measurementGrain.set('weeks');
		await vi.waitFor(() => { flushSync(); expect(host.querySelector('.old')?.textContent).toContain('Couldn’t refresh.'); });
		expect(host.querySelector('.trend svg[role="img"]')).not.toBeNull();
		expect(unit()).toBe(before);
	});
});

describe('MeasurementCorrectedMistakes, the breakdown control', () => {
	const tally = (key: string, count: number) => ({ key, count });
	const options = () => [...host.querySelectorAll<HTMLButtonElement>('[role="radiogroup"][aria-label="Group points by"] [role="radio"]')];
	const press = (at: number, key: string) => { options()[at].dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true })); flushSync(); };
	it('measures each bar against the largest row that has one, not the sum of the causes', async () => {
		groupsAnswer = { missed: 30, detail: 6, local: 0, cause: [tally('rule_gap', 12), tally('not_followed', 3)], ended: [], agent: [] };
		await shown({ sorted_points: 36, sorted_corrections: 36 });
		const length = (key: string) => host.querySelector<HTMLElement>(`tr[data-line="${key}"] .bar i`)?.style.width;
		expect([length('cause/rule_gap'), length('cause/not_followed'), length('cause/detail'), length('cause/miss')]).toEqual(['100%', '25%', '50%', undefined]);
	});

	it('is a radio group with one Tab stop, and arrows choose round the ends', async () => {
		groupsAnswer = { missed: 3, detail: 0, local: 0, cause: [tally('rule_gap', 3)], ended: [tally('fixed', 3)], agent: [{ ...tally('a', 2), name: 'Writer' }, { ...tally('b', 1), name: 'Planner' }] };
		await shown({ sorted_points: 3, sorted_corrections: 3 });
		const state = () => options().map((option) => [words(option), option.getAttribute('aria-checked'), option.tabIndex]);
		expect(state()).toEqual([['Cause', 'true', 0], ['Resolution', 'false', -1], ['Agent', 'false', -1]]);
		options()[0].focus();
		for (const [key, from, to] of [['ArrowRight', 0, 1], ['ArrowDown', 1, 2], ['ArrowRight', 2, 0], ['ArrowLeft', 0, 2], ['ArrowUp', 2, 1]] as const) {
			press(from, key);
			expect(document.activeElement).toBe(options()[to]);
			expect(options().map((option) => [option.getAttribute('aria-checked'), option.tabIndex])).toEqual(options().map((_, at) => at === to ? ['true', 0] : ['false', -1]));
		}
	});
	it('asks with the page’s unit and time zone, words each row’s recent points by that unit, and opens a group by a press anywhere on its row', async () => {
		groupsAnswer = { missed: 3, detail: 0, local: 0, missed_recent: 0, cause: [{ ...tally('rule_gap', 3), recent: 2 }], ended: [tally('fixed', 3)], agent: [] };
		await shown({ sorted_points: 3, sorted_corrections: 3 }, { 'cause/rule_gap': many(3) } as Partial<Record<ListId, Point[]>>);
		const read = () => asked.filter((url) => url.pathname.endsWith('/overview')).at(-1)!.searchParams;
		expect([read().get('grain'), read().get('timezone')]).toEqual(['days', Intl.DateTimeFormat().resolvedOptions().timeZone]);
		const recents = () => [...host.querySelectorAll('.recent')].map(words);
		expect(recents()).toEqual(['none in the last 7 days', '2 in the last 7 days']);
		measurementGrain.set('weeks');
		await vi.waitFor(() => { flushSync(); expect(recents()).toEqual(['none in the last 4 weeks', '2 in the last 4 weeks']); });
		expect(read().get('grain')).toBe('weeks');
		const row = host.querySelector<HTMLElement>('tr[data-line="cause/rule_gap"]')!;
		const opener = row.querySelector('button')!;
		expect(opener.getAttribute('aria-expanded')).toBe('false');
		row.querySelector<HTMLElement>('th')!.click();
		await vi.waitFor(() => { flushSync(); expect(opener.getAttribute('aria-expanded')).toBe('true'); });
		expect(document.activeElement).toBe(opener);
		opener.click();
		await vi.waitFor(() => { flushSync(); expect(opener.getAttribute('aria-expanded')).toBe('false'); });
	});
	it('records one heading impression per visit after it enters the viewport', async () => {
		const recorded = vi.spyOn(productEvents, 'emitProductEvent').mockImplementation(() => {});
		const callbacks: Array<(entries: { isIntersecting: boolean }[]) => void> = [];
		vi.stubGlobal('IntersectionObserver', class {
			constructor(callback: (entries: { isIntersecting: boolean }[]) => void) { callbacks.push(callback); }
			observe() {} disconnect() {}
		});
		await shown({});
		const seen = () => recorded.mock.calls.filter(([, action]) => action === 'corrected_overview_seen');
		callbacks[0]([{ isIntersecting: false }]);
		expect(seen()).toEqual([]);
		callbacks[0]([{ isIntersecting: true }]);
		callbacks[0]([{ isIntersecting: true }]);
		expect(seen()).toEqual([['measurement', 'corrected_overview_seen']]);
	});
	it('drills into Local only chats and limits grouping events to public categories', async () => {
		const recorded = vi.spyOn(productEvents, 'emitProductEvent').mockImplementation(() => {});
		groupsAnswer = {
			missed: 1, detail: 0, local: 2, cause: [tally('rule_gap', 1)], ended: [tally('none', 1)],
			agent: [{ ...tally('opaque-id', 1), name: 'Ordinary chat title' }, { ...tally('local_chats', 2), name: null }],
		};
		await shown({ sorted_points: 3 }, { sorted: [point()] });
		const open = (key: string) => host.querySelector<HTMLButtonElement>(`[data-opener="${key}"]`)!.click();
		open('cause/rule_gap');
		open('cause/local');
		options()[1].click(); flushSync();
		open('ended/none');
		open('ended/local');
		options()[2].click(); flushSync();
		const local = host.querySelector<HTMLButtonElement>('[data-opener="agent/local_chats"]')!;
		expect(local.getAttribute('aria-label')).toBe('Chats in Local only work, 2 points');
		local.click();
		open('agent/opaque-id');
		await vi.waitFor(() => { flushSync(); expect(local.getAttribute('aria-expanded')).toBe('true'); });
		expect(asked.some(({ searchParams }) => searchParams.get('breakdown') === 'agent' && searchParams.get('group') === 'local_chats')).toBe(true);
		expect(recorded.mock.calls).toEqual([
			['measurement', 'corrected_group_opened', { breakdown: 'cause', group: 'rule_gap' }],
			['measurement', 'corrected_group_opened', { group: 'local_only' }],
			['measurement', 'corrected_grouped', { breakdown: 'ended' }],
			['measurement', 'corrected_group_opened', { breakdown: 'ended', group: 'none' }],
			['measurement', 'corrected_group_opened', { group: 'local_only' }],
			['measurement', 'corrected_grouped', { breakdown: 'agent' }],
			['measurement', 'corrected_group_opened', { group: 'local_only' }],
			['measurement', 'corrected_group_opened', { breakdown: 'agent' }],
		]);
	});
	it('draws a count at its row’s own size', () => {
		// jsdom lays nothing out, so the rule itself is read.
		expect(readFileSync('src/lib/components/MeasurementCorrectedOverview.svelte', 'utf8')).toContain('tbody td{font-size:var(--text-subhead)}');
	});
});

describe('MeasurementCorrectedMistakes, the Workflows line', () => {
	const line = () => host.querySelector('.by-workflow');
	it('is the last thing in the section, after the trend', async () => {
		trendAnswer = DRAWN;
		await shown({});
		expect(line()).toBeNull();
		await unmount(component!); component = null; host.remove();
		host = document.body.appendChild(document.createElement('div'));
		component = mount(MeasurementCorrectedMistakes, { target: host, props: { workflows: true } });
		await vi.waitFor(() => { flushSync(); expect(line()).not.toBeNull(); });
		expect(words(line())).toBe('For corrections by workflow, see Your corrections per run in Workflows. It also counts work you sent back, so its figures differ from these.');
		expect(host.querySelector('.mistakes')!.lastElementChild).toBe(line());
		expect(host.querySelector('.trend')!.compareDocumentPosition(line()!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
	});
	it('stands while a refresh of Workflows is out, and after it fails', async () => {
		let answer: 'rows' | 'none' | 'silent' | 'fail' = 'rows';
		let reads = 0;
		vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
		vi.stubGlobal('fetch', vi.fn(async () => {
			reads++;
			if (answer === 'silent') return new Promise(() => {});
			if (answer === 'fail') return { ok: false, status: 500, json: async () => ({}) };
			return { ok: true, status: 200, json: async () => ({ window: { from: '2026-12-14', to: '2026-12-20' }, coverage: { under_workflow: 0, all_tasks: 0 }, total: 0, offset: 0, next_offset: null, workflows: [] }) };
		}));
		const told = vi.fn();
		host = document.body.appendChild(document.createElement('div'));
		component = mount(MeasurementWorkflows, { target: host, props: { onrows: told } });
		await vi.waitFor(() => { flushSync(); expect(told).toHaveBeenCalledWith(false); });
		const said = told.mock.calls.length;
		for (const next of ['silent', 'fail'] as const) {
			const before = reads;
			answer = next;
			measurementScope.set({ project: `workflows-${next}`, agent: null });
			await vi.waitFor(() => { flushSync(); expect(reads).toBeGreaterThan(before); });
			await new Promise((done) => setTimeout(done, 20));
			flushSync();
			expect(told.mock.calls.length).toBe(said);
		}
	});
});
