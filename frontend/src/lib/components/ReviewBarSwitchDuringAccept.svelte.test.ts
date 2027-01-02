import { createHash } from 'node:crypto';
import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import ReviewBar from './ReviewBar.svelte';
import { ReviewRefusal, type ReviewBarRead } from '$lib/api/reviewBar';
import { forgetReviewRead } from '$lib/keptReviewRead';
import { resetReviewBarForTests } from '$lib/reviewBarState.svelte';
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
let logged: ReturnType<typeof vi.spyOn>;
let accept: { answer: (accepted: number) => void; fail: () => void };
const button = (name: string) => [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === name) as HTMLButtonElement | undefined;
const busy = () => host.querySelector('.review-bar')?.getAttribute('aria-busy');
const settled = () => new Promise((resolve) => setTimeout(resolve, 20));
const status = () => host.querySelector('.rb-status')?.textContent ?? '';
const sent = () => api.answerReview.mock.calls.map(([id, verdict, , holds]) => `${id} ${verdict} ${holds}`);

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	handlers.map.clear();
	api.fetchReviewBar.mockReset().mockImplementation(async (id: string) => (id === 'doc-a' ? read('hold-a', 'Agent A') : read('hold-b', 'Agent B')));
	api.answerReview.mockReset().mockResolvedValue({ verdict: 'approved', note: null, feedback_counts: counts });
	submittedAnswers.set({});
	logged = vi.spyOn(console, 'error').mockImplementation(() => {});
});
afterEach(() => { logged.mockRestore(); if (component) unmount(component); component = null; host.remove(); resetReviewBarForTests(); forgetReviewRead('doc-a'); forgetReviewRead('doc-b'); });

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
	it('names the accepted text of the document it was pressed on, not the one shown now', async () => {
		let shown = 'A before the accept';
		let finish!: () => void;
		const props = $state({
			artifactId: 'doc-a', pendingSuggestions: 2, documentText: () => shown,
			onAcceptAll: vi.fn((accepted: (text: string) => void) => new Promise<number>((resolve) => { finish = () => { accepted('A accepted'); resolve(2); }; })),
		});
		component = mount(ReviewBar, { target: host, props });
		await vi.waitFor(() => expect(host.textContent).toContain('Agent A'));
		button('Approve')!.click();
		flushSync();
		shown = 'B on screen';
		props.artifactId = 'doc-b';
		props.pendingSuggestions = 0;
		flushSync();
		await vi.waitFor(() => expect(host.textContent).toContain('Agent B'));
		finish();
		await vi.waitFor(() => expect(api.answerReview).toHaveBeenCalledWith(
			'doc-a', 'approved', '', ['hold-a'], createHash('sha256').update('A accepted').digest('hex')));
	});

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

	it('does not draw the answered ask again on return, before the document has been read', async () => {
		const { props, show } = await approveA();
		await show('doc-b');
		accept.answer(2);
		await vi.waitFor(() => expect(api.answerReview).toHaveBeenCalled());
		await settled();
		api.fetchReviewBar.mockImplementation(() => new Promise(() => {}));
		props.artifactId = 'doc-a';
		flushSync();
		expect(host.querySelector('.review-bar')).toBeNull();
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

	it('says on return that the accept failed, once, and logs it', async () => {
		const { show } = await approveA();
		await show('doc-b');
		accept.fail();
		await settled();
		expect(logged).toHaveBeenCalledTimes(1);
		await show('doc-a');
		expect(status()).toContain('Couldn’t accept the suggestions. Try again.');
		expect(button('Approve')?.disabled).toBe(false);
		await show('doc-b');
		await show('doc-a');
		expect(status()).toBe('');
	});

	it.each([
		['a dropped connection', new Error('network')],
		['a refusal', new ReviewRefusal('ask_stale', 'replaced')],
	])('says on return that the approval was not sent after %s, and logs it', async (_, error) => {
		api.answerReview.mockRejectedValue(error);
		const { show } = await approveA();
		await show('doc-b');
		accept.answer(2);
		await vi.waitFor(() => expect(logged).toHaveBeenCalledTimes(1));
		expect(status()).toBe('');
		await show('doc-a');
		expect(status()).toContain('Couldn’t send. Try again.');
		expect(button('Approve')?.disabled).toBe(false);
	});

	it('says it at once when the person is already back', async () => {
		let refuse!: (error: Error) => void;
		api.answerReview.mockImplementation(() => new Promise((_, reject) => { refuse = reject; }));
		const { show } = await approveA();
		await show('doc-b');
		accept.answer(2);
		await vi.waitFor(() => expect(api.answerReview).toHaveBeenCalled());
		await show('doc-a');
		expect(status()).toBe('');
		refuse(new Error('network'));
		await vi.waitFor(() => expect(status()).toContain('Couldn’t send. Try again.'));
	});

	const newer = () => read('hold-a2', 'Agent A', '2026-10-10T11:00:00');
	const nowOnA = (asks: ReviewBarRead) => api.fetchReviewBar.mockImplementation(async (id: string) => (id === 'doc-a' ? asks : read('hold-b', 'Agent B')));

	it.each([
		['the accept failed', null],
		['the connection dropped', new Error('network')],
		['the approval was refused', new ReviewRefusal('ask_stale', 'replaced')],
	])('says nothing on a newer ask when %s and the one pressed on had been replaced', async (_, error) => {
		if (error) api.answerReview.mockRejectedValue(error);
		const { show } = await approveA();
		await show('doc-b');
		nowOnA(newer());
		if (error) accept.answer(2); else accept.fail();
		await vi.waitFor(() => expect(logged).toHaveBeenCalledTimes(1));
		await show('doc-a');
		await settled();
		expect(status()).toBe('');
		expect(button('Approve')?.disabled).toBe(false);
	});

	it('says nothing on a newer ask when the refusal lands after the person is back', async () => {
		let refuse!: (error: Error) => void;
		api.answerReview.mockImplementation(() => new Promise((_, reject) => { refuse = reject; }));
		const { show } = await approveA();
		await show('doc-b');
		accept.answer(2);
		await vi.waitFor(() => expect(api.answerReview).toHaveBeenCalled());
		nowOnA(newer());
		await show('doc-a');
		refuse(new ReviewRefusal('ask_stale', 'replaced'));
		await vi.waitFor(() => expect(logged).toHaveBeenCalledTimes(1));
		await settled();
		expect(status()).toBe('');
	});

	it('still says it on return when another ask was added and the one pressed on is open', async () => {
		api.answerReview.mockRejectedValue(new ReviewRefusal('ask_stale', 'replaced'));
		const { show } = await approveA();
		await show('doc-b');
		nowOnA({ ...newer(), hold_ids: ['hold-a2', 'hold-a'] });
		accept.answer(2);
		await vi.waitFor(() => expect(logged).toHaveBeenCalledTimes(1));
		await show('doc-a');
		expect(status()).toContain('Couldn’t send. Try again.');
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

describe.each([
	['its last bar is drawn meanwhile', true],
	['nothing of it was kept, so no bar is drawn', false],
])('ReviewBar when the person comes back to a failed approval before its ask can be read: %s', (_, keeps) => {
	/** The approval of A fails while B is shown; A's ask then can't be read. */
	async function failedAndUnreadable() {
		api.answerReview.mockRejectedValue(new Error('network'));
		const { props, show } = await approveA();
		await show('doc-b');
		accept.answer(2);
		await vi.waitFor(() => expect(logged).toHaveBeenCalledTimes(1));
		const readable = api.fetchReviewBar.getMockImplementation()!;
		api.fetchReviewBar.mockImplementation(async (id: string) => { if (id === 'doc-a') throw new Error('network'); return readable(id); });
		if (!keeps) forgetReviewRead('doc-a');
		props.artifactId = 'doc-a';
		flushSync();
		await settled();
		expect(host.querySelector('.review-bar') !== null).toBe(keeps);
		// The ask it was about may have been replaced since, which only a read can tell.
		expect(status()).toBe('');
		return { props, show, readable };
	}

	it('says it on the next visit, when they left again before the ask could be read', async () => {
		const { show, readable } = await failedAndUnreadable();
		await show('doc-b');
		expect(status()).toBe('');
		api.fetchReviewBar.mockImplementation(readable);
		await show('doc-a');
		expect(status()).toContain('Couldn’t send. Try again.');
		await show('doc-b');
		await show('doc-a');
		expect(status()).toBe('');
	});

	it('says it as soon as the ask can be read, when they stayed', async () => {
		const { readable } = await failedAndUnreadable();
		api.fetchReviewBar.mockImplementation(readable);
		handlers.map.get('connected')?.();
		await vi.waitFor(() => expect(status()).toContain('Couldn’t send. Try again.'));
	});

	it('says it on the next visit, when a comment sheet covered the bar this time', async () => {
		api.answerReview.mockRejectedValue(new Error('network'));
		await approveA();
		unmount(component!);
		accept.answer(2);
		await vi.waitFor(() => expect(logged).toHaveBeenCalledTimes(1));
		component = mount(ReviewBar, { target: host, props: { artifactId: 'doc-a', suppressed: true } });
		await vi.waitFor(() => expect(host.textContent).toContain('Agent A'));
		unmount(component);
		component = mount(ReviewBar, { target: host, props: { artifactId: 'doc-a' } });
		await vi.waitFor(() => expect(host.textContent).toContain('Agent A'));
		expect(status()).toContain('Couldn’t send. Try again.');
	});

	it('says nothing on a later ask, when the one it was about had ended by then', async () => {
		await failedAndUnreadable();
		api.fetchReviewBar.mockResolvedValue({ ...read('hold-a', 'Agent A'), ask_raised: false, hold_ids: [] });
		handlers.map.get('connected')?.();
		await vi.waitFor(() => expect(api.fetchReviewBar).toHaveBeenLastCalledWith('doc-a'));
		await new Promise((resolve) => setTimeout(resolve, 200));
		expect(host.querySelector('.review-bar')).toBeNull();
		api.fetchReviewBar.mockResolvedValue(read('hold-a2', 'Agent A', '2026-10-10T11:00:00'));
		handlers.map.get('plans_changed')?.();
		await vi.waitFor(() => expect(host.textContent).toContain('Agent A'));
		expect(status()).toBe('');
	});
});

describe('ReviewBar that shows the ask its document’s last bar heard, because its own read fails', () => {
	it('says at once that an approval pressed on it could not be sent', async () => {
		const { props, show } = await approveA();
		accept.fail();
		await vi.waitFor(() => expect(status()).toContain('Couldn’t accept the suggestions. Try again.'));
		await show('doc-b');
		api.fetchReviewBar.mockRejectedValue(new Error('network'));
		api.answerReview.mockRejectedValue(new Error('network'));
		props.artifactId = 'doc-a';
		flushSync();
		await settled();
		expect(status()).toBe('');
		button('Approve')!.click();
		await vi.waitFor(() => expect(sent()).toEqual(['doc-a approved hold-a']));
		await vi.waitFor(() => expect(status()).toContain('Couldn’t send. Try again.'));
	});
});

describe('ReviewBar when its view is closed while Approve accepts, as opening an image tab does', () => {
	const close = () => { unmount(component!); component = null; };
	async function reopen() {
		const onAcceptAll = vi.fn(async () => 2);
		component = mount(ReviewBar, { target: host, props: { artifactId: 'doc-a', pendingSuggestions: 2, onAcceptAll } });
		await vi.waitFor(() => expect(host.textContent).toContain('Agent A'));
		return onAcceptAll;
	}

	it('says when it is opened again that the accept failed, once', async () => {
		await approveA();
		close();
		accept.fail();
		await settled();
		expect(logged).toHaveBeenCalledTimes(1);
		await reopen();
		expect(status()).toContain('Couldn’t accept the suggestions. Try again.');
		close();
		await reopen();
		expect(status()).toBe('');
	});

	it('sends the approval, and says when it is opened again that it was not sent', async () => {
		api.answerReview.mockRejectedValue(new Error('network'));
		await approveA();
		close();
		accept.answer(2);
		await vi.waitFor(() => expect(logged).toHaveBeenCalledTimes(1));
		expect(sent()).toEqual(['doc-a approved hold-a']);
		await reopen();
		expect(status()).toContain('Couldn’t send. Try again.');
		expect(button('Approve')?.disabled).toBe(false);
	});

	it.each([
		['before the approval is sent', false],
		['while the approval is being sent', true],
	])('logs a refusal, and says nothing on the newer ask that caused it, when it closed %s', async (_, sending) => {
		let refuse!: (error: Error) => void;
		api.answerReview.mockImplementation(() => new Promise((_resolve, reject) => { refuse = reject; }));
		await approveA();
		if (sending) { accept.answer(2); await vi.waitFor(() => expect(api.answerReview).toHaveBeenCalled()); }
		close();
		api.fetchReviewBar.mockResolvedValue(read('hold-a2', 'Agent A', '2026-10-10T11:00:00'));
		if (!sending) { accept.answer(2); await vi.waitFor(() => expect(api.answerReview).toHaveBeenCalled()); }
		refuse(new ReviewRefusal('ask_stale', 'replaced'));
		await vi.waitFor(() => expect(logged).toHaveBeenCalledTimes(1));
		await reopen();
		await settled();
		expect(status()).toBe('');
		expect(button('Approve')?.disabled).toBe(false);
		expect(Object.keys(get(submittedAnswers))).toEqual([]);
	});

	it('shows the accept as still running when it is opened again, then says at once that it failed', async () => {
		await approveA();
		close();
		const again = await reopen();
		expect(busy()).toBe('true');
		button('Approve')?.click();
		expect(again).not.toHaveBeenCalled();
		accept.fail();
		await vi.waitFor(() => expect(status()).toContain('Couldn’t accept the suggestions. Try again.'));
		expect(busy()).toBe('false');
		expect(api.answerReview).not.toHaveBeenCalled();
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

	it('says that the accept failed also when a newer ask came in meanwhile, because the person was there', async () => {
		await approveA();
		api.fetchReviewBar.mockResolvedValue(read('hold-a2', 'Agent A', '2026-10-10T11:00:00'));
		handlers.map.get('artifacts_changed')?.();
		await vi.waitFor(() => expect(api.fetchReviewBar).toHaveBeenCalledTimes(2));
		await settled();
		accept.fail();
		await vi.waitFor(() => expect(status()).toContain('Couldn’t accept the suggestions. Try again.'));
	});

	const both = { ...read('hold-a', 'Agent A'), hold_ids: ['hold-old', 'hold-a'] };

	it('approves what is left when an older ask ends while the accept runs', async () => {
		api.fetchReviewBar.mockResolvedValue(both);
		await approveA();
		api.fetchReviewBar.mockResolvedValue(read('hold-a', 'Agent A'));
		handlers.map.get('artifacts_changed')?.();
		await vi.waitFor(() => expect(api.fetchReviewBar).toHaveBeenCalledTimes(2));
		await settled();
		accept.answer(2);
		await vi.waitFor(() => expect(host.querySelector('.review-bar.receipt')).toBeTruthy());
		expect(sent()).toEqual(['doc-a approved hold-a']);
		// The ended ask got no approval, so its card in the chat must not say it did.
		expect(Object.keys(get(submittedAnswers))).toEqual(['hold-a']);
	});

	it.each([
		['older', read('hold-a', 'Agent A'), 'hold-a'],
		['newer', read('hold-old', 'Agent A', '2026-10-10T09:00:00'), 'hold-old'],
	])('offers Approve again, and says it was not sent, when the server knew first that the %s ask ended', async (_, left, hold) => {
		api.fetchReviewBar.mockResolvedValue(both);
		const { props } = await approveA();
		api.fetchReviewBar.mockResolvedValue(left);
		api.answerReview.mockRejectedValueOnce(new ReviewRefusal('ask_stale', 'replaced'));
		props.pendingSuggestions = 0;
		accept.answer(2);
		await vi.waitFor(() => expect(status()).toContain('Couldn’t send. Try again.'));
		expect(host.querySelector('.review-bar.stale')).toBeNull();
		button('Approve')!.click();
		await vi.waitFor(() => expect(host.querySelector('.review-bar.receipt')).toBeTruthy());
		expect(sent()).toEqual(['doc-a approved hold-old,hold-a', `doc-a approved ${hold}`]);
	});

	it('keeps the ended notice while a reload still lists exactly the asks that were refused', async () => {
		await approveA();
		api.answerReview.mockRejectedValueOnce(new ReviewRefusal('ask_stale', 'replaced'));
		accept.answer(2);
		await vi.waitFor(() => expect(host.querySelector('.review-bar.stale')).toBeTruthy());
		await settled();
		expect(host.querySelector('.review-bar.stale')).toBeTruthy();
	});

	it('says on return that a send failed after the switch', async () => {
		let refuse!: (error: Error) => void;
		api.answerReview.mockImplementation(() => new Promise((_, reject) => { refuse = reject; }));
		const { show } = await approveA();
		accept.answer(2);
		await vi.waitFor(() => expect(api.answerReview).toHaveBeenCalled());
		await show('doc-b');
		refuse(new Error('network'));
		await vi.waitFor(() => expect(logged).toHaveBeenCalledTimes(1));
		expect(status()).toBe('');
		await show('doc-a');
		expect(status()).toContain('Couldn’t send. Try again.');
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
