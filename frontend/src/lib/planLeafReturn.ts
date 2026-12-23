import { get } from 'svelte/store';
import { isPaneDrawer, paneOpen } from '$lib/stores/paneOpen';
import { activeThreadId } from '$lib/stores/threads';
import { focusPlanNode } from '$lib/planNodeFocus';
import { requestDecisionOpen } from '$lib/decisionLeafFocus';
import { emitProductEvent } from '$lib/product_events';
import { openActivity } from '$lib/stores/activityOpen';
import { visibleQueue } from '$lib/stores/attentionQueueState.svelte';
import { openArtifactTab, openBrowserPane, openDecisionTab, openLegacyDiscussionArchiveTab, openSubagentConversationTab } from '$lib/stores/artifactWorkspace';
import type { AttentionQueueItem } from '$lib/api/attentionQueue';
import type { OperatorArtifactLink } from '$lib/api/plans';
import type { ArtifactTab } from '$lib/artifactTabTypes';

/**
 * Returns to the plan node that opened a subagent artifact leaf, through the
 * same focus path as an attention item (`planNodeFocus`): the plan shows (the
 * pane, or the plan drawer on a phone) with that node revealed and focused. A
 * node of a nested subagent plan carries its owning step, shown when the
 * nested row no longer is.
 */
export async function returnToPlanNode(
	source: Pick<ArtifactTab, 'sourceNodeId' | 'sourceStepId'> | null | undefined,
): Promise<void> {
	const threadId = get(activeThreadId);
	if (source?.sourceNodeId && threadId) {
		await focusPlanNode(threadId, source.sourceNodeId, source.sourceStepId ?? null);
	}
}

/**
 * Opens a plan child's subagent conversation as an artifact tab. A docked pane
 * stays as it is; an overlay pane (`isPaneDrawer`) closes to show the tab, as
 * every other artifact opener does.
 */
export function openPlanSubagentLeaf(
	threadId: string | null,
	nodeId: string,
	childThreadId: string,
	title: string,
	stepId?: string,
): void {
	if (!threadId) return;
	openSubagentConversationTab(threadId, {
		threadId: childThreadId, title, sourceNodeId: nodeId, sourceStepId: stepId,
	});
	if (isPaneDrawer()) paneOpen.set(false);
}

/**
 * Opens one of the lane's own decisions as an artifact tab, so answering it happens where the person
 * asked. A docked pane stays as it is; an overlay pane (`isPaneDrawer`) closes to show the tab, as
 * every other artifact opener does. The decision's leaf takes focus once it shows, whether the press
 * opened it or found it already open.
 */
function openPlanDecisionLeaf(
	threadId: string | null,
	externalId: string,
	title: string,
	from: 'row' | 'count',
): void {
	if (!threadId) return;
	emitProductEvent('plan', 'decision_opened', { from });
	requestDecisionOpen(threadId, externalId);
	openDecisionTab(threadId, { externalId, title });
	if (isPaneDrawer()) paneOpen.set(false);
}

/**
 * Opens one of the queue rows a plan lists on its one surface: a decision as a tab in `lane`, opened
 * through `step`; anything else, such as a held reply, in Activity, where it can be acted on.
 */
export function openPlanQueueRow(
	row: AttentionQueueItem,
	lane: string,
	from: 'row' | 'count',
	step: (open: () => void) => void,
): void {
	if (row.renderer !== 'decision') return openActivity(row.external_id);
	step(() => openPlanDecisionLeaf(lane, row.external_id, row.detail.title, from));
}

/**
 * A plan step's Open, for the decision that step waits on: its tab opens in the chat it was pressed in, whichever
 * plan shown in that chat's pane holds the step. Nothing is read here, and no list is asked whether the decision
 * still waits: the Needs-you list is ranked, cut to a cap and leaves out a paused plan's decisions, which stay
 * answerable. The tab reads its own decision and says what it found (`DecisionLeaf`). The list only lends the tab
 * its name when it holds the decision; otherwise the tab is named as the pressed step is.
 */
export function openPlanStepDecision(
	externalId: string,
	lane: string,
	stepTitle: string,
	step: (open: () => void) => void,
): void {
	const listed = get(visibleQueue).items.find((item) => item.external_id === externalId);
	step(() => openPlanDecisionLeaf(lane, externalId, listed?.detail.title ?? stepTitle, 'row'));
}

/** Opens a plan ask in its one canonical surface. */
export function openPlanAsk(
	threadId: string | null,
	artifact: OperatorArtifactLink,
	nodeTitle: string,
	openDecision: (externalId: string) => void,
): void {
	if (!threadId) return;
	if (artifact.type === 'plan-decision') {
		openDecision(artifact.external_id);
		return;
	}
	openArtifactTab(threadId, {
		artifactId: artifact.id,
		path: artifact.path ?? artifact.external_id,
		title: artifact.title ?? nodeTitle,
	});
	if (isPaneDrawer()) paneOpen.set(false);
}

/**
 * Opens a thread's shared browser in front, the person's own open: `browserThreadId`'s browser in
 * `threadId`'s pane (none: the thread the person is looking at). An overlay pane closes to show it, as
 * every other plan opener does.
 */
export function openPlanBrowser(browserThreadId: string, threadId: string | null = null): void {
	openBrowserPane(threadId ?? get(activeThreadId) ?? browserThreadId, false, browserThreadId);
	if (isPaneDrawer()) paneOpen.set(false);
}

/** Opens a plan child's legacy discussion archive as an artifact tab. */
export function openPlanDiscussionLeaf(
	threadId: string | null,
	artifactId: string,
	title: string,
): void {
	if (!threadId) return;
	openLegacyDiscussionArchiveTab(threadId, {
		artifactId,
		title: `Discussion archive — ${title}`,
	});
	if (isPaneDrawer()) paneOpen.set(false);
}
