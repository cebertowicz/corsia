import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import PlanDrawerControl from '$lib/components/plans/PlanDrawerControl.svelte';
import { resetPlanRuntimeForTests } from '$lib/stores/plans.svelte';
import { resetObserversForTests } from '$lib/stores/planQuery.svelte';
import { __reset, queue } from '$lib/stores/attentionQueueState.svelte';
import { token } from '$lib/stores/auth';
import { activeThreadId } from '$lib/stores/threads';
import { threadWorkspaces } from '$lib/stores/artifactWorkspace';
import { decisionItem, queueBody, SOURCE } from './fixtures/attentionQueue';
import { EMPTY_DISTRIBUTION, operatorNode, planDisplay } from './fixtures/operatorPlan';
import { planFoldFields } from './fixtures/planFolds';

const decision = decisionItem({ id: 'decision-venue', title: 'Which venue?', source: { ...SOURCE, thread_id: 't1' } });
const waiting = () => queueBody(decision, 1, [decision]);

function envelope(threadId: string) {
	const nodes = [operatorNode({ id: 'node-1', title: `Step of ${threadId}`, state: 'active' })];
	return {
		contract_version: 2,
		as_of: 'now',
		target: { kind: 'thread', id: threadId, label: 'Thread' },
		revision_token: `rev-${threadId}`,
		attention: { awaiting_count: threadId === 't1' ? 1 : 0 },
		plans: [{
			plan: { id: `p-${threadId}`, owner_kind: 'thread', owner_id: threadId, state: 'active', revision: 1, updated_at: 'now' },
			owner: { label: 'Thread', project_id: null, thread_id: threadId },
			progress: { done: 0, total: 1, open: 1, open_above: 1, liveness: 'advancing', distribution: EMPTY_DISTRIBUTION },
			display: planDisplay('working', 'active'), oversize: null,
			current_node_ids: ['node-1'], next_node_ids: [],
			nodes, ...planFoldFields(nodes),
		}],
	};
}

const reply = (body: unknown) => ({ ok: true, status: 200, json: async () => body, headers: { get: () => null } });

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let props = $state({ threadId: 't1' });
let heldReads: (() => void)[] = [];
let widthListeners: ((event: { matches: boolean }) => void)[] = [];
let phone = true;

const settle = async () => {
	for (let pass = 0; pass < 4; pass += 1) {
		flushSync();
		await new Promise((resolve) => setTimeout(resolve, 0));
	}
	flushSync();
};
const sheet = () => document.querySelector('[data-adaptive-drawer]');
const chip = () => host.querySelector<HTMLButtonElement>('.plan-progress-chip')!;
async function openSheet() {
	chip().click();
	await settle();
}
async function pressRow() {
	document.querySelector<HTMLButtonElement>('[data-decision-row="decision-venue"]')!.click();
	await settle();
}
async function closeSheet() {
	document.querySelector<HTMLButtonElement>('[data-adaptive-drawer] .drawer-done')!.click();
	await settle();
}
async function answerReads() {
	for (const answer of heldReads.splice(0)) answer();
	await settle();
}
const decisionTabs = () => Object.entries(get(threadWorkspaces))
	.flatMap(([lane, ws]) => ws.tabs.filter((tab) => tab.kind === 'decision').map((tab) => [lane, tab.externalId]));

/** After whatever a case did, the chip must still open the sheet. */
async function expectChipWorks() {
	if (sheet()) return;
	await openSheet();
	expect(sheet()).not.toBeNull();
}

beforeEach(async () => {
	phone = true;
	widthListeners = [];
	heldReads = [];
	Object.defineProperty(window, 'matchMedia', {
		configurable: true,
		value: (query: string) => ({
			get matches() { return query === '(max-width: 768px)' && phone; },
			addEventListener: (_: string, listener: (event: { matches: boolean }) => void) => {
				if (query === '(max-width: 768px)') widthListeners.push(listener);
			},
			removeEventListener: () => {},
		}),
	});
	__reset();
	resetPlanRuntimeForTests();
	resetObserversForTests();
	threadWorkspaces.set({});
	token.set('test-bearer');
	activeThreadId.set('t1');
	queue.set(waiting());
	props.threadId = 't1';
	vi.stubGlobal('fetch', vi.fn((url: string) => {
		if (url.includes('/api/attention/queue')) {
			return new Promise((resolve) => heldReads.push(() => resolve(reply(waiting()))));
		}
		// A press reads its decision by id, with the queue beside it: a case holds both until it says the read answered.
		if (url.includes('/api/attention/decisions/')) {
			return new Promise((resolve) => heldReads.push(() => resolve(reply(decision))));
		}
		if (url.includes('/api/plans/operator')) return Promise.resolve(reply(envelope(url.includes('t2') ? 't2' : 't1')));
		return Promise.resolve(reply(null));
	}));
	host = document.createElement('div');
	document.body.appendChild(host);
	component = mount(PlanDrawerControl, { target: host, props });
	await settle();
	await openSheet();
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	threadWorkspaces.set({});
	resetObserversForTests();
	vi.unstubAllGlobals();
});

describe('a decision pressed in the phone’s plan sheet', () => {
	it('opens after the sheet closes, when the person waits', async () => {
		await pressRow();
		expect(decisionTabs()).toEqual([]);
		await answerReads();
		expect(decisionTabs()).toEqual([['t1', 'decision-venue']]);
		expect(sheet()).toBeNull();
		await expectChipWorks();
	});

	it('still opens when the person closed the sheet before the read answered', async () => {
		await pressRow();
		await closeSheet();
		await answerReads();
		expect(decisionTabs()).toEqual([['t1', 'decision-venue']]);
		await expectChipWorks();
	});

	it('closes a sheet reopened meanwhile, then opens', async () => {
		await pressRow();
		await closeSheet();
		await openSheet();
		await answerReads();
		expect(decisionTabs()).toEqual([['t1', 'decision-venue']]);
		expect(sheet()).toBeNull();
		await expectChipWorks();
	});

	it('ends in one tab when pressed again in a reopened sheet while the first read is pending', async () => {
		await pressRow();
		await closeSheet();
		await openSheet();
		await pressRow();
		await answerReads();
		await answerReads();
		expect(decisionTabs()).toEqual([['t1', 'decision-venue']]);
		expect(sheet()).toBeNull();
		await expectChipWorks();
	});

	it('opens nothing over another chat the person moved to before the read answered', async () => {
		await pressRow();
		props.threadId = 't2';
		activeThreadId.set('t2');
		await settle();
		await answerReads();
		expect(decisionTabs()).toEqual([]);
		await expectChipWorks();
	});

	it('opens when the window left phone width before the read answered', async () => {
		await pressRow();
		phone = false;
		for (const listener of widthListeners) listener({ matches: false });
		await settle();
		expect(sheet()).toBeNull();
		await answerReads();
		expect(decisionTabs()).toEqual([['t1', 'decision-venue']]);
		// Back on a phone, the chip is there and opens the sheet.
		phone = true;
		for (const listener of widthListeners) listener({ matches: true });
		await settle();
		await expectChipWorks();
	});
});
