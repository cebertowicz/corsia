import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReviewBarRead } from '$lib/api/reviewBar';
import { emit } from '$lib/ws/events';
import { forgetReviewRead, keepReviewRead, keptReviewRead } from './keptReviewRead';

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
	it('takes the newest of two reads, whichever answers first', async () => {
		const answers: ((read: ReviewBarRead) => void)[] = [];
		keepReviewRead('doc', ask); api.fetchReviewBar.mockImplementation(() => new Promise((resolve) => answers.push(resolve)));
		planChanged('agent'); await later(); planChanged('agent'); await later();
		answers[0](ask); await vi.advanceTimersByTimeAsync(0); answers[1](none); await vi.advanceTimersByTimeAsync(0);
		expect(keptReviewRead('doc')).toBeNull();
	});
});
