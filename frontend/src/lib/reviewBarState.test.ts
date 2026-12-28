import { get } from 'svelte/store';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { createReviewBarState, documentAskOf, resetReviewBarForTests, ACCEPT_FAILED, ACCEPT_KEPT } from './reviewBarState.svelte';
import { answerSubmitted, submittedAnswers } from './stores/cardAnswers';
import { token } from './stores/sessionToken';
import { ReviewRefusal, type ReviewBarRead } from './api/reviewBar';
import { SuggestionRefused } from './api/commentSuggestions';

const api = vi.hoisted(() => ({ fetchReviewBar: vi.fn(), answerReview: vi.fn() }));
vi.mock('./api/reviewBar', async (importOriginal) => ({ ...(await importOriginal<object>()), ...api }));

const read: ReviewBarRead = {
	ask_raised: true, hold_ids: ['h1'], ask_reason: 'Is this ready?', ask_raised_at: '2026-10-10T10:00:00',
	asker: { id: 'a1', name: 'Docs agent' }, other_askers: [], other_asks: [], other_request_count: 0,
	round_feedback_count: 0, round_feedback_counts: { comments: 0, suggestions: 0, edits: 0 },
};

function startAnswer(state: ReturnType<typeof createReviewBarState>) {
	return state.answer(
		'approved',
		() => answerSubmitted(read.hold_ids, { state: 'approved', feedback: read.round_feedback_counts }),
		(sent) => answerSubmitted(read.hold_ids, { state: sent.verdict, feedback: sent.feedback_counts }),
	);
}

beforeEach(() => {
	api.fetchReviewBar.mockReset();
	api.answerReview.mockReset();
	submittedAnswers.set({});
	resetReviewBarForTests();
	// A store tells its readers only about a change, so signing out needs someone signed in first.
	token.set('signed-in');
	token.set(null);
});

describe('a document opened again while its ask is open', () => {
	/** A viewer that opened the document and heard what `answered` says, then went away. */
	async function visited(answered: ReviewBarRead) {
		api.fetchReviewBar.mockResolvedValue(answered);
		const state = createReviewBarState();
		state.setTarget('doc-1');
		await state.load();
		return state;
	}
	/** The next viewer, before its own read has answered. */
	function opened(id = 'doc-1') {
		const state = createReviewBarState();
		state.setTarget(id);
		return state;
	}

	it('has its bar before the read answers, and the read replaces it', async () => {
		await visited(read);
		const state = opened();
		expect(state.visible).toBe(true);
		expect(state.kept).toBe(true);
		expect(state.read?.hold_ids).toEqual(['h1']);

		api.fetchReviewBar.mockResolvedValue({ ...read, ask_raised: false, hold_ids: [] });
		await state.load();
		expect(state.visible).toBe(false);
		expect(state.kept).toBe(false);
		expect(opened().visible, 'the ask has ended, so nothing is kept').toBe(false);
	});

	it('keeps nothing for another document, an answered ask or the next person signed in', async () => {
		await visited(read);
		expect(opened('doc-2').visible).toBe(false);

		api.answerReview.mockResolvedValue({ verdict: 'approved', note: null, feedback_counts: read.round_feedback_counts });
		const answering = opened();
		expect(await answering.answer('approved')).toBe('sent');
		expect(opened().visible).toBe(false);

		await visited(read);
		token.set('someone-else');
		expect(opened().visible).toBe(false);
	});

	it('leaves the server to refuse an answer to an ask that ended meanwhile', async () => {
		await visited(read);
		const state = opened();
		api.answerReview.mockRejectedValue(new ReviewRefusal('ask_stale', 'Replaced'));
		api.fetchReviewBar.mockResolvedValue({ ...read, ask_raised: false, hold_ids: [] });
		expect(await state.answer('approved')).toBe('failed');
		expect(api.answerReview).toHaveBeenCalledWith('doc-1', 'approved', '', ['h1']);
		expect(state.phase).toBe('stale');
	});
});

describe('review-bar submission outcomes', () => {
	it('reconciles the original hold with the server verdict when an artifact switch happens before a successful send resolves', async () => {
		api.fetchReviewBar.mockResolvedValue(read);
		const feedback_counts = { comments: 1, suggestions: 2, edits: 3 };
		let succeed!: (value: { verdict: 'approved'; note: null; feedback_counts: typeof feedback_counts }) => void;
		api.answerReview.mockReturnValue(new Promise((resolve) => { succeed = resolve; }));
		const state = createReviewBarState();
		state.setTarget('doc-1');
		await state.load();

		const outcome = startAnswer(state);
		expect(get(submittedAnswers)).toEqual({ h1: { state: 'approved', feedback: read.round_feedback_counts } });
		state.setTarget('doc-2');
		succeed({ verdict: 'approved', note: null, feedback_counts });

		expect(await outcome).toBe('sent');
		expect(get(submittedAnswers)).toEqual({ h1: { state: 'approved', feedback: feedback_counts } });
	});

	it('keeps the note required after the server refuses one, until the document changes', async () => {
		api.fetchReviewBar.mockResolvedValue({ ...read, round_feedback_count: 1, round_feedback_counts: { comments: 1, suggestions: 0, edits: 0 } });
		api.answerReview.mockRejectedValue(new ReviewRefusal('note_required', 'Add a note'));
		const state = createReviewBarState();
		state.setTarget('doc-1');
		await state.load();
		expect(state.noteRequired).toBe(false);

		await state.answer('changes_requested');
		expect(state.noteRequired).toBe(true);
		expect(await state.answer('changes_requested')).toBe('ignored');
		expect(api.answerReview).toHaveBeenCalledTimes(1);

		state.setTarget('doc-2');
		expect(state.noteRequired).toBe(true);
		api.fetchReviewBar.mockResolvedValue({ ...read, round_feedback_count: 1 });
		await state.load();
		expect(state.noteRequired).toBe(false);
	});

});

describe('the accept before an approval', () => {
	async function barWithAsk() {
		api.fetchReviewBar.mockResolvedValue(read);
		const state = createReviewBarState();
		state.setTarget('doc-1');
		await state.load();
		return state;
	}

	it('says an accept-all whose text stayed in the document with its own line and reference', async () => {
		const state = await barWithAsk();
		const ask = state.pressed()!;
		expect(await state.acceptBefore(ask, async () => {
			throw new SuggestionRefused('kept', 409, 'unrecorded_kept', 'AB0123', ['c1']);
		})).toBeNull();
		state.sayFailure();
		expect(state.failure).toBe(ACCEPT_KEPT);
		expect(state.failureReference).toBe('AB0123');
	});

	it('keeps its current line, with no reference, for any other accept failure', async () => {
		const state = await barWithAsk();
		const ask = state.pressed()!;
		expect(await state.acceptBefore(ask, async () => {
			throw new SuggestionRefused('no', 409, 'unrecorded');
		})).toBeNull();
		state.sayFailure();
		expect(state.failure).toBe(ACCEPT_FAILED);
		expect(state.failureReference).toBeNull();
	});
});

describe('documentAskOf', () => {
	const step = { node_id: 'n1', node_title: 'Check the figures', node_revision: 1, plan_id: 'p1', owner_thread_id: 't1', owner_name: 'Finance' };
	it('summarises a raised ask, with the other asks, and says whether the card is on screen', () => {
		const others = [{ name: 'Research', reason: 'Check the links.' }];
		expect(documentAskOf({ read: { ...read, other_asks: others }, phase: 'ask' }, false)).toEqual({ who: 'Docs agent', text: 'Is this ready?', others, onCard: true });
		expect(documentAskOf({ read, phase: 'noting' }, true)?.onCard).toBe(false);
	});
	it('names a person step by its owner, and has no ask once answered, stale, unread or not raised', () => {
		expect(documentAskOf({ read: { ...read, ask_raised: false, person_step: step }, phase: 'ask' }, false)).toEqual({ who: 'Finance', text: 'Needs you to do this: Check the figures', others: [], onCard: true });
		const comments = { ...step, node_id: 'n2', comment_attention: { artifact_id: 'doc-1', comments: 1, suggestions: 0, system_task: true } };
		expect(documentAskOf({ read: { ...read, ask_raised: false, person_step: step, comment_task: comments }, phase: 'ask' }, true)?.text).toBe('Needs you to do this: Check the figures');
		expect(documentAskOf({ read: { ...read, ask_raised: false, comment_task: comments }, phase: 'ask' }, false)).toBeNull();
		for (const phase of ['answered', 'stale'] as const) expect(documentAskOf({ read, phase }, false)).toBeNull();
		expect(documentAskOf({ read: null, phase: 'ask' }, false)).toBeNull();
		expect(documentAskOf({ read: { ...read, ask_raised: false }, phase: 'ask' }, false)).toBeNull();
	});
});
