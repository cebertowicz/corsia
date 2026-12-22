import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ArtifactLeaf from './ArtifactLeaf.svelte';
import { decisionItem, queueBody, SOURCE } from '../__tests__/fixtures/attentionQueue';
import { emptyWorkspace, newInstanceId, openTab } from '$lib/artifactTabs';
import { openDecisionTab } from '$lib/artifactAuxiliaryTabs';
import {
	closeArtifactTab, openDecisionTab as openTabForDecision, setActiveTab, threadWorkspaces,
} from '$lib/stores/artifactWorkspace';
import { tabViewState } from '$lib/stores/tabViewState';
import { connectionState } from '$lib/stores/connection';
import { token } from '$lib/stores/auth';
import type { AttentionQueue, AttentionQueueItem } from '$lib/api/attentionQueue';

const sendAnswer = vi.hoisted(() => vi.fn());
vi.mock('$lib/stores/attentionAnswer.svelte', () => ({ newMutationId: () => 'mutation-1', sendAnswer }));
vi.mock('$lib/product_events', () => ({ emitProductEvent: vi.fn() }));
// A document tab only has to stand in front of a decision tab here.
vi.mock('$lib/components/DocViewer.svelte', () => ({ default: () => {} }));
const shared = vi.hoisted(() => ({ next: null as AttentionQueue | null }));
vi.mock('$lib/stores/attentionQueueState.svelte', async () => {
	const { writable } = await import('svelte/store');
	const visibleQueue = writable<AttentionQueue>({ current: null, count: 0, items: [] });
	return {
		visibleQueue,
		stale: writable(false),
		reload: vi.fn(async () => { if (shared.next) visibleQueue.set(shared.next); }),
	};
});
const { visibleQueue } = (await import('$lib/stores/attentionQueueState.svelte')) as unknown as {
	visibleQueue: import('svelte/store').Writable<AttentionQueue>;
};

const VENUE = 'Which venue for the spring meetup?';
const DATE = 'Which date for the spring meetup?';

function row(id: string, title: string, lane = 't1'): AttentionQueueItem {
	return decisionItem({ id, title, source: { ...SOURCE, thread_id: lane } });
}
const rows = () => [row('venue', VENUE), row('date', DATE), row('other-lane', 'Which room?', 't2')];

/** Lane t1 holds a document and two decisions, the first decision in front. */
function lanes() {
	let first = openTab(emptyWorkspace(), { path: '/notes.md', title: 'notes' });
	const document = first.activeTabId!;
	first = openDecisionTab(first, { externalId: 'venue', title: VENUE }, newInstanceId);
	const venue = first.activeTabId!;
	first = openDecisionTab(first, { externalId: 'date', title: DATE }, newInstanceId);
	const date = first.activeTabId!;
	const second = openDecisionTab(emptyWorkspace(), { externalId: 'other-lane', title: 'Which room?' }, newInstanceId);
	threadWorkspaces.set({ t1: { ...first, activeTabId: venue }, t2: second });
	return { document, venue, date };
}

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let props = $state({ threadId: 't1', mode: 'expanded' as const });

const settle = async () => {
	for (let pass = 0; pass < 3; pass += 1) {
		flushSync();
		await new Promise((resolve) => setTimeout(resolve, 0));
	}
	flushSync();
};
async function show() {
	component = mount(ArtifactLeaf, { target: host, props });
	await settle();
}
function hide() {
	if (component) unmount(component);
	component = null;
}
async function front(tab: string, lane = 't1') {
	setActiveTab(lane, tab);
	await settle();
}

const heading = () => host.querySelector('h1')?.textContent;
const radio = (value: string) => host.querySelector<HTMLInputElement>(`input[type="radio"][value="${value}"]`)!;
const reply = () => host.querySelector<HTMLTextAreaElement>('textarea.other');
const answerButton = () => [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Answer')!;
const chosen = () => host.querySelectorAll('input:checked').length;

/** Picks the free-text option and types into it. */
async function writeReply(text: string) {
	radio('other').click();
	await settle();
	reply()!.value = text;
	reply()!.dispatchEvent(new Event('input', { bubbles: true }));
	await settle();
}
function expectReply(text: string) {
	expect(radio('other').checked).toBe(true);
	expect(reply()?.value).toBe(text);
}

beforeEach(() => {
	localStorage.clear();
	host = document.createElement('div');
	document.body.appendChild(host);
	connectionState.set('connected');
	token.set('test-session');
	props.threadId = 't1';
	shared.next = null;
	visibleQueue.set(queueBody(rows()[0], 3, rows()));
	sendAnswer.mockReset();
	sendAnswer.mockResolvedValue({ status: 'ok' });
	vi.stubGlobal('fetch', vi.fn(async (url: string) => ({
		ok: true, status: 200,
		json: async () => (shared.next ?? get(visibleQueue)).items.find((item) => item.external_id === decodeURIComponent(url.split('/').pop()!)) ?? null,
		headers: { get: () => null },
	})));
});

afterEach(() => {
	hide();
	for (const [lane, ws] of Object.entries(get(threadWorkspaces))) {
		for (const tab of ws.tabs) closeArtifactTab(lane, tab.instanceId);
	}
	threadWorkspaces.set({});
	host.remove();
	vi.unstubAllGlobals();
});

describe('each decision tab shows its own decision', () => {
	it('follows the tab when the person moves between two decision tabs', async () => {
		const { venue, date } = lanes();
		await show();
		expect(heading()).toBe(VENUE);
		await front(date);
		expect(heading()).toBe(DATE);
		await front(venue);
		expect(heading()).toBe(VENUE);
	});

	it('answers the decision in front, and leaves no receipt on the other', async () => {
		const { venue, date } = lanes();
		await show();
		await front(date);
		radio('B').click();
		await settle();
		shared.next = queueBody(rows()[0], 2, [rows()[0], rows()[2]]);
		answerButton().click();
		await settle();
		expect(sendAnswer.mock.calls[0][0].id).toBe('date');
		expect(host.textContent).toContain('Answered: Reuse the identity.');

		await front(venue);
		expect(heading()).toBe(VENUE);
		expect(host.textContent).not.toContain('Answered');
		expect(chosen()).toBe(0);
	});

	it('follows the chat when two chats each have a decision tab in front', async () => {
		lanes();
		await show();
		props.threadId = 't2';
		await settle();
		expect(heading()).toBe('Which room?');
		expect(chosen()).toBe(0);
	});
});

describe('an unsent answer stays with its tab', () => {
	it('outlasts another decision tab in front, and never shows on it', async () => {
		const { venue, date } = lanes();
		await show();
		await writeReply('The library annexe');
		await front(date);
		expect(chosen()).toBe(0);
		expect(reply()).toBeNull();
		await front(venue);
		expectReply('The library annexe');
	});

	it('outlasts a document tab in front', async () => {
		const { document: notes, venue } = lanes();
		await show();
		await writeReply('The library annexe');
		await front(notes);
		expect(heading()).toBeUndefined();
		await front(venue);
		expectReply('The library annexe');
	});

	it('outlasts the pane going away, as ‘< Chat’ takes it', async () => {
		lanes();
		await show();
		await writeReply('The library annexe');
		hide();
		await show();
		expectReply('The library annexe');
	});

	it('outlasts another chat and back', async () => {
		lanes();
		await show();
		await writeReply('The library annexe');
		props.threadId = 't2';
		await settle();
		expect(chosen()).toBe(0);
		props.threadId = 't1';
		await settle();
		expectReply('The library annexe');
	});

	it('goes when the tab closes', async () => {
		const { venue } = lanes();
		await show();
		await writeReply('The library annexe');
		closeArtifactTab('t1', venue);
		await settle();
		expect(tabViewState('t1', venue)).toBeNull();
		openTabForDecision('t1', { externalId: 'venue', title: VENUE });
		await settle();
		expect(heading()).toBe(VENUE);
		expect(chosen()).toBe(0);
		expect(reply()).toBeNull();
	});

	it('goes when the answer lands, even after the person moved to another tab', async () => {
		const { venue, date } = lanes();
		let land!: (outcome: { status: 'ok' }) => void;
		sendAnswer.mockReturnValue(new Promise((resolve) => { land = resolve; }));
		await show();
		await writeReply('The library annexe');
		answerButton().click();
		await settle();
		await front(date);
		expect(tabViewState('t1', venue)?.decisionDraft?.other).toBe('The library annexe');
		land({ status: 'ok' });
		await settle();
		expect(tabViewState('t1', venue)).toBeNull();
		expect(chosen()).toBe(0);
	});

	it('does not hold back the news that the decision was settled meanwhile', async () => {
		const { venue, date } = lanes();
		await show();
		await writeReply('The library annexe');
		await front(date);
		shared.next = queueBody(rows()[1], 2, rows().slice(1));
		await front(venue);
		expect(host.textContent).toContain('This decision no longer needs you.');
	});
});
