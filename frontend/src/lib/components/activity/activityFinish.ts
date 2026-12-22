import { readNodeAsk, type ActivityQueueItem } from '$lib/api/activityQueue';
import { dismissCommentAttention } from '$lib/api/docs';
import { emitProductEvent } from '$lib/product_events';
import { toasts } from '$lib/stores/toast';
import { decisionOf, taskOf } from './activityItems';
import { CLOSED_FAILED, DONE_FAILED, markTaskDonePress, wontDoTaskPress, type Pressed } from './activityPress';
import type { FinishAction } from './askMenu';

export type { FinishAction };

/**
 * What ends an item from its row's menu: a task both ways, a document's waiting comments by dismissing them, a question
 * only as Won't do (its answer is its Done).
 */
export function finishOf(item: ActivityQueueItem): readonly FinishAction[] {
	const task = taskOf(item);
	if (task) return task.comment_artifact_id ? ['dismiss_comments'] : ['mark_done', 'close_node'];
	return decisionOf(item) ? ['close_node'] : [];
}

const DECISION_FAILED = 'Couldn’t close this decision. Try again.';

/** Won't do on a question. Its row carries the question's revision, so its plan row's is read first. */
async function wontDoDecisionPress(decision: { plan_id: string; node_id: string }): Promise<Pressed> {
	const { nodeRevision } = await readNodeAsk(decision.node_id);
	// No longer waiting on the person: the re-read takes the row away.
	if (nodeRevision === null) return { outcome: 'refused', reason: 'gone', text: 'This decision isn’t waiting on you anymore.', final: true };
	const pressed = await wontDoTaskPress({ plan_id: decision.plan_id, node_id: decision.node_id, revision: nodeRevision });
	if (pressed.outcome === 'failed') return { ...pressed, text: DECISION_FAILED };
	return pressed.outcome === 'refused' && pressed.reason === 'changed'
		? { ...pressed, text: 'This decision changed. Showing the latest.' }
		: pressed;
}

const EVENT_ACTION: Record<FinishAction, string> = { dismiss_comments: 'dismiss_comments', mark_done: 'done', close_node: 'wont_do' };

async function finishPress(item: ActivityQueueItem, action: FinishAction): Promise<Pressed> {
	const task = taskOf(item);
	const decision = decisionOf(item);
	try {
		if (action === 'dismiss_comments') {
			if (task?.comment_artifact_id) await dismissCommentAttention(task.comment_artifact_id);
			return { outcome: 'succeeded' };
		}
		if (task) return await (action === 'mark_done' ? markTaskDonePress(task) : wontDoTaskPress(task));
		if (decision) return await wontDoDecisionPress(decision);
	} catch {
		if (action === 'dismiss_comments') return { outcome: 'failed', text: 'Couldn’t dismiss comments. Try again.' };
		// Never reached the server: the line below.
	}
	return { outcome: 'failed', text: decision ? DECISION_FAILED : action === 'mark_done' ? DONE_FAILED : CLOSED_FAILED };
}

/**
 * Done and Won't do from a row's menu, through the calls the item's own buttons make. The menu has closed by then, so
 * a refusal says why in a toast. The list re-reads unless nothing reached the server; when the open item leaves,
 * Activity moves on from it as it does after its own Done.
 */
export function createFinish(options: {
	openKey: () => string | null;
	actOnOpen: () => Promise<void>;
	reload: () => Promise<void>;
}) {
	return async (item: ActivityQueueItem, action: FinishAction): Promise<void> => {
		const pressed = await finishPress(item, action);
		emitProductEvent('activity', 'acted', {
			surface: 'activity', kind: item.kind, action: EVENT_ACTION[action], outcome: pressed.outcome,
			...(pressed.outcome === 'refused' ? { reason: pressed.reason } : {}),
		});
		if (pressed.outcome !== 'succeeded' && pressed.text) toasts.show(pressed.text, 'error');
		if (pressed.outcome === 'failed') return;
		if (pressed.outcome === 'succeeded' && item.key === options.openKey()) await options.actOnOpen();
		else await options.reload();
	};
}
