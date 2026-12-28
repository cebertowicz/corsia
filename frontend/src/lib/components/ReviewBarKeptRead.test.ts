import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ReviewBar from './ReviewBar.svelte';
import type { ReviewBarRead } from '$lib/api/reviewBar';
import { forgetReviewRead, keptReviewRead } from '$lib/keptReviewRead';
import { emit } from '$lib/ws/events';

const api = vi.hoisted(() => ({ fetchReviewBar: vi.fn(), answerReview: vi.fn() }));
vi.mock('$lib/api/reviewBar', async (original) => ({ ...(await original<object>()), ...api }));

const none: ReviewBarRead = { ask_raised: false, hold_ids: [], ask_reason: null, ask_raised_at: null, asker: null, other_askers: [], other_asks: [], other_request_count: 0, round_feedback_count: 0, round_feedback_counts: { comments: 0, suggestions: 0, edits: 0 } };
const ask: ReviewBarRead = { ...none, ask_raised: true, hold_ids: ['hold'], ask_reason: 'Please review', ask_raised_at: '2026-12-23T18:56:00Z', asker: { id: 'agent', name: 'Agent' } };
const planChanged = (owner: string) => emit('plans_changed', { plans: [{ plan_id: `plan-${owner}`, owner: { kind: 'thread', id: owner } }] });
const wait = (ms: number) => vi.advanceTimersByTimeAsync(ms);

let host: HTMLElement;
let bars: Record<string, unknown>[];
async function open() {
	const bar = mount(ReviewBar, { target: host, props: { artifactId: 'doc' } });
	bars.push(bar);
	flushSync(); await wait(0);
	return () => { bars.splice(bars.indexOf(bar), 1); unmount(bar); flushSync(); };
}

beforeEach(() => {
	vi.useFakeTimers();
	host = document.body.appendChild(document.createElement('div')); bars = [];
	forgetReviewRead('doc'); api.fetchReviewBar.mockReset().mockResolvedValue(ask);
});
afterEach(() => { for (const bar of bars) unmount(bar); host.remove(); vi.useRealTimers(); });

describe('a document whose bar is on screen', () => {
	it('is read by its bar alone, however unrelated changes put that read off', async () => {
		await open();
		api.fetchReviewBar.mockClear();
		// The bar's 150 ms restart on every plan's change, so its read comes at 420 ms: after the kept copy's own 400.
		planChanged('agent'); await wait(140);
		planChanged('someone'); await wait(130);
		planChanged('someone'); await wait(149);
		expect(api.fetchReviewBar).not.toHaveBeenCalled();
		await wait(1);
		expect(api.fetchReviewBar).toHaveBeenCalledTimes(1);
		await wait(1_000);
		expect(api.fetchReviewBar).toHaveBeenCalledTimes(1);
	});

	it('is read again after its bar goes, when a change came that the bar never read', async () => {
		const close = await open();
		api.fetchReviewBar.mockReset().mockResolvedValue(none);
		planChanged('agent'); await wait(100);
		close(); await wait(400);
		expect(api.fetchReviewBar.mock.calls).toEqual([['doc']]);
		expect(keptReviewRead('doc')).toBeNull();
	});

	it('is read as soon as its bar goes, when the kept copy had already waited its time', async () => {
		const close = await open();
		api.fetchReviewBar.mockReset().mockResolvedValue(none);
		planChanged('agent');
		for (let waited = 0; waited < 500; waited += 100) { await wait(100); planChanged('someone'); }
		expect(api.fetchReviewBar).not.toHaveBeenCalled();
		close(); await wait(0);
		expect(api.fetchReviewBar.mock.calls).toEqual([['doc']]);
		expect(keptReviewRead('doc')).toBeNull();
		await wait(1_000);
		expect(api.fetchReviewBar).toHaveBeenCalledTimes(1);
	});

	it('is not read again after its bar goes when the bar had read every change', async () => {
		const close = await open();
		planChanged('agent'); await wait(150);
		api.fetchReviewBar.mockClear();
		close(); await wait(1_000);
		expect(api.fetchReviewBar).not.toHaveBeenCalled();
	});

	/** Answers each read 100 ms after it starts, with what was true when it started. */
	const answerSlowly = (now: () => ReviewBarRead) => api.fetchReviewBar.mockReset().mockImplementation(() => {
		const read = now();
		return new Promise((resolve) => setTimeout(() => resolve(read), 100));
	});

	it('is read again after its bar goes, when a change came while the bar was reading', async () => {
		const close = await open();
		let now = ask;
		answerSlowly(() => now);
		planChanged('agent'); await wait(200);
		now = none;
		planChanged('agent'); await wait(100);
		expect(api.fetchReviewBar).toHaveBeenCalledTimes(1);
		close(); await wait(1_000);
		expect(api.fetchReviewBar).toHaveBeenCalledTimes(2);
		expect(keptReviewRead('doc')).toBeNull();
	});

	it('is read again after its bar goes, when unrelated changes held back the read of a change that came while it was reading', async () => {
		const close = await open();
		let now = ask;
		answerSlowly(() => now);
		planChanged('agent'); await wait(200);
		now = none;
		planChanged('agent');
		for (let waited = 0; waited < 2_000; waited += 100) { await wait(100); planChanged('someone'); }
		expect(api.fetchReviewBar).toHaveBeenCalledTimes(1);
		close(); await wait(1_000);
		expect(api.fetchReviewBar).toHaveBeenCalledTimes(2);
		expect(keptReviewRead('doc')).toBeNull();
	});

	it('is read again after its bar goes, when a change came during the first read of it', async () => {
		let now = ask;
		answerSlowly(() => now);
		const close = await open();
		await wait(50);
		now = none;
		planChanged('agent'); await wait(60);
		expect(keptReviewRead('doc')).toEqual(ask);
		close(); await wait(1_000);
		expect(api.fetchReviewBar).toHaveBeenCalledTimes(2);
		expect(keptReviewRead('doc')).toBeNull();
	});

	it('is read again after its bar goes, when the connection came back while the bar was reading', async () => {
		const close = await open();
		let now = ask;
		answerSlowly(() => now);
		planChanged('agent'); await wait(200);
		now = none;
		emit('connected', {}); await wait(100);
		expect(keptReviewRead('doc')).toEqual(ask);
		close(); await wait(1_000);
		expect(api.fetchReviewBar).toHaveBeenCalledTimes(2);
		expect(keptReviewRead('doc')).toBeNull();
	});

	it('stays with its bars until the last of two on it goes', async () => {
		const closeFirst = await open(), closeSecond = await open();
		planChanged('agent'); await wait(100);
		api.fetchReviewBar.mockReset().mockReturnValue(new Promise(() => {}));
		closeFirst(); await wait(49);
		expect(api.fetchReviewBar).not.toHaveBeenCalled();
		await wait(1_000);
		expect(api.fetchReviewBar).toHaveBeenCalledTimes(1);
		closeSecond();
	});
});
