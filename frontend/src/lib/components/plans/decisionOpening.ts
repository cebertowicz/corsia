/**
 * What a press on a plan's decision opens. The Needs-you queue decides which rows and what count the plan shows, and
 * which row the count stands for. Whether a named decision still waits is that decision's own read by id
 * (`readDecision`), never its absence from the queue: the queue is ranked, cut to a cap, and leaves out a paused
 * plan's decisions, which stay answerable.
 */
import { readDecision, type AttentionQueueItem, type DecisionRead } from '$lib/api/attentionQueue';
import { checkDecision, reload, type DecisionCheck } from '$lib/stores/attentionQueueState.svelte';
import { openActivity } from '$lib/stores/activityOpen';
import { openPlanDecisionLeaf } from '$lib/planLeafReturn';

export interface Press {
	/** The chat pressed in. */
	lane: string;
	/** False once the pane shows another chat: a read can outlast the press, and no decision opens over another chat. */
	stillHere: () => boolean;
	/** Runs the opening once a surface over the lane has stepped back (`ThreadPlanPane`'s `beforeDecisionOpens`). */
	before: (open: () => void) => void;
}

/** Reads the decision and opens its tab if it waits; otherwise says what the pressed row or count notes in its place. */
async function openWaiting(externalId: string, from: 'row' | 'count', press: Press): Promise<DecisionCheck> {
	const result = await readDecision(externalId);
	if (result.status !== 'live') return result.status === 'gone' ? 'empty' : 'unavailable';
	if (press.stillHere()) {
		press.before(() => openPlanDecisionLeaf(press.lane, externalId, result.row.detail.title, from, result));
	}
	return 'live';
}

/**
 * A row above the plan. A decision opens as a tab in this lane. The queue is re-read with it, so the rows a note
 * would sit among are the current ones. A row that is not a decision (a held reply, say) has no tab here and no read
 * of its own: the queue says whether it still waits, and Activity opens at it.
 */
export async function openQueueRow(item: AttentionQueueItem, press: Press): Promise<DecisionCheck> {
	if (item.renderer !== 'decision') {
		const outcome = await checkDecision(item.external_id);
		if (outcome === 'live') openActivity(item.external_id);
		return outcome;
	}
	const [outcome] = await Promise.all([openWaiting(item.external_id, 'row', press), reload()]);
	return outcome;
}

/**
 * The decision count. It stands for the queue's rows, so the re-read queue picks the one to open (`pick`): this
 * plan's own top row, else a direct child's, raised from its work. A count the client cannot tie to a row of this
 * plan (a deeper descendant's, say) has no lane here, so Activity opens.
 */
export async function openCounted(pick: () => AttentionQueueItem | undefined, press: Press): Promise<DecisionCheck> {
	const outcome = await checkDecision();
	if (outcome !== 'live') return outcome;
	const row = pick();
	if (!row) openActivity();
	else if (row.renderer !== 'decision') openActivity(row.external_id);
	else return openWaiting(row.external_id, 'count', press);
	return 'live';
}

/**
 * A plan step's own decision, pressed on the step's row. The press comes from no row or count above the plan, so it
 * notes nothing there: it always ends in the decision's tab in this lane, which shows the decision, or its own line
 * for one that no longer waits or could not be read. Until the read gives the decision's title, the tab carries the
 * step's (`stepTitle`). A waiting decision raised further down than a direct helper (`children`) has no lane here,
 * so Activity opens at it.
 */
export async function openStepDecision(
	externalId: string, stepTitle: string, children: () => Set<string>, press: Press,
): Promise<DecisionRead['status']> {
	const result = await readDecision(externalId);
	if (!press.stillHere()) return result.status;
	if (result.status === 'live') {
		const source = result.row.detail.source?.thread_id;
		if (source !== press.lane && !(source && children().has(source))) {
			openActivity(externalId);
			return 'live';
		}
	}
	const title = result.status === 'live' ? result.row.detail.title : stepTitle;
	press.before(() => openPlanDecisionLeaf(press.lane, externalId, title, 'row', result));
	return result.status;
}
