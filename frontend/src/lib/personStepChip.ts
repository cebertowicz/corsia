import type { OperatorArtifactLink, OperatorEnvelope, OperatorNode } from '$lib/api/plans';
import type { UpdateCard } from '$lib/api/threadUpdates';
import { personStepInstructionsDocument } from '$lib/components/plans/nodeDetailsText';
import { focusPlanNode } from '$lib/planNodeFocus';
import { openPlanAsk, openPlanBrowser } from '$lib/planLeafReturn';
import { peekEntry, refresh } from '$lib/stores/plans.svelte';
import { planKeyString } from '$lib/stores/planKeys';

/** How a person step stands: the plan owns it; the card's own word only covers a step the plan read no longer lists. */
export type StepState = 'open' | 'done' | 'closed';

export function stepState(card: Pick<UpdateCard, 'step_state'>, node: Pick<OperatorNode, 'state'> | undefined): StepState {
	if (node) return node.state === 'accepted' || node.state === 'accepted_with_followup' ? 'done' : node.state === 'closed' ? 'closed' : 'open';
	return card.step_state ?? 'open';
}

/**
 * Whether an open step asks the person now: the plan row's own server word decides, so a step
 * parked in Later reads as its row does (Waiting). A step the plan read does not list keeps asking.
 */
export function stepAsks(node: Pick<OperatorNode, 'display'> | undefined): boolean {
	return !node?.display || node.display.label_key === 'needs_you';
}

/**
 * What Do → opens: the step's instructions document when it has one; a sign-in or other page in a
 * shared browser, that thread's browser; else the task's details in the plan.
 */
export type DoTarget =
	| { kind: 'document'; artifact: OperatorArtifactLink }
	| { kind: 'browser'; threadId: string }
	| { kind: 'details' };

export function doTarget(node: OperatorNode | undefined): DoTarget {
	const artifact = node ? personStepInstructionsDocument(node) : undefined;
	if (artifact) return { kind: 'document', artifact };
	return node?.browser_thread_id ? { kind: 'browser', threadId: node.browser_thread_id } : { kind: 'details' };
}

/**
 * Opens a step's document or browser in `threadId`'s pane; false for a step with neither, whose
 * details the plan shows instead. The chip, the plan row and a focus request all open through here.
 */
export function openStep(threadId: string | null, target: DoTarget, title: string, openDecision: (externalId: string) => void = () => {}): boolean {
	if (target.kind === 'document') openPlanAsk(threadId, target.artifact, title, openDecision);
	else if (target.kind === 'browser') openPlanBrowser(target.threadId, threadId);
	return target.kind !== 'details';
}

/** What a group of waiting tasks adds to its first task's title: "+6 more" for 7. */
export function moreLabel(count: number): string {
	return `+${count - 1} more`;
}

function threadNode(threadId: string, nodeId: string): OperatorNode | undefined {
	const payload = peekEntry(planKeyString({ kind: 'thread', id: threadId })).payload as OperatorEnvelope | null;
	return payload?.plans.flatMap((plan) => plan.nodes).find((node) => node.id === nodeId);
}

/**
 * Do → on a step: the same opens the plan row makes (`ThreadPlanPane.focusNode`), never a second
 * path. The plan is read first when the chip's own read has not landed, so a press never opens stale.
 */
export async function doStep(card: Pick<UpdateCard, 'thread_id' | 'node_id' | 'title'>): Promise<void> {
	if (!card.node_id) return;
	let node = threadNode(card.thread_id, card.node_id);
	if (!node) {
		await refresh({ kind: 'thread', id: card.thread_id });
		node = threadNode(card.thread_id, card.node_id);
	}
	if (openStep(card.thread_id, doTarget(node), card.title ?? node?.title ?? 'Task')) return;
	await focusPlanNode(card.thread_id, card.node_id, null, true);
}
