import { flushSync, mount, unmount } from 'svelte';
import { get, writable } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import DecisionLeaf from './DecisionLeaf.svelte';
import { decisionDetail } from '../__tests__/fixtures/attentionQueue';
import { emptyWorkspace, newInstanceId, openTab } from '$lib/artifactTabs';
import { openDecisionTab } from '$lib/artifactAuxiliaryTabs';
import { closeArtifactTab, setActiveTab, threadWorkspaces } from '$lib/stores/artifactWorkspace';
import { connectionState } from '$lib/stores/connection';
import { token } from '$lib/stores/auth';
import { requestDecisionOpen as sendDecisionOpen } from '$lib/decisionLeafFocus';
import type { AttentionQueue, AttentionQueueItem, DecisionDetail } from '$lib/api/attentionQueue';

const STORAGE_KEY = 'corsia:artifactWorkspace:v1';
const LANE = 't1';

const closeTab = vi.hoisted(() => vi.fn());
const sendAnswer = vi.hoisted(() => vi.fn());
const emit = vi.hoisted(() => vi.fn());

// The close is watched and then performed, so a case can assert on it without losing what closing does.
vi.mock('$lib/stores/artifactWorkspace', async (original) => {
	const real = await original<typeof import('$lib/stores/artifactWorkspace')>();
	return {
		...real,
		closeArtifactTab: (threadId: string, instanceId: string) => {
			closeTab(threadId, instanceId);
			return real.closeArtifactTab(threadId, instanceId);
		},
	};
});
vi.mock('$lib/stores/attentionAnswer.svelte', () => ({
	newMutationId: () => 'mutation-1',
	sendAnswer,
}));
vi.mock('$lib/product_events', () => ({ emitProductEvent: emit }));
// The shared queue the plan pane's rows read, which its press has just re-read: the leaf opens on it and reads nothing
// on open. A re-read is asserted, and replaced by the queue each case says the server would answer next.
const shared = vi.hoisted(() => ({ next: null as AttentionQueue | null, failNext: false }));
const reloadQueue = vi.hoisted(() => vi.fn());
vi.mock('$lib/stores/attentionQueueState.svelte', async () => {
	const { writable: store } = await import('svelte/store');
	const visibleQueue = store<AttentionQueue>({ current: null, count: 0, items: [] });
	const stale = store(false);
	return { visibleQueue, stale, reload: reloadQueue };
});
const queueState = await import('$lib/stores/attentionQueueState.svelte');
const queueStores = queueState as unknown as {
	visibleQueue: ReturnType<typeof writable<AttentionQueue>>;
	stale: ReturnType<typeof writable<boolean>>;
};

function decisionRow(over: Partial<DecisionDetail> = {}): AttentionQueueItem {
	const detail = decisionDetail({
		id: 'decision-venue',
		title: 'Which venue for the spring meetup?',
		context: 'The group has outgrown the community room.',
		options: [
			{ id: 'A', label: 'The community room', detail: 'Free, and closest to most members.' },
			{ id: 'B', label: 'The park pavilion', detail: 'Outdoors, and needs a rain date.' },
			{ id: 'C', label: 'A member’s garage', detail: 'Cheap, and seats twelve.' },
		],
		...over,
	});
	detail.source = {
		thread_id: LANE,
		thread_label: 'This lane',
		project_id: 'project-1',
		project_label: 'Project One',
		parent_reviewed: true,
	};
	return { external_id: detail.id, renderer: 'decision', detail };
}

const queueOf = (rows: AttentionQueueItem[]): AttentionQueue => ({ current: rows[0] ?? null, count: rows.length, items: rows });

/** The queue as the plan's press left it, which the leaf opens on. */
function answerQueue(rows: AttentionQueueItem[]) {
	queueStores.visibleQueue.set(queueOf(rows));
}

function requestDecisionOpen(lane: string, id: string) {
	const row = get(queueStores.visibleQueue).items.find((candidate) => candidate.external_id === id);
	sendDecisionOpen(lane, id, row ? { status: 'live', row } : { status: 'gone' });
}

/** What the server answers the next re-read with. */
function nextRead(rows: AttentionQueueItem[]) {
	shared.next = queueOf(rows);
}

/** The lane already holds a document tab, and the decision is pressed open beside it. */
function laneWithADocument(): string {
	const opened = openDecisionTab(
		openTab(emptyWorkspace(), { path: '/notes.md', title: 'notes' }),
		{ externalId: 'decision-venue', title: 'Which venue for the spring meetup?' },
		newInstanceId,
	);
	threadWorkspaces.set({ [LANE]: opened });
	return opened.activeTabId!;
}

let host: HTMLElement;
let component: Record<string, unknown> | null = null;

function mountLeaf(instanceId: string) {
	component = mount(DecisionLeaf, {
		target: host,
		props: { threadId: LANE, instanceId, externalId: 'decision-venue' },
	});
	flushSync();
}

const settled = () => new Promise((resolve) => setTimeout(resolve, 0));
const buttons = () => [...host.querySelectorAll<HTMLButtonElement>('button')];
const buttonNamed = (label: string) => buttons().find((b) => (b.textContent ?? '').trim() === label);

beforeEach(() => {
	localStorage.clear();
	host = document.createElement('div');
	document.body.appendChild(host);
	// The pane's controls stay disabled while the app is offline, so a case must say it is connected.
	connectionState.set('connected');
	token.set('test-session');
	shared.next = null;
	shared.failNext = false;
	queueStores.stale.set(false);
	reloadQueue.mockReset();
	reloadQueue.mockImplementation(async () => {
		if (shared.failNext) { queueStores.stale.set(true); return; }
		queueStores.stale.set(false);
		if (shared.next) queueStores.visibleQueue.set(shared.next);
	});
	// jsdom lays nothing out, so every connected element would read as hidden to the focus return.
	vi.spyOn(Element.prototype, 'getClientRects').mockImplementation(function (this: Element) {
		return (this.isConnected ? [{}] : []) as unknown as DOMRectList;
	});
	closeTab.mockReset();
	sendAnswer.mockReset();
	emit.mockReset();
	vi.stubGlobal('fetch', vi.fn(async () => ({
		ok: !shared.failNext, status: shared.failNext ? 500 : 200,
		json: async () => (shared.next ?? get(queueStores.visibleQueue)).items.find((row) => row.external_id === 'decision-venue') ?? null,
		headers: { get: () => null },
	})));
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	threadWorkspaces.set({});
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

describe('a decision leaf in its own lane', () => {
	it('shows the handed row even when the queue has no decision', async () => {
		const instanceId = laneWithADocument();
		answerQueue([]);
		sendDecisionOpen(LANE, 'decision-venue', { status: 'live', row: decisionRow() });
		mountLeaf(instanceId);
		await settled();
		expect(host.textContent).toContain('Which venue for the spring meetup?');
		expect(reloadQueue).not.toHaveBeenCalled();
	});

	it('opens a failed read in the tab and retries by id', async () => {
		const instanceId = laneWithADocument();
		answerQueue([]);
		sendDecisionOpen(LANE, 'decision-venue', { status: 'unavailable' });
		mountLeaf(instanceId);
		await settled();
		expect(host.textContent).toContain('This decision couldn’t load. Try again.');
		nextRead([decisionRow()]);
		buttonNamed('Retry')!.click();
		await settled();
		await settled();
		expect(buttonNamed('Answer')).toBeTruthy();
		expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('/api/attention/decisions/decision-venue'))).toBe(true);
	});

	it('shows what the queue holds at once when its tab comes back, while its own read runs', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		mountLeaf(instanceId);

		expect(host.textContent).toContain('Which venue for the spring meetup?');
		expect(host.textContent).not.toContain('Loading…');
		await settled();
		await settled();
		expect(buttonNamed('Answer')).toBeTruthy();
	});

	it('keeps the decision in front when a later press on the plan could not read it', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		requestDecisionOpen(LANE, 'decision-venue');
		mountLeaf(instanceId);
		await settled();

		sendDecisionOpen(LANE, 'decision-venue', { status: 'unavailable' });
		await settled();

		expect(buttonNamed('Answer')).toBeTruthy();
		expect(host.textContent).not.toContain('This decision couldn’t load. Try again.');
	});

	it('shows the decision when a later press on the plan finds it waiting after all', async () => {
		const instanceId = laneWithADocument();
		answerQueue([]);
		requestDecisionOpen(LANE, 'decision-venue');
		mountLeaf(instanceId);
		await settled();
		expect(host.textContent).toContain('This decision no longer needs you.');

		sendDecisionOpen(LANE, 'decision-venue', { status: 'live', row: decisionRow() });
		await settled();

		expect(buttonNamed('Answer')).toBeTruthy();
	});

	it('keeps the receipt when the plan is pressed again after the answer landed', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		sendAnswer.mockResolvedValue({ status: 'ok' });
		requestDecisionOpen(LANE, 'decision-venue');
		mountLeaf(instanceId);
		await settled();
		host.querySelector<HTMLInputElement>('input[type="radio"][value="B"]')!.click();
		await settled();
		nextRead([]);
		buttonNamed('Answer')!.click();
		await settled();
		await settled();

		sendDecisionOpen(LANE, 'decision-venue', { status: 'gone' });
		await settled();

		expect(host.textContent).toContain('Answered: The park pavilion.');
		expect(host.textContent).not.toContain('This decision no longer needs you.');
	});

	it('renders the decision the queue still lists, with its context and its options', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		mountLeaf(instanceId);
		await settled();

		expect(host.textContent).toContain('Which venue for the spring meetup?');
		expect(host.textContent).toContain('The group has outgrown the community room.');
		expect(host.textContent).toContain('The community room');
		expect(host.textContent).toContain('The park pavilion');
		expect(host.textContent).toContain('A member’s garage');
		expect(buttonNamed('Answer')).toBeTruthy();
	});

	it('says the decision no longer needs you when the queue no longer lists it, and closes the tab', async () => {
		const instanceId = laneWithADocument();
		answerQueue([]);
		mountLeaf(instanceId);
		await settled();

		expect(host.textContent).toContain('This decision no longer needs you.');
		expect(buttonNamed('Close tab')).toBeTruthy();
		buttonNamed('Close tab')!.click();
		expect(closeTab).toHaveBeenCalledWith(LANE, instanceId);
	});

	it('reads nothing when the plan opens it: the plan’s press has just read the queue', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		requestDecisionOpen(LANE, 'decision-venue');
		mountLeaf(instanceId);
		await settled();

		expect(reloadQueue).not.toHaveBeenCalled();
	});

	it('reads the queue once when its tab comes back without a press, before calling the decision gone', async () => {
		const instanceId = laneWithADocument();
		// The person comes back to the tab: the queue it holds is older than the server's, which still lists it.
		answerQueue([]);
		nextRead([decisionRow()]);
		mountLeaf(instanceId);
		await settled();
		await settled();

		expect(reloadQueue).toHaveBeenCalledOnce();
		expect(host.textContent).not.toContain('This decision no longer needs you.');
		expect(buttonNamed('Answer')).toBeTruthy();
	});

	it('says the decision no longer needs you when it was settled while the person was away from its tab', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		nextRead([]);
		mountLeaf(instanceId);
		await settled();
		await settled();

		expect(reloadQueue).toHaveBeenCalledOnce();
		expect(host.textContent).toContain('This decision no longer needs you.');
		expect(buttonNamed('Answer')).toBeUndefined();
	});

	it('does not call a failed read on a returning tab a closed decision', async () => {
		const instanceId = laneWithADocument();
		answerQueue([]);
		shared.failNext = true;
		mountLeaf(instanceId);
		await settled();
		await settled();

		expect(host.textContent).toContain('This decision couldn’t load. Try again.');
		expect(host.textContent).not.toContain('This decision no longer needs you.');
		shared.failNext = false;
		nextRead([decisionRow()]);
		buttonNamed('Retry')!.click();
		await settled();
		await settled();
		expect(buttonNamed('Answer')).toBeTruthy();
	});

	it('takes the decision off the plan after the answer, by re-reading the shared queue', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		sendAnswer.mockResolvedValue({ status: 'ok' });
		requestDecisionOpen(LANE, 'decision-venue');
		mountLeaf(instanceId);
		await settled();

		host.querySelector<HTMLInputElement>('input[type="radio"][value="B"]')!.click();
		await settled();
		nextRead([]);
		buttonNamed('Answer')!.click();
		await settled();
		await settled();

		// The plan pane’s rows read that same store, so this re-read is what leaves the row empty.
		expect(reloadQueue).toHaveBeenCalledOnce();
		expect(get(queueStores.visibleQueue).items).toEqual([]);
		// The answer is counted as given beside the chat, not in Activity.
		expect(emit).toHaveBeenCalledWith('activity', 'acted', { surface: 'lane', kind: 'decision', action: 'answer', outcome: 'succeeded' });
	});

	it('shows the band’s receipt with what was chosen once the answer lands, and focuses Close tab', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		sendAnswer.mockResolvedValue({ status: 'ok' });
		mountLeaf(instanceId);
		await settled();

		host.querySelector<HTMLInputElement>('input[type="radio"][value="B"]')!.click();
		await settled();
		// The answer lands, and the re-read that follows no longer lists the item.
		nextRead([]);
		buttonNamed('Answer')!.click();
		await settled();
		await settled();

		expect(sendAnswer).toHaveBeenCalledOnce();
		expect(host.textContent).toContain('Answered: The park pavilion.');
		expect(host.textContent).not.toContain('A member’s garage');
		expect(document.activeElement).toBe(buttonNamed('Close tab'));
		buttonNamed('Close tab')!.click();
		expect(closeTab).toHaveBeenCalledWith(LANE, instanceId);
	});

	it('keeps the decision and the server’s reason when an answer is finally refused', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		sendAnswer.mockResolvedValue({ status: 'gone', message: 'Someone else answered this decision first.' });
		mountLeaf(instanceId);
		await settled();

		host.querySelector<HTMLInputElement>('input[type="radio"][value="B"]')!.click();
		await settled();
		// The refusal let the item go, so the re-read no longer lists it.
		nextRead([]);
		buttonNamed('Answer')!.click();
		await settled();
		await settled();

		expect(host.textContent).toContain('Someone else answered this decision first.');
		expect(host.textContent).toContain('Which venue for the spring meetup?');
		expect(host.textContent).not.toContain('This decision no longer needs you.');
		expect(host.textContent).not.toContain('Answered');
	});
});

describe('focus around a decision opened from the plan', () => {
	function planRow(): HTMLButtonElement {
		const row = document.createElement('button');
		row.dataset.decisionRow = 'decision-venue';
		document.body.appendChild(row);
		return row;
	}

	it('puts focus on the decision’s heading when the plan opened it', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		requestDecisionOpen(LANE, 'decision-venue');
		mountLeaf(instanceId);
		await settled();

		const heading = host.querySelector('h1');
		expect(heading).toBeTruthy();
		expect(document.activeElement).toBe(heading);
	});

	it('leaves focus alone when the tab is only selected again', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		const row = planRow();
		row.focus();
		mountLeaf(instanceId);
		await settled();

		expect(document.activeElement).toBe(row);
		row.remove();
	});

	it('moves focus from Retry to what the read found, so it never drops to the page', async () => {
		const instanceId = laneWithADocument();
		answerQueue([]);
		shared.failNext = true;
		mountLeaf(instanceId);
		await settled();
		await settled();

		// The decision was settled meanwhile: Retry gives way to that line, and focus goes with it.
		shared.failNext = false;
		nextRead([]);
		const retry = buttonNamed('Retry')!;
		retry.focus();
		retry.click();
		await settled();
		await settled();
		const line = host.querySelector('[data-decision-state]');
		expect(line?.textContent).toBe('This decision no longer needs you.');
		expect(document.activeElement).toBe(line);
	});

	it('keeps focus on the failed line when Retry fails again', async () => {
		const instanceId = laneWithADocument();
		answerQueue([]);
		shared.failNext = true;
		mountLeaf(instanceId);
		await settled();
		await settled();

		const retry = buttonNamed('Retry')!;
		retry.focus();
		retry.click();
		await settled();
		await settled();
		const line = host.querySelector('[data-decision-state]');
		expect(line?.textContent).toBe('This decision couldn’t load. Try again.');
		expect(document.activeElement).toBe(line);
	});

	it('hands focus back to the plan row that opened it when its tab closes', async () => {
		const instanceId = laneWithADocument();
		answerQueue([]);
		const row = planRow();
		requestDecisionOpen(LANE, 'decision-venue');
		mountLeaf(instanceId);
		await settled();
		expect(document.activeElement).toBe(host.querySelector('[data-decision-state]'));

		buttonNamed('Close tab')!.click();
		await settled();
		expect(document.activeElement).toBe(row);
		row.remove();
	});
});

describe('the leaf’s workspace key', () => {
	it('leaves the lane’s own tabs alone when the decision opens beside them', async () => {
		const instanceId = laneWithADocument();
		const documentTab = get(threadWorkspaces)[LANE].tabs.find((tab) => tab.kind === 'document')!;
		answerQueue([decisionRow()]);
		mountLeaf(instanceId);
		await settled();

		// The lane keeps its document tab: the pane’s document opener closes every tab under the key it is given.
		const tabs = get(threadWorkspaces)[LANE].tabs;
		expect(tabs.map((tab) => tab.kind)).toEqual(['document', 'decision']);
		expect(tabs.some((tab) => tab.instanceId === documentTab.instanceId)).toBe(true);

		// And it is still the person's to select: choosing it puts it forward again.
		setActiveTab(LANE, documentTab.instanceId);
		expect(get(threadWorkspaces)[LANE].activeTabId).toBe(documentTab.instanceId);
		setActiveTab(LANE, instanceId);
		expect(get(threadWorkspaces)[LANE].activeTabId).toBe(instanceId);
	});

	it('never names a workspace of its own, before or after the tab closes', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		mountLeaf(instanceId);
		await settled();

		// Neither the store nor what is written to disk carries a key of the leaf's own.
		const leafKeys = () => {
			const persisted = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}').threads ?? {};
			return [...Object.keys(get(threadWorkspaces)), ...Object.keys(persisted)].filter((key) => key.startsWith('decision:'));
		};
		expect(leafKeys()).toEqual([]);

		closeArtifactTab(LANE, instanceId);
		await settled();
		expect(leafKeys()).toEqual([]);
		// What is left is the lane and its own document tab, exactly as it was before the decision opened.
		expect(Object.keys(get(threadWorkspaces))).toEqual([LANE]);
		expect(get(threadWorkspaces)[LANE].tabs.map((tab) => tab.kind)).toEqual(['document']);
	});
});