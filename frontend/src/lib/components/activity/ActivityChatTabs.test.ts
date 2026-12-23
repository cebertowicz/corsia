import { flushSync, mount, tick, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ActivityQueueItem } from '$lib/api/activityQueue';
import { activityDocument, activityItem, activityQueueBody, activitySource } from '$lib/__tests__/fixtures/attentionQueue';

const { mobile } = vi.hoisted(() => ({
	mobile: { store: null as null | import('svelte/store').Writable<boolean> },
}));

vi.mock('$lib/ws', () => ({
	on: () => () => {}, subscribeThread: vi.fn(), unsubscribeThread: vi.fn(), sendMessage: vi.fn(), stopTurn: vi.fn(),
}));
vi.mock('$lib/stores/viewport', async (original) => {
	const { writable: w } = await import('svelte/store');
	mobile.store = w(false);
	return { ...(await original<typeof import('$lib/stores/viewport')>()), isMobile: mobile.store };
});
vi.mock('$lib/product_events', () => ({ emitProductEvent: vi.fn() }));

import ActivityView from './ActivityView.svelte';
import { activityPhoneItem } from '$lib/stores/activityPhoneItem';
import {
	applyTabLoadSignal, openArtifactTab, openSubagentConversationTab, setActiveTab, threadWorkspaces,
} from '$lib/stores/artifactWorkspace';
import { token } from '$lib/stores/auth';
import { connectionState } from '$lib/stores/connection';
import { threads } from '$lib/stores/threads';
import { uiScope } from '$lib/stores/uiScope';
import { emit } from '$lib/ws/events';

/** The chat every document row here came from. */
const CHAT = 'thread-plans';

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let served: ActivityQueueItem[] = [];
let notes: ActivityQueueItem[] = [];
let revisionReads: string[] = [];
/** Documents an agent has asked the person to review. */
let asked: string[] = [];

function respond(status: number, body: unknown): Response {
	return { ok: status < 400, status, json: async () => body } as Response;
}

async function settle() {
	for (let i = 0; i < 8; i += 1) {
		await Promise.resolve();
		await tick();
	}
	flushSync();
}

const NO_FEEDBACK = { comments: 0, suggestions: 0, edits: 0 };

function reviewRead(id: string) {
	const raised = asked.includes(id);
	return {
		ask_raised: raised, hold_ids: raised ? [`hold-${id}`] : [], ask_reason: raised ? `Is ${id} right?` : null, ask_raised_at: null,
		asker: raised ? { id: 'agent', name: 'Structured Plans' } : null, other_askers: [], other_asks: [], other_request_count: 0,
		round_feedback_count: 0, round_feedback_counts: NO_FEEDBACK,
	};
}

/** A review of one of the chat's documents, waiting in Your tasks. */
function review(id: string, unread = 0): ActivityQueueItem {
	return activityItem({
		key: `review:${id}`, kind: 'review', title: `Review ${id}`, source: activitySource('Structured Plans', CHAT),
		open: { artifact_id: id }, detail: { artifact_id: id, unread_replies: unread },
	});
}

const ask = () => pane().querySelector('.review-bar')?.textContent ?? '';
const rows = () => [...host.querySelectorAll<HTMLButtonElement>('[data-activity-row]')];
const pane = () => host.querySelector<HTMLElement>('.pane-col')!;
const tabs = (thread = CHAT) => get(threadWorkspaces)[thread]?.tabs ?? [];
const artifacts = (thread = CHAT) => tabs(thread).map((tab) => tab.artifactId);
const inFront = (thread = CHAT) => tabs(thread).find((tab) => tab.instanceId === get(threadWorkspaces)[thread]?.activeTabId);

async function render(props: { projectId?: string | null; onOpenLightbox?: (url: string) => void } = {}) {
	component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn(), ...props } });
	await settle();
}

async function openNotification(at: number) {
	host.querySelector<HTMLButtonElement>('[role="tab"][data-tab="notifications"]')!.click();
	await settle();
	rows()[at].click();
	await settle();
}

/** A document the person already has open in the chat. */
function openInChat(id: string): string {
	openArtifactTab(CHAT, { artifactId: id, path: `/docs/${id}.md`, title: `${id}.md` });
	return inFront()!.instanceId;
}

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	served = [];
	notes = [activityDocument('plan-pane', {}, 1), activityDocument('tabs', {}, 30)];
	revisionReads = [];
	asked = [];
	mobile.store!.set(false);
	connectionState.set('connected');
	token.set('signed-in');
	activityPhoneItem.set(null);
	threadWorkspaces.set({});
	threads.set([{ id: CHAT, project_id: 'project-1' }] as never);
	uiScope.set({ id: 'project-1', name: 'Project 1', color: '#000' });
	vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
		const url = String(input);
		if (url.includes('/api/attention/queue')) return respond(200, activityQueueBody(served, notes));
		const artifact = url.match(/\/api\/artifacts\/(art-[^/?]+)(?:\?|$)/);
		if (artifact) return respond(200, { artifact: { id: artifact[1], title: `${artifact[1]}.md`, path: `/docs/${artifact[1]}.md` } });
		const review = url.match(/\/api\/attention\/(art-[^/?]+)\/(review|clear)/);
		if (review?.[2] === 'clear') {
			asked = asked.filter((id) => id !== review[1]);
			return respond(200, { review: { verdict: 'approved', note: null, feedback_counts: NO_FEEDBACK } });
		}
		if (review) return respond(200, reviewRead(review[1]));
		if (url.includes('/api/files/content')) {
			const path = new URL(url, 'http://localhost').searchParams.get('path')!;
			const id = path.replace(/^\/docs\/|\.md$/g, '');
			return respond(200, { text: `Text of ${id}`, size: 1, mtime: 1, revision: 'r0', writable: true, freshness: null, artifact: { id, title: `${id}.md`, path } });
		}
		if (url.includes('/messages?')) {
			return respond(200, { has_more: false, messages: [{
				id: 'm1', thread_id: 'agent-1', role: 'user', content: 'See this', created_at: '2026-11-24T04:00:00Z',
				metadata: { attachments: [{ file_id: 'f1', filename: 'shot.png', url: '/api/uploads/f1', mime_type: 'image/png', is_image: true }] },
			}] });
		}
		if (url.includes('/api/files/revision')) {
			const path = new URL(url, 'http://localhost').searchParams.get('path')!;
			revisionReads.push(path);
			return respond(200, { exists: true, path, revision: 'changed-outside', size: 1, writable: true, artifact_id: null });
		}
		return respond(404, {});
	}));
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	threads.set([]);
	token.set(null);
	uiScope.set(null);
	vi.unstubAllGlobals();
});

describe('Activity opens a document where its chat keeps it', () => {
	it('opens the document as a tab of the chat it came from, beside the tabs already there', async () => {
		openInChat('art-mine');
		await render();
		await openNotification(0);
		expect(artifacts()).toEqual(['art-mine', 'art-plan-pane']);
		expect(inFront()?.artifactId).toBe('art-plan-pane');
		expect(Object.keys(get(threadWorkspaces))).toEqual([CHAT]);
	});

	it('uses the chat’s own tab when the document is already open there', async () => {
		const mine = openInChat('art-plan-pane');
		openInChat('art-mine');
		await render();
		await openNotification(0);
		expect(tabs()).toHaveLength(2);
		expect(inFront()?.instanceId).toBe(mine);
	});

	it('closes none of the chat’s tabs when the person moves on or leaves Activity', async () => {
		openInChat('art-mine');
		await render();
		await openNotification(0);
		rows()[1].click();
		await settle();
		expect(artifacts()).toEqual(['art-mine', 'art-plan-pane', 'art-tabs']);
		unmount(component!);
		component = null;
		await settle();
		expect(artifacts()).toEqual(['art-mine', 'art-plan-pane', 'art-tabs']);
	});

	it('shows the item’s bar only while the item’s own document is in front', async () => {
		const mine = openInChat('art-mine');
		await render();
		await openNotification(0);
		expect(pane().querySelector('.doc-bar')).not.toBeNull();
		setActiveTab(CHAT, mine);
		await settle();
		expect(pane().querySelector('.doc-bar')).toBeNull();
		// Pressing the open row again brings its document back.
		rows()[0].click();
		await settle();
		expect(inFront()?.artifactId).toBe('art-plan-pane');
		expect(pane().querySelector('.doc-bar')).not.toBeNull();
	});

	it('says where the person is in the replies only on the review it opened', async () => {
		asked = ['art-review', 'art-mine'];
		served = [review('art-review', 3)];
		const mine = openInChat('art-mine');
		await render();
		await vi.waitFor(() => expect(ask()).toContain('Is art-review right?'));
		expect(ask()).toContain('of 3 replies');
		setActiveTab(CHAT, mine);
		await vi.waitFor(() => expect(ask()).toContain('Is art-mine right?'));
		expect(ask()).not.toContain('replies');
	});

	it('stays on the open item when another of the chat’s documents is approved', async () => {
		asked = ['art-review', 'art-mine'];
		const next = activityItem({ key: 'task:next', kind: 'task', title: 'Next task' });
		served = [review('art-review'), next];
		const mine = openInChat('art-mine');
		await render();
		await vi.waitFor(() => expect(ask()).toContain('Is art-review right?'));
		// The open item has left the list, and stays on screen until the person moves on.
		served = [next];
		emit('plans_changed', {});
		await settle();
		setActiveTab(CHAT, mine);
		await vi.waitFor(() => expect(ask()).toContain('Is art-mine right?'));
		[...pane().querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Approve')!.click();
		await vi.waitFor(() => expect(asked).toEqual(['art-review']));
		await settle();
		expect(pane().textContent).not.toContain('Next task');
		expect(inFront()?.instanceId).toBe(mine);
	});

	it('opens an attachment pressed in one of the chat’s agent tabs', async () => {
		const onOpenLightbox = vi.fn();
		await render({ onOpenLightbox });
		await openNotification(0);
		openSubagentConversationTab(CHAT, { threadId: 'agent-1', title: 'Agent' });
		await vi.waitFor(() => expect(pane().querySelector('.bubble-img-link')).not.toBeNull());
		pane().querySelector<HTMLElement>('.bubble-img-link')!.click();
		expect(onOpenLightbox).toHaveBeenCalledWith(expect.stringContaining('/api/uploads/f1'));
	});

	it('marks a project chat’s changed file from the workspace’s Activity', async () => {
		uiScope.set(null);
		const mine = openInChat('art-mine');
		applyTabLoadSignal(CHAT, { instanceId: mine, status: 'ready', revision: 'r0', artifactId: 'art-mine', writable: true });
		await render({ projectId: null });
		await openNotification(0);
		await vi.waitFor(() => expect(tabs().find((tab) => tab.instanceId === mine)?.latestRevision).toBe('changed-outside'));
	});

	it('marks a tab whose file changed outside while the person was elsewhere', async () => {
		const mine = openInChat('art-mine');
		applyTabLoadSignal(CHAT, { instanceId: mine, status: 'ready', revision: 'r0', artifactId: 'art-mine', writable: true });
		await render();
		await openNotification(0);
		await vi.waitFor(() => expect(revisionReads).toContain('/docs/art-mine.md'));
		await settle();
		expect(tabs().find((tab) => tab.instanceId === mine)?.latestRevision).toBe('changed-outside');
	});
});

describe('Activity on a phone, over the chat’s tabs', () => {
	beforeEach(() => mobile.store!.set(true));

	it('adds no tab to a chat until the item is on screen', async () => {
		await render();
		host.querySelector<HTMLButtonElement>('[role="tab"][data-tab="notifications"]')!.click();
		await settle();
		expect(tabs()).toEqual([]);
		rows()[0].click();
		await settle();
		expect(artifacts()).toEqual(['art-plan-pane']);
	});

	it('names the tab in front in the header', async () => {
		const mine = openInChat('art-mine');
		await render();
		await openNotification(0);
		expect(get(activityPhoneItem)?.artifact?.title).toBe('art-plan-pane.md');
		expect(get(activityPhoneItem)?.artifact?.tabCount).toBe(2);
		setActiveTab(CHAT, mine);
		await settle();
		expect(get(activityPhoneItem)?.artifact?.title).toBe('art-mine.md');
	});

	it('does not land on the replies again when the person goes back to the list and returns', async () => {
		await render();
		await openNotification(0);
		const opened = inFront()!;
		get(activityPhoneItem)!.onBack();
		await settle();
		const reads = vi.mocked(fetch).mock.calls.filter(([url]) => String(url).includes('/api/artifacts/art-plan-pane')).length;
		rows()[0].click();
		await settle();
		expect(inFront()?.instanceId).toBe(opened.instanceId);
		expect(vi.mocked(fetch).mock.calls.filter(([url]) => String(url).includes('/api/artifacts/art-plan-pane'))).toHaveLength(reads);
	});

	it('names no other tab over an item whose document can’t be opened', async () => {
		openInChat('art-mine');
		served = [activityItem({
			key: 'review:gone', kind: 'review', source: activitySource('Structured Plans', CHAT), open: { artifact_id: 'gone' },
		})];
		await render();
		rows()[0].click();
		await settle();
		expect(get(activityPhoneItem)).not.toBeNull();
		expect(get(activityPhoneItem)?.artifact).toBeUndefined();
	});
});
