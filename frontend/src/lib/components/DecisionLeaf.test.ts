import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import DecisionLeaf from './DecisionLeaf.svelte';
import { decisionDetail } from '../__tests__/fixtures/attentionQueue';
import { emptyWorkspace, newInstanceId, openTab } from '$lib/artifactTabs';
import { openDecisionTab } from '$lib/artifactAuxiliaryTabs';
import { closeArtifactTab, setActiveTab, threadWorkspaces } from '$lib/stores/artifactWorkspace';
import { connectionState } from '$lib/stores/connection';
import type { ActivityQueueItem } from '$lib/api/activityQueue';
import type { DecisionDetail } from '$lib/api/attentionQueue';

const STORAGE_KEY = 'corsia:artifactWorkspace:v1';
const LANE = 't1';

const queueRead = vi.hoisted(() => vi.fn());
const closeTab = vi.hoisted(() => vi.fn());
const sendAnswer = vi.hoisted(() => vi.fn());
const emit = vi.hoisted(() => vi.fn());

vi.mock('$lib/api/activityQueue', async (original) => ({
	...(await original<typeof import('$lib/api/activityQueue')>()),
	fetchActivityQueue: queueRead,
}));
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
const reloadQueue = vi.hoisted(() => vi.fn());
// The shared queue is what the plan pane’s rows read, so the re-read after an answer is asserted, not run.
vi.mock('$lib/stores/attentionQueueState.svelte', () => ({ reload: reloadQueue }));

function decisionRow(over: Partial<DecisionDetail> = {}): ActivityQueueItem {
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
	return {
		key: `decision:${detail.id}`,
		external_id: detail.id,
		renderer: 'decision',
		kind: 'decision',
		title: detail.title,
		raised_at: detail.raised_at,
		source: {
			thread_id: LANE,
			thread_label: 'This lane',
			project_id: 'project-1',
			project_label: 'Project One',
			parent_reviewed: true,
		},
		open: null,
		rank: null,
		detail,
	};
}

function answerQueue(rows: ActivityQueueItem[]) {
	queueRead.mockResolvedValue({
		count: rows.length,
		items: rows,
		ranker: null,
		notifications: { count: 0, items: [] },
	});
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
	queueRead.mockReset();
	closeTab.mockReset();
	sendAnswer.mockReset();
	emit.mockReset();
	vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => null, headers: { get: () => null } })));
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

	it('says the decision is closed when the queue no longer lists it, and closes the tab', async () => {
		const instanceId = laneWithADocument();
		answerQueue([]);
		mountLeaf(instanceId);
		await settled();

		expect(host.textContent).toContain('This decision is closed.');
		expect(buttonNamed('Close tab')).toBeTruthy();
		buttonNamed('Close tab')!.click();
		expect(closeTab).toHaveBeenCalledWith(LANE, instanceId);
	});

	it('does not call a failed read a closed decision', async () => {
		const instanceId = laneWithADocument();
		queueRead.mockRejectedValue(new Error('HTTP 500'));
		mountLeaf(instanceId);
		await settled();

		expect(host.textContent).toContain('This decision couldn’t load.');
		expect(host.textContent).not.toContain('This decision is closed.');
	});

	it('takes the decision off the plan after the answer, by re-reading the shared queue', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		sendAnswer.mockResolvedValue({ status: 'ok' });
		mountLeaf(instanceId);
		await settled();
		reloadQueue.mockClear();

		host.querySelector<HTMLInputElement>('input[type="radio"][value="B"]')!.click();
		await settled();
		answerQueue([]);
		buttonNamed('Answer')!.click();
		await settled();
		await settled();

		// The plan pane’s rows read that same store, so this re-read is what leaves the row empty.
		expect(reloadQueue).toHaveBeenCalledOnce();
	});

	it('shows the band’s receipt once the answer lands and the item leaves', async () => {
		const instanceId = laneWithADocument();
		answerQueue([decisionRow()]);
		sendAnswer.mockResolvedValue({ status: 'ok' });
		mountLeaf(instanceId);
		await settled();

		host.querySelector<HTMLInputElement>('input[type="radio"][value="B"]')!.click();
		await settled();
		// The answer lands, and the re-read that follows no longer lists the item.
		answerQueue([]);
		buttonNamed('Answer')!.click();
		await settled();
		await settled();

		expect(sendAnswer).toHaveBeenCalledOnce();
		expect(host.textContent).toContain('Answered.');
		expect(host.textContent).not.toContain('The park pavilion');
		buttonNamed('Close tab')!.click();
		expect(closeTab).toHaveBeenCalledWith(LANE, instanceId);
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