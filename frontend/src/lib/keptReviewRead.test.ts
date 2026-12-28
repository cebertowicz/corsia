import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReviewBarRead } from '$lib/api/reviewBar';
import { emit } from '$lib/ws/events';
import { forgetReviewRead, keepReviewRead, keptReviewRead, readReviewBar, reviewBarShown } from './keptReviewRead';

const api = vi.hoisted(() => ({ fetchReviewBar: vi.fn() }));
vi.mock('$lib/api/reviewBar', async (original) => ({ ...(await original<object>()), ...api }));

const none: ReviewBarRead = { ask_raised: false, hold_ids: [], ask_reason: null, ask_raised_at: null, asker: null, other_askers: [], other_asks: [], other_request_count: 0, round_feedback_count: 0, round_feedback_counts: { comments: 0, suggestions: 0, edits: 0 } };
const ask: ReviewBarRead = { ...none, ask_raised: true, hold_ids: ['hold'], ask_reason: 'Please review', ask_raised_at: '2026-12-23T18:56:00Z', asker: { id: 'agent', name: 'Agent' } };
const step: ReviewBarRead = { ...none, person_step: { node_id: 'node', node_title: 'Sign it', node_revision: 1, plan_id: 'step-plan', owner_thread_id: 'agent', owner_name: 'Agent' } };
const planChanged = (owner: string, plan = 'plan') => emit('plans_changed', { plans: [{ plan_id: plan, owner: { kind: 'thread', id: owner } }] });
const later = () => vi.advanceTimersByTimeAsync(400);

beforeEach(() => { vi.useFakeTimers(); api.fetchReviewBar.mockReset(); forgetReviewRead('doc'); forgetReviewRead('other'); });
afterEach(() => { vi.useRealTimers(); });

describe('a kept read whose document is closed', () => {
	it('goes when its ask ended: the asking agent’s plan changed and the read says there is no ask', async () => {
		keepReviewRead('doc', ask); keepReviewRead('other', { ...ask, asker: { id: 'someone', name: 'Someone' } });
		api.fetchReviewBar.mockResolvedValue(none);
		planChanged('agent'); await later();
		expect(keptReviewRead('doc')).toBeNull();
		expect(keptReviewRead('other')).not.toBeNull();
		expect(api.fetchReviewBar.mock.calls).toEqual([['doc']]);
	});
	it('goes when the person’s step on it is done, by the plan that holds the step', async () => {
		keepReviewRead('doc', step); api.fetchReviewBar.mockResolvedValue(none);
		planChanged('someone', 'step-plan'); await later();
		expect(keptReviewRead('doc')).toBeNull();
	});
	it('goes when the document itself changed and its ask went with it', async () => {
		keepReviewRead('doc', ask); api.fetchReviewBar.mockResolvedValue(none);
		emit('artifacts_changed', { artifact_id: 'doc' }); await later();
		expect(keptReviewRead('doc')).toBeNull();
	});
	it('stays, with what is new, while the ask is still open', async () => {
		const newer = { ...ask, ask_reason: 'Please review the second half' };
		keepReviewRead('doc', ask); api.fetchReviewBar.mockResolvedValue(newer);
		planChanged('agent'); await later();
		expect(keptReviewRead('doc')).toEqual(newer);
	});
	it('goes when the read fails, since nothing then says the ask is still open', async () => {
		keepReviewRead('doc', ask); api.fetchReviewBar.mockRejectedValue(new Error('offline'));
		planChanged('agent'); await later();
		expect(keptReviewRead('doc')).toBeNull();
	});
	it('goes on a reconnect, because changes sent meanwhile never arrive', () => {
		keepReviewRead('doc', ask); emit('connected', {});
		expect(keptReviewRead('doc')).toBeNull();
	});
	it('is read once for a burst of changes, and not at all for other agents’ plans and documents', async () => {
		keepReviewRead('doc', ask); api.fetchReviewBar.mockResolvedValue(ask);
		planChanged('someone'); emit('artifacts_changed', { artifact_id: 'other' }); await later();
		expect(api.fetchReviewBar).not.toHaveBeenCalled();
		planChanged('agent'); planChanged('agent'); emit('artifacts_changed', { artifact_id: 'doc' }); await later();
		expect(api.fetchReviewBar).toHaveBeenCalledTimes(1);
	});
	it('is read on time while other agents’ plans and other documents keep changing', async () => {
		keepReviewRead('doc', ask); api.fetchReviewBar.mockResolvedValue(none);
		planChanged('agent');
		for (let waited = 0; waited < 400; waited += 100) {
			expect(api.fetchReviewBar).not.toHaveBeenCalled();
			planChanged('someone'); emit('artifacts_changed', { artifact_id: 'unkept' }); await vi.advanceTimersByTimeAsync(100);
		}
		expect(api.fetchReviewBar.mock.calls).toEqual([['doc']]);
		expect(keptReviewRead('doc')).toBeNull();
	});
	it('is read on time while another kept document keeps changing, which is read after its own last change', async () => {
		keepReviewRead('doc', ask); keepReviewRead('other', { ...ask, asker: { id: 'someone', name: 'Someone' } });
		api.fetchReviewBar.mockResolvedValue(none);
		planChanged('agent');
		for (let waited = 0; waited < 400; waited += 100) { planChanged('someone'); await vi.advanceTimersByTimeAsync(100); }
		expect(api.fetchReviewBar.mock.calls).toEqual([['doc']]);
		await vi.advanceTimersByTimeAsync(300);
		expect(api.fetchReviewBar.mock.calls).toEqual([['doc'], ['other']]);
	});
	it('is not read again when its own bar on screen already did', async () => {
		keepReviewRead('doc', ask); planChanged('agent');
		keepReviewRead('doc', { ...ask }); await later();
		expect(api.fetchReviewBar).not.toHaveBeenCalled();
	});
	it('never comes back from a slower read once the person has answered', async () => {
		let answer!: (read: ReviewBarRead) => void;
		keepReviewRead('doc', ask); api.fetchReviewBar.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
		planChanged('agent'); await later();
		forgetReviewRead('doc'); answer(ask); await vi.advanceTimersByTimeAsync(0);
		expect(keptReviewRead('doc')).toBeNull();
	});
	describe('while one read is under way', () => {
		let answers: { resolve: (read: ReviewBarRead) => void; reject: (error: Error) => void }[];
		const settle = async (act: () => void) => { act(); await vi.advanceTimersByTimeAsync(0); };
		beforeEach(() => {
			answers = [];
			api.fetchReviewBar.mockImplementation(() => new Promise((resolve, reject) => answers.push({ resolve, reject })));
			keepReviewRead('doc', ask);
		});
		it('starts no second one however often its agent’s plan changes, then reads once more for what changed meanwhile', async () => {
			planChanged('agent'); await later();
			for (let n = 0; n < 5; n++) { planChanged('agent'); await later(); }
			expect(answers).toHaveLength(1);
			await settle(() => answers[0].resolve({ ...ask }));
			expect(answers).toHaveLength(2);
			await settle(() => answers[1].resolve(none)); await later();
			expect(keptReviewRead('doc')).toBeNull();
			expect(answers).toHaveLength(2);
		});
		it('starts none beside its own bar’s read, and once the bar goes reads what changed during it', async () => {
			const close = reviewBarShown('doc');
			const bar = readReviewBar('doc').then((read) => keepReviewRead('doc', read));
			planChanged('agent'); await later(); await later();
			expect(answers).toHaveLength(1);
			await settle(() => answers[0].resolve({ ...ask })); await bar; await later();
			expect(answers).toHaveLength(1);
			await settle(close);
			expect(answers).toHaveLength(2);
			await settle(() => answers[1].resolve(none)); await later();
			expect(keptReviewRead('doc')).toBeNull();
			expect(answers).toHaveLength(2);
		});
		it('leaves a run of changes to the bar on screen, which reads 150 ms after the last one', async () => {
			for (let n = 0; n < 5; n++) { planChanged('agent'); await vi.advanceTimersByTimeAsync(140); }
			await vi.advanceTimersByTimeAsync(10);
			const bar = readReviewBar('doc').then((read) => keepReviewRead('doc', read));
			await later();
			expect(answers).toHaveLength(1);
			await settle(() => answers[0].resolve({ ...ask })); await bar; await later();
			expect(answers).toHaveLength(1);
		});
		it('waits for its bar’s read when the document opened during the first, and reads no more once that is in', async () => {
			planChanged('agent'); await later();
			planChanged('agent');
			const close = reviewBarShown('doc');
			const bar = readReviewBar('doc').then((read) => keepReviewRead('doc', read));
			await later();
			await settle(() => answers[0].resolve({ ...ask })); await later();
			expect(answers).toHaveLength(2);
			await settle(() => answers[1].resolve({ ...ask, ask_reason: 'newest' })); await bar; await later();
			await settle(close); await later();
			expect(answers).toHaveLength(2);
			expect(keptReviewRead('doc')?.ask_reason).toBe('newest');
		});
		it('reads for itself when the bar closed before its read was in', async () => {
			void readReviewBar('doc').catch(() => null);
			planChanged('agent'); await later();
			await settle(() => answers[0].reject(new Error('offline')));
			expect(answers).toHaveLength(2);
			await settle(() => answers[1].resolve(none));
			expect(keptReviewRead('doc')).toBeNull();
		});
	});
});
