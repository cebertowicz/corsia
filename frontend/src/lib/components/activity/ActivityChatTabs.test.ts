import { flushSync, mount, tick, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ActivityQueueItem } from '$lib/api/activityQueue';
import { activityDocument, activityItem, activityQueueBody, activitySource } from '$lib/__tests__/fixtures/attentionQueue';

const { mobile } = vi.hoisted(() => ({
	mobile: { store: null as null | import('svelte/store').Writable<boolean> },
}));

vi.mock('$lib/ws', () => ({ on: () => () => {} }));
vi.mock('$lib/stores/viewport', async (original) => {
	const { writable: w } = await import('svelte/store');
	mobile.store = w(false);
	return { ...(await original<typeof import('$lib/stores/viewport')>()), isMobile: mobile.store };
});
vi.mock('$lib/product_events', () => ({ emitProductEvent: vi.fn() }));

import ActivityView from './ActivityView.svelte';
import { activityPhoneItem } from '$lib/stores/activityPhoneItem';
import { applyTabLoadSignal, openArtifactTab, setActiveTab, threadWorkspaces } from '$lib/stores/artifactWorkspace';
import { token } from '$lib/stores/auth';
import { connectionState } from '$lib/stores/connection';
import { threads } from '$lib/stores/threads';
import { uiScope } from '$lib/stores/uiScope';

/** The chat every document row here came from. */
const CHAT = 'thread-plans';

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let served: ActivityQueueItem[] = [];
let notes: ActivityQueueItem[] = [];
let revisionReads: string[] = [];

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

const rows = () => [...host.querySelectorAll<HTMLButtonElement>('[data-activity-row]')];
const pane = () => host.querySelector<HTMLElement>('.pane-col')!;
const tabs = (thread = CHAT) => get(threadWorkspaces)[thread]?.tabs ?? [];
const artifacts = (thread = CHAT) => tabs(thread).map((tab) => tab.artifactId);
const inFront = (thread = CHAT) => tabs(thread).find((tab) => tab.instanceId === get(threadWorkspaces)[thread]?.activeTabId);

async function render() {
	component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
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
