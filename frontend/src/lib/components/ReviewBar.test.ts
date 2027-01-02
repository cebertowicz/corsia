import { flushSync, mount, tick, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import ReviewBar from './ReviewBar.svelte';
import CommentTaskDismiss from './comments/CommentTaskDismiss.svelte';
import ReviewBarHarness from '$lib/__tests__/fixtures/ReviewBarHarness.svelte';
import { createReviewBarState, DRAFT_OPEN, resetReviewBarForTests, SEND_FAILED } from '$lib/reviewBarState.svelte';
import { ReviewRefusal, type ReviewBarRead } from '$lib/api/reviewBar';
import { submittedAnswers } from '$lib/stores/cardAnswers';
import { token } from '$lib/stores/auth';
import { ACTIVITY_EMAIL_REVIEW } from '$lib/activityEmailReview';

const api = vi.hoisted(() => ({ fetchReviewBar: vi.fn(), answerReview: vi.fn() }));
const planApi = vi.hoisted(() => ({ mutateUserTask: vi.fn() }));
const docsApi = vi.hoisted(() => ({ dismissCommentAttention: vi.fn() }));
vi.mock('$lib/api/docs', async (importOriginal) => ({ ...(await importOriginal<object>()), ...docsApi }));
const ws = vi.hoisted(() => ({ on: vi.fn((_event: string, _handler: () => void) => () => {}) }));
vi.mock('$lib/api/reviewBar', async (importOriginal) => ({ ...(await importOriginal<object>()), ...api }));
vi.mock('$lib/api/plans', async (importOriginal) => ({ ...(await importOriginal<object>()), ...planApi }));
vi.mock('$lib/ws', () => ws);

const counts = (comments = 0, suggestions = 0, edits = 0) => ({ comments, suggestions, edits });
function read(comments = 0): ReviewBarRead {
	return {
		ask_raised: true, hold_ids: ['h1'], ask_reason: 'Is the rollout plan right?', ask_raised_at: '2026-10-10T10:00:00',
		asker: { id: 'a1', name: 'Docs agent' }, other_askers: [], other_asks: [], other_request_count: 0,
		round_feedback_count: comments, round_feedback_counts: counts(comments),
	};
}

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
async function render(draftOpen = false, onAnswered?: () => void) {
	component = mount(ReviewBar, { target: host, props: { artifactId: 'doc-1', draftOpen, onAnswered } });
	await vi.waitFor(() => expect(host.querySelector('.review-bar')).toBeTruthy());
	flushSync();
}
const button = (name: string) => [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === name) as HTMLButtonElement | undefined;

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	api.fetchReviewBar.mockReset();
	api.answerReview.mockReset();
	planApi.mutateUserTask.mockReset();
	ws.on.mockClear();
	token.set(null);
	submittedAnswers.set({});
});
afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	resetReviewBarForTests();
});

describe('ReviewBar', () => {
	it('uses the existing note flow and returns focus to the Activity email action on cancel', async () => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		const focusRequest = vi.fn();
		component = mount(ReviewBar, { target: host, context: new Map([[ACTIVITY_EMAIL_REVIEW, { focusRequest }]]), props: { artifactId: 'doc-1', emailReview: true } });
		await vi.waitFor(() => expect(host.querySelector('.review-bar')).toBeTruthy());
		expect(button('Approve')).toBeUndefined(); expect(button('Send back')).toBeUndefined();
		await (component as unknown as { requestChanges: () => Promise<void> }).requestChanges();
		await vi.waitFor(() => expect(host.querySelector('textarea')).toBe(document.activeElement));
		button('Cancel')!.click();
		await vi.waitFor(() => expect(focusRequest).toHaveBeenCalledTimes(1));
	});
	it('offers the two answers, Approve and Send back, regardless of feedback', async () => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		await render();
		expect(button('Approve')).toBeTruthy();
		expect(button('Send back')).toBeTruthy();
		expect(button('Approve with changes')).toBeUndefined();
		unmount(component!); component = null; host.innerHTML = '';
		api.fetchReviewBar.mockResolvedValue(read(2));
		await render();
		expect([...host.querySelectorAll('.rb-actions button')].map((b) => b.textContent?.trim())).toEqual(['Send back', 'Approve']);
	});

	it.each([[1, 'Your 1 comment goes to Docs agent'], [2, 'Your 2 comments go to Docs agent']])(
		'says where %i comment(s) go on Approve, with the verb agreeing',
		async (comments, text) => {
			api.fetchReviewBar.mockResolvedValue(read(comments));
			await render();
			expect(button('Approve')!.title).toBe(text);
		},
	);

	it.each(['Send back'])('returns focus to %s when its note is dismissed', async (label) => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		await render();
		button(label)!.click();
		await vi.waitFor(() => expect(host.querySelector('textarea')).toBe(document.activeElement));
		host.querySelector('textarea')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
		await vi.waitFor(() => expect(document.activeElement).toBe(button(label)));
		button(label)!.click();
		await vi.waitFor(() => expect(host.querySelector('textarea')).toBe(document.activeElement));
		button('Cancel')!.click();
		await vi.waitFor(() => expect(document.activeElement).toBe(button(label)));
	});

	it('keeps a long ask compact and reveals both askers only when expanded', async () => {
		api.fetchReviewBar.mockResolvedValue({
			...read(0),
			ask_reason: 'Please review the detailed deployment and rollback plan before the handoff.',
			other_askers: ['Research'],
			other_asks: [{ name: 'Research', reason: 'Check the evidence links.' }],
			other_request_count: 1,
		});
		await render();
		expect(host.textContent).toContain('Docs agent');
		expect(host.querySelector('.rb-lead .rb-ask')).toBeNull();
		expect(host.querySelector('.rb-line > .rb-ask')?.textContent).toContain('Please review the detailed deployment');
		expect(host.textContent).not.toContain('Check the evidence links.');
		host.querySelector<HTMLButtonElement>('.rb-line')!.click();
		flushSync();
		expect(host.textContent).toContain('Please review the detailed deployment and rollback plan before the handoff.');
		expect(host.textContent).toContain('Research: Check the evidence links.');
	});

	it('shows nothing when no ask is raised', async () => {
		api.fetchReviewBar.mockResolvedValue({ ...read(0), ask_raised: false });
		component = mount(ReviewBar, { target: host, props: { artifactId: 'doc-1' } });
		await vi.waitFor(() => expect(api.fetchReviewBar).toHaveBeenCalled());
		await tick();
		expect(host.querySelector('.review-bar')).toBeNull();
	});

	it('shows Done and Won’t do for a person-step document, never review actions', async () => {
		api.fetchReviewBar.mockResolvedValue({
			...read(0), ask_raised: false,
			person_step: {
				node_id: 'step-1', node_title: 'Set up the workspace', node_revision: 3,
				plan_id: 'plan-1', owner_thread_id: 'agent-1', owner_name: 'Setup agent',
			},
		});
		await render();
		expect(host.querySelector('.rb-who')?.textContent).toBe('Setup agent:');
		expect(host.querySelector('.rb-ask-full')?.textContent).toBe('Needs you to do this: Set up the workspace');
		expect(button('Done')).toBeTruthy();
		expect(button('Won’t do')).toBeTruthy();
		expect(button('Approve')).toBeUndefined();
		expect(button('Send back')).toBeUndefined();
	});

	it('a document\'s comment task says what waits and offers only Dismiss all, which re-reads the bar', async () => {
		const step = {
			node_id: 'task-1', node_title: 'Launch plan.md', node_revision: 1, plan_id: 'plan-1',
			owner_thread_id: 'agent-1', owner_name: 'Docs agent',
			comment_attention: { artifact_id: 'doc-1', comments: 2, suggestions: 1, system_task: true },
		};
		docsApi.dismissCommentAttention.mockReset().mockResolvedValue(undefined);
		api.fetchReviewBar.mockResolvedValueOnce({ ...read(0), ask_raised: false, comment_task: step })
			.mockResolvedValue({ ...read(0), ask_raised: false });
		const bar = createReviewBarState();
		bar.setTarget('doc-1');
		await bar.load();
		component = mount(CommentTaskDismiss, { target: host, props: { bar } });
		flushSync();
		expect(host.textContent).toContain('2 comments, 1 suggestion to review');
		expect(button('Dismiss all')).toBeTruthy();
		expect(button('Done')).toBeUndefined();
		expect(button('Won’t do')).toBeUndefined();
		button('Dismiss all')!.click();
		await vi.waitFor(() => expect(docsApi.dismissCommentAttention).toHaveBeenCalledWith('doc-1'));
		await vi.waitFor(() => expect(api.fetchReviewBar).toHaveBeenCalledTimes(2));
		expect(planApi.mutateUserTask).not.toHaveBeenCalled();
	});

	it('keeps the person step and its Done on the bar beside the document\'s comment task, which keeps Dismiss all', async () => {
		const owner = { node_revision: 1, plan_id: 'plan-1', owner_thread_id: 'agent-1', owner_name: 'Docs agent' };
		api.fetchReviewBar.mockResolvedValue({
			...read(0), ask_raised: false,
			person_step: { ...owner, node_id: 'step-1', node_title: 'Set up the workspace' },
			comment_task: { ...owner, node_id: 'task-1', node_title: 'Launch plan.md', comment_attention: { artifact_id: 'doc-1', comments: 1, suggestions: 0, system_task: true } },
		});
		const bar = createReviewBarState();
		component = mount(ReviewBar, { target: host, props: { artifactId: 'doc-1', bar } });
		await vi.waitFor(() => expect(button('Done')).toBeTruthy());
		expect(host.querySelector('.rb-ask-full')?.textContent).toBe('Needs you to do this: Set up the workspace');
		expect(button('Dismiss all')).toBeUndefined();
		await unmount(component!);
		component = mount(CommentTaskDismiss, { target: host, props: { bar } });
		flushSync();
		expect(host.textContent).toContain('1 comment to review');
		expect(button('Dismiss all')).toBeTruthy();
		expect(button('Done')).toBeUndefined();
	});

	it('keeps the dismissal busy, reports failure and allows retry', async () => {
		const step = { node_id: 'task-1', node_title: 'Launch plan.md', node_revision: 1, plan_id: 'plan-1', owner_thread_id: 'agent-1', owner_name: 'Docs agent', comment_attention: { artifact_id: 'doc-1', comments: 2, suggestions: 0, system_task: true } };
		api.fetchReviewBar.mockResolvedValue({ ...read(0), ask_raised: false, comment_task: step });
		let reject!: (error: Error) => void;
		docsApi.dismissCommentAttention.mockReset().mockImplementationOnce(() => new Promise((_resolve, fail) => { reject = fail; })).mockResolvedValueOnce(undefined);
		const bar = createReviewBarState();
		bar.setTarget('doc-1');
		await bar.load();
		component = mount(CommentTaskDismiss, { target: host, props: { bar } });
		flushSync();
		expect(host.textContent).toContain('2 comments to review');
		const action = button('Dismiss all')!;
		action.click();
		flushSync();
		expect(action.disabled).toBe(true);
		reject(new Error('offline'));
		await vi.waitFor(() => expect(host.textContent).toContain('Couldn’t dismiss comments. Try again.'));
		expect(action.disabled).toBe(false);
		action.click();
		await vi.waitFor(() => expect(docsApi.dismissCommentAttention).toHaveBeenCalledTimes(2));
		await vi.waitFor(() => expect(host.textContent).not.toContain('Couldn’t dismiss comments. Try again.'));
	});

	it('re-reads the bar when a comment on this document changes, and not for another document', async () => {
		vi.useFakeTimers();
		try {
			api.fetchReviewBar.mockResolvedValue(read(0));
			await render();
			const handler = ws.on.mock.calls.find(([event]) => event === 'doc_comment_changed')![1] as (message: unknown) => void;
			const before = api.fetchReviewBar.mock.calls.length;
			handler({ artifact_id: 'other-doc' });
			await vi.advanceTimersByTimeAsync(200);
			expect(api.fetchReviewBar.mock.calls.length).toBe(before);
			handler({ artifact_id: 'doc-1' });
			await vi.advanceTimersByTimeAsync(200);
			expect(api.fetchReviewBar.mock.calls.length).toBe(before + 1);
		} finally {
			vi.useRealTimers();
		}
	});

	it('settles the person step through its existing Done action without waiting on comments', async () => {
		token.set('user-token');
		planApi.mutateUserTask.mockResolvedValue({ status: 'success' });
		api.fetchReviewBar.mockResolvedValue({
			...read(0), ask_raised: false,
			person_step: {
				node_id: 'step-1', node_title: 'Set up the workspace', node_revision: 3,
				plan_id: 'plan-1', owner_thread_id: 'agent-1', owner_name: 'Setup agent',
			},
		});
		const onAnswered = vi.fn();
		await render(true, onAnswered);
		button('Done')!.click();
		await vi.waitFor(() => expect(planApi.mutateUserTask).toHaveBeenCalledWith(
			'plan-1', 'mark_done', 'step-1', 3, 'mark_done:step-1:3',
		));
		await vi.waitFor(() => expect(host.querySelector('.rb-receipt')?.textContent).toContain('Done'));
		expect(onAnswered).toHaveBeenCalledOnce();
	});

	it('reloads the bar read after a person-step conflict and says why in words, never the server detail', async () => {
		token.set('user-token');
		planApi.mutateUserTask.mockResolvedValue({ status: 'conflict', detail: 'plan node revision conflict: expected 3, current 4 (node step-1)' });
		const step = { node_id: 'step-1', node_title: 'Set up the workspace', node_revision: 3, plan_id: 'plan-1', owner_thread_id: 'agent-1', owner_name: 'Setup agent' };
		api.fetchReviewBar
			.mockResolvedValueOnce({ ...read(0), ask_raised: false, person_step: step })
			.mockResolvedValueOnce({ ...read(0), ask_raised: false, person_step: { ...step, node_revision: 4 } });
		await render();
		button('Done')!.click();
		await vi.waitFor(() => expect(api.fetchReviewBar).toHaveBeenCalledTimes(2));
		expect(host.querySelector('.rb-status')?.textContent).toBe('This task changed. Refreshing the latest state.');
		expect(host.querySelector('.rb-receipt')).toBeNull();
	});

	it('names the task and the next step when the answer is not permitted', async () => {
		token.set('user-token');
		planApi.mutateUserTask.mockResolvedValue({ status: 'forbidden', detail: 'not allowed' });
		const step = { node_id: 'step-1', node_title: 'Set up the workspace', node_revision: 3, plan_id: 'plan-1', owner_thread_id: 'agent-1', owner_name: 'Setup agent' };
		api.fetchReviewBar.mockResolvedValue({ ...read(0), ask_raised: false, person_step: step });
		await render();
		expect(host.querySelector('section.review-bar')?.getAttribute('aria-label')).toBe('Task for you');
		button('Done')!.click();
		await vi.waitFor(() => expect(host.querySelector('.rb-status')?.textContent)
			.toBe('You can’t change this task. Ask the agent in chat to change it.'));
	});

	it('keeps the plan-row receipt after the plans refresh removes the settled person step', async () => {
		token.set('user-token');
		planApi.mutateUserTask.mockResolvedValue({ status: 'success' });
		api.fetchReviewBar
			.mockResolvedValueOnce({ ...read(0), ask_raised: false, person_step: { node_id: 'step-1', node_title: 'Set up the workspace', node_revision: 3, plan_id: 'plan-1', owner_thread_id: 'agent-1', owner_name: 'Setup agent' } })
			.mockResolvedValueOnce({ ...read(0), ask_raised: false });
		await render();
		button('Done')!.click();
		await vi.waitFor(() => expect(host.textContent).toContain('Done'));
		const refresh = ws.on.mock.calls.find(([event]) => event === 'plans_changed')?.[1];
		refresh?.();
		await vi.waitFor(() => expect(api.fetchReviewBar).toHaveBeenCalledTimes(2));
		expect(host.textContent).toContain('Done');
		expect(button('Approve')).toBeUndefined();
	});

	it('R1: a failed send restores the bar with the retry message and no receipt', async () => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		api.answerReview.mockRejectedValue(new Error('500'));
		await render();
		button('Send back')!.click();
		flushSync();
		const input = host.querySelector<HTMLTextAreaElement>('textarea')!;
		input.value = 'Tighten the rollout'; input.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		button('Send back')!.click();
		await vi.waitFor(() => expect(host.textContent).toContain(SEND_FAILED));
		expect(host.querySelector('.review-bar.receipt')).toBeNull();
		expect(host.querySelector<HTMLTextAreaElement>('textarea')!.value).toBe('Tighten the rollout');
	});

	it('R4: a send from the note keeps the note, busies only the pressed button, and returns focus to the note on failure', async () => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		let fail!: (error: Error) => void;
		api.answerReview.mockReturnValue(new Promise((_, reject) => { fail = reject; }));
		await render();
		button('Send back')!.click();
		flushSync();
		const input = host.querySelector<HTMLTextAreaElement>('textarea')!;
		input.value = 'Tighten the rollout'; input.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		button('Send back')!.click();
		flushSync();

		// Mid-send: the same input is still mounted, the bar is still the note layout, and only the sender spins.
		expect(host.querySelector('textarea')).toBe(input);
		expect(host.querySelector('.review-bar.noting')).toBeTruthy();
		expect(button('Approve')).toBeUndefined();
		expect(host.querySelectorAll('.spinner')).toHaveLength(1);
		expect(button('Send back')!.querySelector('.spinner')).toBeTruthy();
		expect(button('Cancel')!.disabled).toBe(true);
		input.focus();

		fail(new Error('500'));
		await vi.waitFor(() => expect(host.textContent).toContain(SEND_FAILED));
		expect(host.querySelector('textarea')).toBe(input);
		expect(input.value).toBe('Tighten the rollout');
		await vi.waitFor(() => expect(document.activeElement).toBe(input));
	});

	it('R4: a failed Approve returns focus to Approve and spins only Approve while it sends', async () => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		let fail!: (error: Error) => void;
		api.answerReview.mockReturnValue(new Promise((_, reject) => { fail = reject; }));
		await render();
		button('Approve')!.click();
		flushSync();
		expect(button('Approve')!.querySelector('.spinner')).toBeTruthy();
		expect(button('Send back')!.disabled).toBe(true);
		expect(button('Send back')!.querySelector('.spinner')).toBeNull();
		fail(new Error('500'));
		await vi.waitFor(() => expect(host.textContent).toContain(SEND_FAILED));
		await vi.waitFor(() => expect(document.activeElement).toBe(button('Approve')));
	});

	it('keeps the submitted verdict on a duplicate click while sending and clears it on actual failure', async () => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		let fail!: (error: Error) => void;
		api.answerReview.mockReturnValue(new Promise((_, reject) => { fail = reject; }));
		await render();

		button('Approve')!.click();
		flushSync();
		button('Approve')!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
		flushSync();
		expect(api.answerReview).toHaveBeenCalledTimes(1);
		expect(get(submittedAnswers)).toEqual({ h1: { state: 'approved', feedback: counts(0) } });

		fail(new Error('500'));
		await vi.waitFor(() => expect(host.textContent).toContain(SEND_FAILED));
		expect(get(submittedAnswers)).toEqual({});
	});

	it('reconciles feedback while retaining the chosen verdict after success', async () => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		api.answerReview.mockResolvedValue({
			verdict: 'approved', note: null,
			feedback_counts: { comments: 1, suggestions: 2, edits: 3 },
		});
		await render();

		button('Approve')!.click();

		await vi.waitFor(() => expect(get(submittedAnswers)).toEqual({
			h1: { state: 'approved', feedback: { comments: 1, suggestions: 2, edits: 3 } },
		}));
	});

	it('does not flash a submitted verdict for an empty required note', async () => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		await render();

		button('Send back')!.click();
		flushSync();
		button('Send back')!.click();
		flushSync();

		expect(api.answerReview).not.toHaveBeenCalled();
		expect(get(submittedAnswers)).toEqual({});
	});

	it('reconciles the original hold with the server response when the ReviewBar switches artifacts before a successful send resolves', async () => {
		const response = { verdict: 'approved' as const, note: null, feedback_counts: { comments: 1, suggestions: 2, edits: 3 } };
		api.fetchReviewBar.mockResolvedValueOnce(read(0)).mockResolvedValueOnce({ ...read(0), hold_ids: ['h2'] });
		let succeed!: (value: typeof response) => void;
		api.answerReview.mockReturnValue(new Promise<typeof response>((resolve) => { succeed = resolve; }));
		const harness = mount(ReviewBarHarness, { target: host });
		component = harness as Record<string, unknown>;
		await vi.waitFor(() => expect(button('Approve')).toBeTruthy());

		button('Approve')!.click();
		flushSync();
		expect(get(submittedAnswers)).toEqual({ h1: { state: 'approved', feedback: counts(0) } });
		harness.switchArtifact('doc-2');
		await vi.waitFor(() => expect(api.fetchReviewBar).toHaveBeenCalledTimes(2));
		succeed(response);

		await vi.waitFor(() => expect(get(submittedAnswers)).toEqual({ h1: { state: 'approved', feedback: { comments: 1, suggestions: 2, edits: 3 } } }));
	});

	it('clears the original hold overlay when the ReviewBar switches artifacts before a failed send resolves', async () => {
		api.fetchReviewBar.mockResolvedValueOnce(read(0)).mockResolvedValueOnce({ ...read(0), hold_ids: ['h2'] });
		let fail!: (error: Error) => void;
		api.answerReview.mockReturnValue(new Promise((_, reject) => { fail = reject; }));
		const harness = mount(ReviewBarHarness, { target: host });
		component = harness as Record<string, unknown>;
		await vi.waitFor(() => expect(button('Approve')).toBeTruthy());

		button('Approve')!.click();
		flushSync();
		expect(get(submittedAnswers)).toEqual({ h1: { state: 'approved', feedback: counts(0) } });
		harness.switchArtifact('doc-2');
		await vi.waitFor(() => expect(api.fetchReviewBar).toHaveBeenCalledTimes(2));
		fail(new Error('500'));

		await vi.waitFor(() => expect(get(submittedAnswers)).toEqual({}));
	});

	it('announces the send through a status region that is already mounted when it starts', async () => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		let fail!: (error: Error) => void;
		api.answerReview.mockReturnValue(new Promise((_, reject) => { fail = reject; }));
		await render();
		const region = host.querySelector<HTMLElement>('.rb-status[role="status"]')!;
		expect(region).toBeTruthy();
		expect(region.textContent).toBe('');
		button('Approve')!.click();
		flushSync();
		expect(region.isConnected).toBe(true);
		expect(region.textContent).toBe('Sending your review…');
		fail(new Error('500'));
		await vi.waitFor(() => expect(region.textContent).toBe(SEND_FAILED));
	});

	it('R2: the receipt takes focus and is announced as status', async () => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		api.answerReview.mockResolvedValue({ verdict: 'approved', note: null, feedback_counts: counts(0) });
		await render();
		button('Approve')!.click();
		await vi.waitFor(() => expect(host.querySelector('.rb-receipt')).toBeTruthy());
		const receipt = host.querySelector<HTMLElement>('.rb-receipt')!;
		await vi.waitFor(() => expect(document.activeElement).toBe(receipt));
		expect(receipt.closest('[role="status"]') ?? receipt.getAttribute('role')).toBeTruthy();
		expect(host.textContent).toContain('Approved');
		expect(receipt.textContent).not.toMatch(/sent \d/);
	});

	it('counts only comments in the approval receipt', async () => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		api.answerReview.mockResolvedValue({ verdict: 'approved', note: null, feedback_counts: counts(2, 1, 3) });
		await render();
		button('Approve')!.click();
		await vi.waitFor(() => expect(host.querySelector('.rb-receipt')?.textContent).toContain('2 comments sent'));
		unmount(component!); component = null; host.innerHTML = '';
		api.fetchReviewBar.mockResolvedValue(read(0));
		api.answerReview.mockResolvedValue({ verdict: 'approved', note: null, feedback_counts: counts(0, 0, 1) });
		await render();
		button('Approve')!.click();
		await vi.waitFor(() => expect(host.querySelector('.rb-receipt')?.textContent).toContain('Approved'));
		expect(host.querySelector('.rb-receipt')?.textContent).not.toContain('comments');
	});

	it('R3: an open comment draft blocks an Approve that sends comments, and Send back', async () => {
		api.fetchReviewBar.mockResolvedValue(read(2));
		await render(true);
		button('Approve')!.click();
		flushSync();
		expect(host.textContent).toContain(DRAFT_OPEN);
		expect(api.answerReview).not.toHaveBeenCalled();
		button('Send back')!.click();
		flushSync();
		expect(host.querySelector('textarea')).toBeNull();
	});

	it('a plain Approve is not blocked by a draft, and answers the request it shows', async () => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		api.answerReview.mockResolvedValue({ verdict: 'approved', note: null, feedback_counts: counts(0) });
		await render(true);
		button('Approve')!.click();
		await vi.waitFor(() => expect(api.answerReview).toHaveBeenCalledWith('doc-1', 'approved', '', ['h1']));
	});

	it('a stale refusal says the request ended', async () => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		api.answerReview.mockRejectedValue(new ReviewRefusal('ask_stale', 'gone'));
		await render();
		api.fetchReviewBar.mockResolvedValue({ ...read(0), ask_raised: false });
		button('Approve')!.click();
		await vi.waitFor(() => expect(host.querySelector('.review-bar.stale')).toBeTruthy());
		expect(host.querySelector('.review-bar.stale')!.textContent).toContain('This review request has ended');
	});

	it('tells the viewer to re-read its pending batch once the answer is confirmed, and not on a failed send', async () => {
		api.fetchReviewBar.mockResolvedValue(read(2));
		const onAnswered = vi.fn();
		await render(false, onAnswered);
		api.answerReview.mockRejectedValueOnce(new Error('500'));
		button('Approve')!.click();
		await vi.waitFor(() => expect(host.textContent).toContain(SEND_FAILED));
		expect(onAnswered).not.toHaveBeenCalled();
		api.answerReview.mockResolvedValueOnce({ verdict: 'approved', note: null, feedback_counts: counts(2) });
		button('Approve')!.click();
		await vi.waitFor(() => expect(onAnswered).toHaveBeenCalledTimes(1));
	});
});

describe('ReviewBar docked to the document canvas', () => {
	async function renderDocked(props: Record<string, unknown> = {}) {
		component = mount(ReviewBar, { target: host, props: { artifactId: 'doc-1', docked: true, ...props } });
		await vi.waitFor(() => expect(host.querySelector('.rb-dock')).toBeTruthy());
		flushSync();
	}

	it('rests on the question alone above both answers, and opens to the asker and the full question', async () => {
		api.fetchReviewBar.mockResolvedValue({ ...read(0), other_askers: ['Research'], other_asks: [{ name: 'Research', reason: 'Check the evidence links.' }] });
		await renderDocked();
		const card = host.querySelector<HTMLElement>('.rb-dock')!;
		expect(card.hasAttribute('data-ask-card')).toBe(true);
		const question = card.querySelector<HTMLButtonElement>('.rb-dock-ask')!;
		expect(question.getAttribute('aria-expanded')).toBe('false');
		expect(card.querySelector('.rb-dock-q')?.textContent).toBe('Is the rollout plan right?');
		expect(card.classList.contains('open')).toBe(false);
		expect([...card.querySelectorAll('.rb-actions button')].map((b) => b.textContent?.trim())).toEqual(['Send back', 'Approve']);
		expect(card.querySelector('.rb-others')).toBeNull();
		question.click(); flushSync();
		expect(question.getAttribute('aria-expanded')).toBe('true');
		expect(card.classList.contains('open')).toBe(true);
		expect(card.querySelector('.rb-dock-who')?.textContent).toContain('Docs agent');
		expect(card.querySelector('.rb-others')?.textContent).toContain('Research: Check the evidence links.');
	});

	it('steps aside under a comment sheet without leaving the page, and keeps no room for it there', async () => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		await renderDocked({ suppressed: true });
		expect(host.querySelector('.rb-dock')?.classList.contains('suppressed')).toBe(true);
	});

	it('shows the receipt in the card once answered', async () => {
		api.fetchReviewBar.mockResolvedValue(read(0));
		api.answerReview.mockResolvedValue({ verdict: 'approved', note: null, feedback_counts: counts(0) });
		await renderDocked();
		button('Approve')!.click();
		await vi.waitFor(() => expect(host.querySelector('.rb-dock.receipt .rb-receipt')?.textContent).toContain('Approved'));
	});
});
