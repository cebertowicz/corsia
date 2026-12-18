import { tick } from 'svelte';
import { markDocumentsRead, type ActivityDocumentDetail, type ActivityTaskDetail } from '$lib/api/activityQueue';
import type { AnswerOutcome } from '$lib/api/attentionQueue';
import { decideHeldReply, type HeldOutcome, type HeldVerb } from '$lib/api/heldReplies';
import { decideHostAccessLease, type FillChoice, type HostAccessFill, type HostAccessLeaseDecision } from '$lib/api/hostAccess';
import { decisionFailure } from '$lib/hostAccess/decisionFailure';
import { mutateUserTask, type PlanLifecycleMutationOutcome } from '$lib/api/plans';
import { clearExpiredSession } from '$lib/stores/auth';
import { emitProductEvent } from '$lib/product_events';
import { sendMessage } from '$lib/ws/send';

/** The presses in Activity's band; a failed one's button reads Try again. */
export type PressAction = 'answer' | 'send' | 'dont_send' | 'done' | 'wont_do' | 'comment' | 'approve' | 'reject';

/** Why a press could not go: the words its own button's Try again replaces. */
const DONE_FAILED = 'Couldn’t mark this task done. Try again.';
const CLOSED_FAILED = 'Couldn’t mark this task won’t do. Try again.';
const COMMENT_FAILED = 'Couldn’t send. Try again.';

/**
 * What the person said to the agent that raised an Activity item: the thread it goes to, which kind
 * of item it is, and that item's title as the pane shows it. The kind word and the title are what
 * lets the agent tell which of its own asks the words answer.
 */
export type ItemComment = { threadId: string | null; kind: 'task' | 'decision'; title: string; text: string };

/**
 * The person's comment, sent as any message they typed in that chat: the default delivery intent, the
 * item named, then their words. The input id, or null when nothing went -- the socket is not open, or
 * the item has no chat to send to.
 */
export function sendItemComment(comment: ItemComment): string | null {
	if (comment.threadId === null) return null;
	return sendMessage(comment.threadId, `Comment on ${comment.kind} "${comment.title}": ${comment.text.trim()}`);
}

/** What that item's band did with it. The comment button and Done-with-comment are one action here, wherever they are pressed. */
export function emitActed(kind: string, action: PressAction, outcome: 'succeeded' | 'refused' | 'failed', reason?: string) {
	emitProductEvent('activity', 'acted', {
		kind, action, outcome, ...(outcome === 'refused' ? { reason } : {}),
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

/**
 * Done on a task, as the person's step Done in a plan settles it. A comment they typed goes to the
 * agent that raised it first, so the words arrive with the news; `onSent` lets the caller let the
 * field go once it has, so pressing Done again after a failed settle cannot send it twice. A comment
 * that did not go leaves the task open: settling it would hide the words from the agent for good.
 */
export type TaskPress = (task: ActivityTaskDetail, comment?: ItemComment, onSent?: () => void) => Promise<Pressed>;

/**
 * What both of a task's close presses share, and the only place it is written: the words typed with the press go
 * to the agent that raised it first, so the news and the words arrive together, and `onSent` lets the caller let
 * the field go once they have, so pressing again after a failed settle cannot send them twice. `'failed'` means
 * they did not go, which leaves the task open for either close: settling it would hide the words for good.
 */
async function wordsFor(comment: ItemComment | undefined, onSent?: () => void): Promise<ItemComment | null | 'failed'> {
	// Nothing typed is nothing sent: the pane passes the field as it is, and an empty field stays empty.
	const words = comment?.text.trim() ? comment : null;
	if (!words) return null;
	if (sendItemComment(words) === null) return 'failed';
	onSent?.();
	return words;
}

export async function markTaskDonePress(task: ActivityTaskDetail, comment?: ItemComment, onSent?: () => void): Promise<Pressed> {
	if (await wordsFor(comment, onSent) === 'failed') return { outcome: 'failed', text: COMMENT_FAILED };
	const key = `mark_done:${task.node_id}:${task.revision}`;
	return taskPressed(await mutateUserTask(task.plan_id, 'mark_done', task.node_id, task.revision, key));
}

/** Done on a document: read up to the latest reply its row showed, so one that lands after stays unread. */
export async function markDocumentsReadPress(document: ActivityDocumentDetail): Promise<Pressed> {
	await markDocumentsRead([{ artifact_id: document.artifact_id, through_reply_id: document.latest_reply_id }]);
	return SUCCEEDED;
}

/**
 * Won't do on a task the person was asked to do, in one tap. What they typed is the reason, and it goes to
 * the agent that raised it first exactly as Done's does, so one field means one thing whatever they press;
 * with nothing typed the server records its own reason. A comment that did not go leaves the task open, as
 * it does for Done: closing it would hide the words from the agent for good. The task stays on its plan as
 * closed, not done.
 */
export async function wontDoTaskPress(
	task: ActivityTaskDetail, comment?: ItemComment, onSent?: () => void,
): Promise<Pressed> {
	// Nothing typed is nothing sent, and no reason: the server's own is what an empty close records.
	const words = await wordsFor(comment, onSent);
	if (words === 'failed') return { outcome: 'failed', text: COMMENT_FAILED };
	const key = `close_node:${task.node_id}:${task.revision}`;
	const outcome = await mutateUserTask(task.plan_id, 'close_node', task.node_id, task.revision, key, words?.text.trim());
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
 * does not report Done's failure.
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
			: { outcome: 'failed', text: failedText };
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
