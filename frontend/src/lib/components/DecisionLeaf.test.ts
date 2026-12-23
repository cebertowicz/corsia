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
import { requestDecisionOpen } from '$lib/decisionLeafFocus';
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
// The shared queue the plan pane's rows read: the leaf shows its row while the leaf's own read of the decision runs.
// A queue re-read is asserted, and replaced by the queue each case says the server would answer next. The read by id
// answers with that same queue's row unless a case says otherwise (`byId`: a paused plan's decision is in no queue),
// and `gate` holds it open.
const shared = vi.hoisted(() => ({
	next: null as AttentionQueue | null, failNext: false,
	byId: undefined as AttentionQueueItem | null | undefined, gate: null as Promise<void> | null,
}));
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

/** What the server answers the next re-read with: the queue's, and the decision's own unless `byId` says otherwise. */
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
/** How many times the decision was read by its id. */
const readsById = () => vi.mocked(fetch).mock.calls.filter(([url]) => String(url).includes('/api/attention/decisions/decision-venue')).length;

beforeEach(() => {
	localStorage.clear();
	host = document.createElement('div');
	document.body.appendChild(host);
	// The pane's controls stay disabled while the app is offline, so a case must say it is connected.
	connectionState.set('connected');
	token.set('test-session');
	shared.next = null;
	shared.failNext = false;
	shared.byId = undefined;
	shared.gate = null;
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
	vi.stubGlobal('fetch', vi.fn(async () => {
		if (shared.gate) await shared.gate;
		const listed = (shared.next ?? get(queueStores.visibleQueue)).items.find((row) => row.external_id === 'decision-venue') ?? null;
		return {
			ok: !shared.failNext, status: shared.failNext ? 500 : 200,
			json: async () => (shared.byId === undefined ? listed : shared.byId),
			headers: { get: () => null },
		};
	}));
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
	it('shows a decision the queue does not list, a paused plan’s say, from its own read', async () => {
		const instanceId = laneWithADocument();
		answerQueue([]);
		shared.byId = decisionRow();
		requestDecisionOpen(LANE, 'decision-venue');
		mountLeaf(instanceId);
		// Nothing to show until the read lands, and never the line for a decision that closed.
		expect(host.textContent).toContain('Loading…');
		expect(host.textContent).not.toContain('This decision no longer needs you.');
		await settled();
		await settled();
		expect(host.textContent).toContain('Which venue for the spring meetup?');
		expect(buttonNamed('Answer')).toBeTruthy();
		expect(readsById()).toBe(1);
		expect(reloadQueue).not.toHaveBeenCalled();
		// A read that shows the decision is not recorded as a miss.
		expect(emit).not.toHaveBeenCalledWith('plan', 'decision_read_missed', expect.anything());
	});

	it('says a read failed when the plan opens it and the read fails, and retries by id', async () => {
		const instanceId = laneWithADocument();
		answerQueue([]);
		shared.failNext = true;
		requestDecisionOpen(LANE, 'decision-venue');
		mountLeaf(instanceId);
		await settled();
		await settled();
		expect(host.textContent).toContain('This decision couldn’t load. Try again.');
		// The failed read is recorded apart from a decision that closed, and the read that then succeeds adds nothing.
		const misses = () => emit.mock.calls.filter(([, action]) => action === 'decision_read_missed');
		expect(misses()).toEqual([['plan', 'decision_read_missed', { reason: 'unavailable' }]]);
		shared.failNext = false;
		shared.byId = decisionRow();
		buttonNamed('Retry')!.click();
		await settled();
		await settled();
		expect(buttonNamed('Answer')).toBeTruthy();
		expect(readsById()).toBe(2);
		expect(misses()).toHaveLength(1);
	});

	it('starts no second request for a press on the plan while its read is in flight', async () => {
		const instanceId = laneWithADocument();
		answerQueue([]);
		shared.byId = decisionRow();
		let land = () => {};
		shared.gate = new Promise((resolve) => { land = resolve; });
		requestDecisionOpen(LANE, 'decision-venue');
		mountLeaf(instanceId);
		await settled();
		expect(readsById()).toBe(1);

		// The step's Open is pressed twice more while that read is still out: both join it.
		requestDecisionOpen(LANE, 'decision-venue');
		await settled();
		requestDecisionOpen(LANE, 'decision-venue');
		await settled();
		expect(readsById()).toBe(1);
		expect(host.textContent).toContain('Loading…');

		shared.gate = null;
		land();
		await settled();
		await settled();
		expect(buttonNamed('Answer')).toBeTruthy();
		expect(readsById()).toBe(1);
	});

	it('reads once more, after the read in flight, when an answer finds the decision changed', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		sendAnswer.mockResolvedValue({ status: 'stale' });
		let land = () => {};
		shared.gate = new Promise((resolve) => { land = resolve; });
		mountLeaf(instanceId);
		await settled();
		expect(readsById()).toBe(1);

		// The queue's row is on show while the first read is out, so the person can answer it. The decision changed
		// meanwhile: the answer is refused, and what the first read began with is older than that.
		host.querySelector<HTMLInputElement>('input[type="radio"][value="B"]')!.click();
		await settled();
		shared.byId = decisionRow({ context: 'The community room is booked that week.' });
		buttonNamed('Answer')!.click();
		await settled();
		await settled();
		// Still one request: the second waits for the first, never beside it.
		expect(readsById()).toBe(1);

		shared.gate = null;
		land();
		await settled();
		await settled();
		await settled();
		expect(readsById()).toBe(2);
		expect(host.textContent).toContain('The community room is booked that week.');
		expect(host.textContent).toContain('This decision changed. Showing the latest.');
	});

	/** Every decision the leaf asked the server for by id, in order. */
	const asked = () => vi.mocked(fetch).mock.calls.map(([url]) => String(url)).filter((url) => url.includes('/api/attention/decisions/'))
		.map((url) => decodeURIComponent(url.split('/api/attention/decisions/')[1].split(/[?#]/)[0]));
	/** The leaf with an answer sent and still out; `land` returns it. */
	async function answerInFlight(props: { threadId: string; instanceId: string; externalId: string }) {
		answerQueue([decisionRow()]);
		let land: (outcome: { status: string }) => void = () => {};
		sendAnswer.mockImplementation(() => new Promise((resolve) => { land = resolve; }));
		component = mount(DecisionLeaf, { target: host, props });
		flushSync();
		await settled();
		host.querySelector<HTMLInputElement>('input[type="radio"][value="B"]')!.click();
		await settled();
		buttonNamed('Answer')!.click();
		await settled();
		expect(sendAnswer).toHaveBeenCalledTimes(1);
		return (outcome: { status: string }) => land(outcome);
	}

	it('reads its own decision again, never the tab now in front, when an answer that did not land returns after the person moved on', async () => {
		// The pane passes this instance whatever tab is in front: once the person moves on, another's values, or none.
		let front: string | undefined = 'decision-venue';
		const land = await answerInFlight({ threadId: LANE, instanceId: laneWithADocument(), get externalId() { return front as string; } });
		front = undefined;
		land({ status: 'stale' });
		await settled();
		await settled();
		await settled();
		expect(asked()).toEqual(['decision-venue', 'decision-venue']);
		expect(emit).not.toHaveBeenCalledWith('plan', 'decision_read_missed', expect.anything());
	});

	it('starts no read and records no miss once its tab is gone, when an answer that did not land returns late', async () => {
		const land = await answerInFlight({ threadId: LANE, instanceId: laneWithADocument(), externalId: 'decision-venue' });
		unmount(component!);
		component = null;
		// The decision was settled elsewhere meanwhile: a read now would find none.
		shared.byId = null;
		land({ status: 'stale' });
		await settled();
		await settled();
		await settled();
		expect(asked()).toEqual(['decision-venue']);
		expect(emit).not.toHaveBeenCalledWith('plan', 'decision_read_missed', expect.anything());
	});

	it('records no miss for a read that returns after its tab is gone: nobody was shown what it found', async () => {
		const instanceId = laneWithADocument();
		let land = () => {};
		shared.gate = new Promise((resolve) => { land = resolve; });
		shared.byId = null;
		mountLeaf(instanceId);
		await settled();
		expect(asked()).toEqual(['decision-venue']);
		unmount(component!);
		component = null;
		shared.gate = null;
		land();
		await settled();
		await settled();
		expect(emit).not.toHaveBeenCalledWith('plan', 'decision_read_missed', expect.anything());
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

		shared.failNext = true;
		requestDecisionOpen(LANE, 'decision-venue');
		await settled();
		await settled();

		expect(readsById()).toBe(2);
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

		shared.byId = decisionRow();
		requestDecisionOpen(LANE, 'decision-venue');
		await settled();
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

		requestDecisionOpen(LANE, 'decision-venue');
		await settled();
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

	it('says the decision no longer needs you when its read finds it no longer waits, and closes the tab', async () => {
		const instanceId = laneWithADocument();
		answerQueue([]);
		mountLeaf(instanceId);
		await settled();

		expect(host.textContent).toContain('This decision no longer needs you.');
		expect(emit).toHaveBeenCalledWith('plan', 'decision_read_missed', { reason: 'gone' });
		expect(buttonNamed('Close tab')).toBeTruthy();
		buttonNamed('Close tab')!.click();
		expect(closeTab).toHaveBeenCalledWith(LANE, instanceId);
	});

	it('reads its decision once when the plan opens it, and the queue not at all', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		requestDecisionOpen(LANE, 'decision-venue');
		mountLeaf(instanceId);
		await settled();
		await settled();

		expect(readsById()).toBe(1);
		expect(reloadQueue).not.toHaveBeenCalled();
	});

	it('reads its decision once when its tab comes back without a press, before calling the decision gone', async () => {
		const instanceId = laneWithADocument();
		// The person comes back to the tab: the queue it holds does not list the decision, which still waits.
		answerQueue([]);
		shared.byId = decisionRow();
		mountLeaf(instanceId);
		await settled();
		await settled();

		expect(readsById()).toBe(1);
		expect(reloadQueue).not.toHaveBeenCalled();
		expect(host.textContent).not.toContain('This decision no longer needs you.');
		expect(buttonNamed('Answer')).toBeTruthy();
	});

	it('says the decision no longer needs you when it was settled while the person was away from its tab', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		shared.byId = null;
		mountLeaf(instanceId);
		await settled();
		await settled();

		expect(readsById()).toBe(1);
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