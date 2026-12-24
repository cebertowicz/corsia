import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { measurementScope } from '$lib/stores/measurement';
import type { Counts, ListId, Point } from './correctedPoints';
import MeasurementCorrectedMistakes from './MeasurementCorrectedMistakes.svelte';

const COUNTS: Counts = { since: '2026-12-03', waiting: 0, sorted_points: 1, sorted_corrections: 1, set_aside: 0, any_recorded: true };
const point = (extra: Partial<Point> = {}): Point => ({
	subject_key: 'c1', point: 1, points: 1, made_at: '2026-12-09T17:20:00+00:00', agent_id: 't1', agent_name: 'Research agent', private: false,
	source: { kind: 'doc_comment', thread_id: 't1', artifact_id: 'a1', path: 'letter.md', title: 'Q3 supplier letter', comment_id: 'm1' },
	went_wrong: 'I copied the address from last year’s letter.', about: [{ task_id: 'k1', title: 'Q3 supplier letter', step_id: null, step_title: null }],
	instruction_file: null, ended: 'fixed', ended_reason: null, ...extra,
});
const many = (count: number) => Array.from({ length: count }, (_, index) => point({ subject_key: `c${index}` }));

let component: Record<string, unknown> | null = null;
let host: HTMLElement;
let asked: URL[] = [];
let failList = false;
let scopes = 0;

// Counts and lists are kept for each project while the app is open, so each test looks at a project of its own.
beforeEach(() => { asked = []; failList = false; measurementScope.set({ project: `prj-${++scopes}`, agent: null }); });
afterEach(() => {
	if (component) unmount(component);
	component = null;
	host?.remove();
	vi.unstubAllGlobals();
	measurementScope.set({ project: 'all', agent: null });
});

async function shown(counts: Partial<Counts>, lists: Partial<Record<ListId, Point[]>> = {}) {
	vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
	vi.stubGlobal('fetch', vi.fn(async (address: string) => {
		const url = new URL(address, 'http://x');
		asked.push(url);
		if (!url.pathname.endsWith('/list')) return { ok: true, status: 200, json: async () => ({ ...COUNTS, ...counts }) };
		if (failList) return { ok: false, status: 500, json: async () => ({ reference: 'ref-1' }) };
		const all = lists[url.searchParams.get('list') as ListId] ?? [];
		const from = Number(url.searchParams.get('offset'));
		const end = from + Number(url.searchParams.get('limit'));
		return { ok: true, status: 200, json: async () => ({ items: all.slice(from, end), next_offset: end < all.length ? end : null }) };
	}));
	host = document.body.appendChild(document.createElement('div'));
	component = mount(MeasurementCorrectedMistakes, { target: host });
	await vi.waitFor(() => { flushSync(); expect(host.querySelector('.loaded')).not.toBeNull(); });
}
const count = (id: ListId) => host.querySelector<HTMLButtonElement>(`button.count[data-opener="${id}"]`)!;
const rows = () => [...host.querySelectorAll<HTMLElement>('li.point')];
const words = (element: Element | null) => element?.textContent?.replace(/\s+/g, ' ').trim();
async function opened(id: ListId) {
	count(id).click();
	await vi.waitFor(() => { flushSync(); expect(rows().length).toBeGreaterThan(0); });
}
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
		expect(asked.map((url) => url.pathname)).toEqual(['/api/measurement/corrected-mistakes']);
	});

	it.each([[false, 'No corrections recorded.'], [true, 'No agent has been asked to sort a correction.']])('with none to list and any recorded %s, says which', async (any_recorded, sentence) => {
		await shown({ since: null, sorted_points: 0, sorted_corrections: 0, any_recorded });
		expect(words(host.querySelector('.loaded'))).toBe(sentence);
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
		button('Show fewer')!.click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(5); });
		await vi.waitFor(() => expect(document.activeElement).toBe(count('sorted')));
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
		failList = false;
		pressed.click();
		await vi.waitFor(() => { flushSync(); expect(rows()).toHaveLength(1); });
		await vi.waitFor(() => expect(document.activeElement).toBe(count('sorted')));
		expect(host.textContent).not.toContain('Couldn’t load this list.');
	});
});

describe('MeasurementCorrectedMistakes, what a row says', () => {
	const said = async (extra: Partial<Point>) => { await shown({}, { sorted: [point(extra)] }); await opened('sorted'); return words(rows()[0]); };

	it('says what went wrong, the work and how it ended, and no number for an only point', async () => {
		expect(await said({})).toBe('Dec 9 · Research agent · on “Q3 supplier letter” What went wrong: “I copied the address from last year’s letter.” AboutQ3 supplier letterHow it endedFixed.');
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
		for (const end of ['letter 7”', 'part 9 (', 'step 4)', 'opening-hours.md']) expect(row).toContain(end);
		expect(row?.match(/…/g)).toHaveLength(4);
	});
	it('says what is not recorded for one sorted before this was kept', async () => {
		const text = await said({ went_wrong: null, about: null });
		expect(text).toContain('What went wrong: not recorded');
		expect(text).not.toContain('About');
	});
	it('says a stated rule had no wrong call', async () => {
		expect(await said({ went_wrong: null, about: [], ended: 'instruction' })).toContain('A rule you stated. No wrong call to record.');
	});
	it('names no task or file from Local only work', async () => {
		const text = await said({ about: [{ task_id: 'k1', title: 'Welcome letters', step_id: 's', step_title: 'Draft' }, { task_id: 'k2', title: null, step_id: null, step_title: null, private: true }], instruction_file: { path: '', name: null, private: true } });
		expect(text).toContain('AboutWelcome letters (Draft), 1 task in Local only work');
		expect(text).toContain('Instruction written ina file in Local only work');
	});
	it.each<[Partial<Point>, string]>([
		[{ ended: 'instruction' }, 'Written into an instruction.'], [{ ended: 'workflow' }, 'Written into a workflow.'], [{ ended: 'lesson' }, 'Saved as a lesson.'],
		[{ ended: 'watch' }, 'Watched for a repeat.'], [{ ended: 'dropped', ended_reason: 'it was right.' }, 'Dropped: it was right.'], [{ ended: null }, 'No closing answer yet.'],
	])('ended %o', async (extra, sentence) => {
		expect(await said(extra)).toContain(`How it ended${sentence}`);
	});

	it('made in Local only work gives its date, its agent and the way there, and nothing else', async () => {
		await shown({}, { sorted: [{ subject_key: 'c1', point: 1, made_at: '2026-12-09T17:20:00+00:00', agent_id: 't1', agent_name: 'Research agent', private: true, thread_id: 't1' }] });
		await opened('sorted');
		expect(words(rows()[0])).toBe('Dec 9 · Research agent · in Local only work Open it to read it.');
	});
});
