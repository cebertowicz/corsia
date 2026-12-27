import { tick } from 'svelte';
import type { ActivityDocumentDetail, ActivityTaskDetail } from '$lib/api/activityQueue';
import { markDocumentsRead } from '$lib/api/activityRead';
import type { AnswerOutcome } from '$lib/api/attentionQueue';
import { decideHeldReply, type HeldOutcome, type HeldVerb } from '$lib/api/heldReplies';
import { decideHostAccessLease, type FillChoice, type HostAccessFill, type HostAccessLeaseDecision } from '$lib/api/hostAccess';
import { decisionFailure } from '$lib/hostAccess/decisionFailure';
import { mutateUserTask, type PlanLifecycleMutationOutcome } from '$lib/api/plans';
import { clearExpiredSession } from '$lib/stores/auth';
import { emitProductEvent } from '$lib/product_events';

/** The presses in Activity's band; a failed one's button reads Try again. */
export type PressAction = 'answer' | 'send' | 'dont_send' | 'done' | 'wont_do' | 'approve' | 'reject';

/** Why a press could not go: the words its own button's Try again replaces. */
export const DONE_FAILED = 'Couldn’t mark this task done. Try again.';
export const CLOSED_FAILED = 'Couldn’t close this task. Try again.';

/** What that item's band, or its row's menu, did with it, wherever its controls are. */
export function emitActed(
	surface: 'activity' | 'lane', kind: string, action: PressAction | 'dismiss_comments', outcome: 'succeeded' | 'refused' | 'failed', reason?: string,
) {
	emitProductEvent('activity', 'acted', {
		surface, kind, action, outcome, ...(outcome === 'refused' ? { reason } : {}),
	});
}

/**
 * What a press came to, in Activity's terms. `refused`: the server answered and pressing again can't change it, so it
 * shows without Try again (`final` when the item has also left the server's list). `failed`: it didn't go through,
 * and Try again may; `reference` is the server's id for a system failure, shown beside the line.
 */
export type Pressed =
	| { outcome: 'succeeded' }
	| { outcome: 'refused'; reason: string; text: string | null; final?: boolean }
	| { outcome: 'failed'; text: string; reference?: string };

export const SUCCEEDED: Pressed = { outcome: 'succeeded' };

type Press = (action: PressAction, verb: string, run: () => Promise<Pressed>) => Promise<void>;

/**
 * A press that doesn't succeed leaves the person where they were working. The pressed button is disabled while the
 * press runs; browsers then drop its focus to the page, or leave it on the disabled button. Once the press ends and
 * the button is usable again (Try again after a failure, its own name after a refusal), focus goes back to it. Focus
 * the person moved elsewhere meanwhile is left alone, and so is a button that stays disabled (the item was let go):
 * where focus goes then is still open in #4159. A press that succeeds is untouched.
 */
export function keepingFocus(press: Press): Press {
	return async (action, verb, run) => {
		const active = document.activeElement;
		const opener = active instanceof HTMLButtonElement ? active : null;
		let succeeded = false;
		await press(action, verb, async () => {
			const pressed = await run();
			succeeded = pressed.outcome === 'succeeded';
			return pressed;
		});
		if (succeeded || !opener) return;
		await tick();
		const now = document.activeElement;
		const movedAway = now instanceof HTMLElement && now !== document.body && now !== opener && !(now as HTMLButtonElement).disabled;
		if (opener.isConnected && !opener.disabled && !movedAway) opener.focus();
	};
}

/** Send or Don't send, through the held-reply call; an expired session signs out. */
export async function decideHeldPress(id: string, verb: HeldVerb): Promise<Pressed> {
	const outcome = await decideHeldReply(id, verb);
	if (outcome.status === 'unauthorized') clearExpiredSession();
	return heldPressed(outcome, verb === 'approve');
}

/** Done on a task, as the person's step Done in a plan settles it. */
export async function markTaskDonePress(task: ActivityTaskDetail): Promise<Pressed> {
	const key = `mark_done:${task.node_id}:${task.revision}`;
	return taskPressed(await mutateUserTask(task.plan_id, 'mark_done', task.node_id, task.revision, key));
}

/** Done on a document: read up to the latest reply its row showed, so one that lands after stays unread. */
export async function markDocumentsReadPress(document: ActivityDocumentDetail): Promise<Pressed> {
	await markDocumentsRead([{ artifact_id: document.artifact_id, through_reply_id: document.latest_reply_id }]);
	return SUCCEEDED;
}

/**
 * Won't do on a task the person was asked to do, in one tap: no reason is sent, so the server records its own
 * (`plans.user_settle.CLOSE_REASON`). The task stays on its plan as closed, not done.
 */
export async function wontDoTaskPress(task: Pick<ActivityTaskDetail, 'plan_id' | 'node_id' | 'revision'>): Promise<Pressed> {
	const key = `close_node:${task.node_id}:${task.revision}`;
	const outcome = await mutateUserTask(task.plan_id, 'close_node', task.node_id, task.revision, key);
	return taskPressed(outcome, CLOSED_FAILED);
}

/** A decision's answer. */
export function answerPressed(outcome: AnswerOutcome): Pressed {
	switch (outcome.status) {
		case 'ok': return { outcome: 'succeeded' };
		// Answered or closed elsewhere first: the server's sentence says which.
		case 'gone': return { outcome: 'refused', reason: 'gone', text: outcome.message, final: true };
		// The re-read shows the decision's latest revision, to answer again.
		case 'stale': return { outcome: 'refused', reason: 'changed', text: 'This decision changed. Showing the latest.' };
		case 'rejected': return { outcome: 'refused', reason: 'rejected', text: outcome.message };
		case 'unauthorized': return { outcome: 'refused', reason: 'unavailable', text: 'This decision isn’t available.', final: true };
		default: return { outcome: 'failed', text: 'Couldn’t save your answer. Try again.' };
	}
}

/** Send or Don't send on a held message. */
export function heldPressed(outcome: HeldOutcome, approve: boolean): Pressed {
	switch (outcome.status) {
		// Settled: another page decided it first; it simply leaves the list.
		case 'sent': case 'declined': case 'settled': return { outcome: 'succeeded' };
		// Approved, but it couldn't be delivered (its recipient is gone, say); the server's line says why.
		case 'not_sent': return {
			outcome: 'refused', reason: outcome.reason ?? 'not_sent', text: outcome.line || 'Couldn’t send this message.', final: true,
		};
		// The session ended; signing in again takes over the screen.
		case 'unauthorized': return { outcome: 'refused', reason: 'signed_out', text: null };
		default: return {
			outcome: 'failed',
			text: outcome.line ?? (approve ? 'Couldn’t send this message. Try again.' : 'Couldn’t decline this message. Try again.'),
			...(outcome.reference ? { reference: outcome.reference } : {}),
		};
	}
}

/**
 * How a task the person settles came out. `failedText` names the press that did not go, so Won't do
 * does not report Done's failure. A failure of the server's own comes with the reference it was logged under.
 */
export function taskPressed(outcome: PlanLifecycleMutationOutcome, failedText = DONE_FAILED): Pressed {
	switch (outcome.status) {
		case 'success': return { outcome: 'succeeded' };
		case 'conflict': return { outcome: 'refused', reason: 'changed', text: 'This task changed. Showing the latest.' };
		case 'forbidden': return {
			outcome: 'refused', reason: 'forbidden', text: 'You can’t change this task. Ask the agent in chat to change it.',
		};
		// The server's own reason for refusing: pressing again won't change it.
		default: return outcome.refused
			? { outcome: 'refused', reason: 'rejected', text: outcome.message }
			: { outcome: 'failed', text: failedText, ...(outcome.reference ? { reference: outcome.reference } : {}) };
	}
}

/**
 * Approve or Reject on a fill approval, through the call the chat's approval panel makes. The panel shows the
 * line; a request that changed shows its new details on the re-read, and one already gone leaves with the line.
 */
export async function decideFillPress(fill: HostAccessFill, decision: HostAccessLeaseDecision, choice?: FillChoice): Promise<Pressed> {
	try {
		await decideHostAccessLease(fill, decision, choice);
		return SUCCEEDED;
	} catch (caught) {
		const failure = decisionFailure(caught, decision, 'fill');
		const text = failure.notice;
		if (failure.gone) return { outcome: 'refused', reason: 'gone', text, final: true };
		if (failure.refresh) return { outcome: 'refused', reason: 'changed', text };
		return { outcome: 'failed', text };
	}
}
