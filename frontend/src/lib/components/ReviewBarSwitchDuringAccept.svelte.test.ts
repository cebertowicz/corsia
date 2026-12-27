import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import ReviewBar from './ReviewBar.svelte';
import { ReviewRefusal, type ReviewBarRead } from '$lib/api/reviewBar';
import { submittedAnswers } from '$lib/stores/cardAnswers';

// One bar serves every document tab. Approve is pressed on A, whose suggestions it accepts first; the person shows B,
// which has an ask of its own, before A's accept answers.

const api = vi.hoisted(() => ({ fetchReviewBar: vi.fn(), answerReview: vi.fn() }));
vi.mock('$lib/api/reviewBar', async (importOriginal) => ({ ...(await importOriginal<object>()), ...api }));
const handlers = vi.hoisted(() => ({ map: new Map<string, () => void>() }));
vi.mock('$lib/ws', () => ({
	on: vi.fn((event: string, handler: () => void) => { handlers.map.set(event, handler); return () => {}; }),
}));

const counts = { comments: 0, suggestions: 0, edits: 0 };
const read = (hold: string, name: string, raisedAt = '2026-10-10T10:00:00'): ReviewBarRead => ({
	ask_raised: true, hold_ids: [hold], ask_reason: 'Is this right?', ask_raised_at: raisedAt,
	asker: { id: hold, name }, other_askers: [], other_asks: [], other_request_count: 0,
	round_feedback_count: 0, round_feedback_counts: counts,
});

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let accept: { answer: (accepted: number) => void; fail: () => void };
const button = (name: string) => [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === name) as HTMLButtonElement | undefined;
const busy = () => host.querySelector('.review-bar')?.getAttribute('aria-busy');
const settled = () => new Promise((resolve) => setTimeout(resolve, 20));
const sent = () => api.answerReview.mock.calls.map(([id, verdict, , holds]) => `${id} ${verdict} ${holds}`);

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	handlers.map.clear();
	api.fetchReviewBar.mockReset().mockImplementation(async (id: string) => (id === 'doc-a' ? read('hold-a', 'Agent A') : read('hold-b', 'Agent B')));
	api.answerReview.mockReset().mockResolvedValue({ verdict: 'approved', note: null, feedback_counts: counts });
	submittedAnswers.set({});
});
afterEach(() => { if (component) unmount(component); component = null; host.remove(); });

async function approveA(onAnswered = vi.fn()) {
	const props = $state({
		artifactId: 'doc-a', pendingSuggestions: 2, onAnswered,
		onAcceptAll: vi.fn(() => new Promise<number>((resolve, reject) => { accept = { answer: resolve, fail: () => reject(new Error('refused')) }; })),
	});
	component = mount(ReviewBar, { target: host, props });
	await vi.waitFor(() => expect(host.textContent).toContain('Agent A'));
	button('Approve')!.click();
	flushSync();
	const show = async (id: 'doc-a' | 'doc-b') => {
		props.artifactId = id;
		props.pendingSuggestions = id === 'doc-a' ? 2 : 0;
		flushSync();
		await vi.waitFor(() => expect(host.textContent).toContain(id === 'doc-a' ? 'Agent A' : 'Agent B'));
	};
	return { props, show };
}

describe('ReviewBar when another document is shown while Approve accepts', () => {
	it('sends the approval to the document it was pressed on, with the asks its bar showed', async () => {
		const answered = vi.fn();
		const { show } = await approveA(answered);
		await show('doc-b');
		accept.answer(2);
		await vi.waitFor(() => expect(api.answerReview).toHaveBeenCalled());
		await settled();
		expect(sent()).toEqual(['doc-a approved hold-a']);
		expect(Object.keys(get(submittedAnswers))).toEqual(['hold-a']);
		// B's feedback is not read again for an answer that was not B's.
		expect(answered).not.toHaveBeenCalled();
	});

	it('shows nothing of it on the other document: not busy, no receipt, no accepted count', async () => {
		const { show } = await approveA();
		await show('doc-b');
		expect(busy()).toBe('false');
		accept.answer(2);
		await vi.waitFor(() => expect(api.answerReview).toHaveBeenCalled());
		await settled();
		expect(busy()).toBe('false');
		expect(host.querySelector('.review-bar.receipt')).toBeNull();
		button('Approve')!.click();
		await vi.waitFor(() => expect(host.querySelector('.review-bar.receipt')).toBeTruthy());
		expect(sent()).toEqual(['doc-a approved hold-a', 'doc-b approved hold-b']);
		expect(host.querySelector('.rb-receipt')?.textContent).not.toContain('accepted');
	});

	it('keeps the count out of a receipt the other document earned while the accept ran', async () => {
		const { show } = await approveA();
		await show('doc-b');
		button('Approve')!.click();
		await vi.waitFor(() => expect(host.querySelector('.review-bar.receipt')).toBeTruthy());
		accept.answer(2);
		await vi.waitFor(() => expect(sent()).toEqual(['doc-b approved hold-b', 'doc-a approved hold-a']));
		await settled();
		expect(host.querySelector('.rb-receipt')?.textContent).not.toContain('accepted');
	});

	it('approves nothing when the accept fails, and does not report it on the other document', async () => {
		const { show } = await approveA();
		await show('doc-b');
		accept.fail();
		await settled();
		expect(api.answerReview).not.toHaveBeenCalled();
		expect(host.querySelector('.rb-status')?.textContent ?? '').toBe('');
	});

	it('leaves the other document’s bar and focus alone when the approval is refused', async () => {
		api.answerReview.mockRejectedValue(new ReviewRefusal('ask_stale', 'replaced'));
		const { show } = await approveA();
		await show('doc-b');
		const reads = api.fetchReviewBar.mock.calls.length;
		accept.answer(2);
		await vi.waitFor(() => expect(api.answerReview).toHaveBeenCalled());
		await settled();
		expect(sent()).toEqual(['doc-a approved hold-a']);
		expect(host.textContent).toContain('Agent B');
		expect(host.querySelector('.rb-status')?.textContent ?? '').toBe('');
		expect(document.activeElement).not.toBe(button('Approve'));
		expect(api.fetchReviewBar.mock.calls.length).toBe(reads);
	});

	it('still shows the accept as running on return, then the receipt', async () => {
		const { props, show } = await approveA();
		await show('doc-b');
		await show('doc-a');
		expect(busy()).toBe('true');
		button('Approve')?.click();
		expect(props.onAcceptAll).toHaveBeenCalledTimes(1);
		accept.answer(2);
		await vi.waitFor(() => expect(host.querySelector('.review-bar.receipt')).toBeTruthy());
		expect(sent()).toEqual(['doc-a approved hold-a']);
		expect(host.querySelector('.rb-receipt')?.textContent).toContain('2 suggestions accepted');
	});
});

describe('ReviewBar when the same document stays shown while Approve accepts', () => {
	it('sends the approval with its own ask', async () => {
		await approveA();
		expect(busy()).toBe('true');
		accept.answer(2);
		await vi.waitFor(() => expect(host.querySelector('.review-bar.receipt')).toBeTruthy());
		expect(sent()).toEqual(['doc-a approved hold-a']);
	});

	it('names the ask it was pressed on when a newer one arrives, then offers the newer one', async () => {
		const { props } = await approveA();
		api.fetchReviewBar.mockResolvedValue(read('hold-a2', 'Agent C', '2026-10-10T11:00:00'));
		handlers.map.get('artifacts_changed')?.();
		await vi.waitFor(() => expect(host.textContent).toContain('Agent C'));
		api.answerReview.mockRejectedValueOnce(new ReviewRefusal('ask_stale', 'replaced'));
		props.pendingSuggestions = 0;
		accept.answer(2);
		await vi.waitFor(() => expect(sent()).toEqual(['doc-a approved hold-a']));
		await vi.waitFor(() => { expect(busy()).toBe('false'); expect(button('Approve')?.disabled).toBe(false); });
		button('Approve')!.click();
		await vi.waitFor(() => expect(api.answerReview).toHaveBeenLastCalledWith('doc-a', 'approved', '', ['hold-a2']));
	});
});
