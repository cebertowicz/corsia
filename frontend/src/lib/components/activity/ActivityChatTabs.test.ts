import { flushSync, mount, tick, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ActivityQueueItem } from '$lib/api/activityQueue';
import type { OpenLightbox } from '$lib/lightbox';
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
// Every document here opens as its saved file, which is all these tests need.
vi.mock('$lib/stores/liveDocuments', async (original) => ({
	...(await original<typeof import('$lib/stores/liveDocuments')>()), openLiveDocument: vi.fn(async () => null),
}));

import ActivityView from './ActivityView.svelte';
import ActivityScopeHost from './ActivityScopeHost.test.svelte';
import { startArtifactRevisionWatch } from '$lib/artifactRevisionWatch';
import { activityPhoneItem } from '$lib/stores/activityPhoneItem';
import {
	applyTabLoadSignal, openArtifactTab, openBrowserPane, openSubagentConversationTab, setActiveSurface, setActiveTab,
	setLeafVisible, threadWorkspaces,
} from '$lib/stores/artifactWorkspace';
import { existingDraft, setDraftText } from '$lib/stores/docSaveQueue';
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
/** Documents with an answer the person hasn't read, so the viewer draws its "1 new" control. */
let unread: string[] = [];
let refuseSaves = false;
/** A save waits for this before it answers. */
let holdSaves: Promise<void> | null = null;
const instant = Element.prototype.animate;

function respond(status: number, body: unknown): Response {
	return { ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) } as Response;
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

async function render(props: { projectId?: string | null; onOpenLightbox?: OpenLightbox } = {}) {
	component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn(), ...props } });
	await settle();
}

/** Holds every animation, so what the pane before this one drew stays until `finish`, as it does for a moment in a browser. */
function holdAnimations(): { finish: () => Promise<void> } {
	const held = new Set<(event: Event) => void>();
	document.documentElement.style.setProperty('--dur-standard', '220ms');
	Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
	Range.prototype.getBoundingClientRect = () => new DOMRect();
	Element.prototype.animate = function animate() {
		let finish: ((event: Event) => void) | null = null;
		const animation = { ...instant.call(this, null), cancel() { if (finish) held.delete(finish); } };
		Object.defineProperty(animation, 'onfinish', {
			set(callback: ((event: Event) => void) | null) {
				if (finish) held.delete(finish);
				finish = callback;
				if (callback) held.add(callback);
			},
		});
		return animation as unknown as Animation;
	};
	return { finish: async () => {
		// Svelte starts the visible part of a transition when its delay finishes, so one round can leave another.
		for (let round = 0; held.size && round < 10; round += 1) {
			const due = [...held];
			held.clear();
			for (const callback of due) callback(new Event('finish'));
			await settle();
		}
	} };
}

async function openNotification(at: number) {
	host.querySelector<HTMLButtonElement>('[role="tab"][data-tab="notifications"]')!.click();
	await settle();
	rows()[at].click();
	await settle();
}

/** The person leaves Activity. */
function leave() {
	unmount(component!);
	component = null;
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
	unread = [];
	refuseSaves = false;
	holdSaves = null;
	mobile.store!.set(false);
	connectionState.set('connected');
	token.set('signed-in');
	activityPhoneItem.set(null);
	threadWorkspaces.set({});
	threads.set([{ id: CHAT, project_id: 'project-1' }] as never);
	uiScope.set({ id: 'project-1', name: 'Project 1', color: '#000' });
	vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
		const url = String(input);
		if (url.includes('/api/files/content') && init?.method === 'PUT') {
			await holdSaves;
			return refuseSaves ? respond(500, { detail: 'No.' }) : respond(200, { ok: true, revision: 'r1' });
		}
		if (url.includes('/api/attention/queue')) return respond(200, activityQueueBody(served, notes));
		const artifact = url.match(/\/api\/artifacts\/(art-[^/?]+)(?:\?|$)/);
		if (artifact) return respond(200, { artifact: { id: artifact[1], title: `${artifact[1]}.md`, path: `/docs/${artifact[1]}.md` } });
		const review = url.match(/\/api\/attention\/(art-[^/?]+)\/(review|clear)/);
		if (review?.[2] === 'clear') {
			asked = asked.filter((id) => id !== review[1]);
			return respond(200, { review: { verdict: 'approved', note: null, feedback_counts: NO_FEEDBACK } });
		}
		if (review) return respond(200, reviewRead(review[1]));
		const comments = url.match(/\/api\/artifacts\/(art-[^/?]+)\/comments/);
		if (comments && unread.includes(comments[1])) {
			const at = '2026-11-24T04:00:00Z', id = `${comments[1]}-root`;
			return respond(200, { feedback: { open_count: 1, owner_label: null, undelivered_batches: [] }, comments: [{
				id, artifact_id: comments[1], parent_id: null, author: 'you', author_kind: 'user', body: 'Why?', anchor_text: 'Text',
				from_off: 0, to_off: 4, created_at: at, review: false, resolved: false, new_reply_ids: [`${id}-reply`],
				replies: [{ id: `${id}-reply`, author: 'Structured Plans', author_kind: 'agent', body: 'Because.', created_at: at }],
			}] });
		}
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
	Element.prototype.animate = instant;
	document.documentElement.style.removeProperty('--dur-standard');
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

	it('closes what the person opened when they move on or leave, and leaves the chat as it was', async () => {
		const mine = openInChat('art-mine');
		openInChat('art-other');
		setActiveTab(CHAT, mine);
		setLeafVisible(CHAT, false);
		setActiveSurface(CHAT, 'chat');
		const before = get(threadWorkspaces)[CHAT];
		await render();
		await openNotification(0);
		openArtifactTab(CHAT, { artifactId: 'art-linked', path: '/docs/art-linked.md', title: 'art-linked.md' });
		await settle();
		expect(artifacts()).toEqual(['art-mine', 'art-other', 'art-plan-pane', 'art-linked']);
		rows()[1].click();
		await vi.waitFor(() => expect(artifacts()).toEqual(['art-mine', 'art-other', 'art-tabs']));
		expect(inFront()?.artifactId).toBe('art-tabs');
		leave();
		await vi.waitFor(() => expect(artifacts()).toEqual(['art-mine', 'art-other']));
		expect(get(threadWorkspaces)[CHAT]).toMatchObject({
			activeTabId: before.activeTabId, visible: false, activeSurface: 'chat',
		});
		expect(get(threadWorkspaces)[CHAT].visit).toBeUndefined();
	});

	it('keeps a document the chat already had open, and puts the chat’s front tab back', async () => {
		openInChat('art-plan-pane');
		const mine = openInChat('art-mine');
		await render();
		await openNotification(0);
		expect(inFront()?.artifactId).toBe('art-plan-pane');
		leave();
		await settle();
		expect(artifacts()).toEqual(['art-plan-pane', 'art-mine']);
		expect(inFront()?.instanceId).toBe(mine);
	});

	it('never loads the chat’s own document as the item’s pane finishes leaving', async () => {
		const reads = () => vi.mocked(fetch).mock.calls.map(([url]) => String(url)).filter((url) => url.includes('art-mine'));
		threads.set([{ id: CHAT, project_id: 'project-1' }, { id: 'thread-2', project_id: 'project-1' }] as never);
		unread = ['art-first'];
		served = [review('art-first'), { ...review('art-second'), source: activitySource('Governance', 'thread-2') }];
		openInChat('art-mine');
		const leaving = holdAnimations();
		await render();
		await vi.waitFor(() => expect(pane().querySelector('[data-doc-jump]')).not.toBeNull());
		rows()[1].click();
		await vi.waitFor(() => expect(inFront('thread-2')?.artifactId).toBe('art-second'));
		await vi.waitFor(() => expect(artifacts()).toEqual(['art-mine']));
		expect(pane().querySelector('[data-doc-jump]'), 'the pane before it is still leaving').not.toBeNull();
		await leaving.finish();
		expect(pane().querySelector('[data-doc-jump]')).toBeNull();
		expect(reads().filter((url) => !url.includes('/revision'))).toEqual([]);
	});

	it('keeps a tab an agent opened meanwhile, in front when it took the view', async () => {
		openInChat('art-mine');
		await render();
		await openNotification(0);
		openBrowserPane(CHAT, true);
		await settle();
		leave();
		await vi.waitFor(() => expect(artifacts()).toEqual(['art-mine', null]));
		expect(inFront()?.kind).toBe('browser');
	});

	it('shows one tab when the next item is the same document, and closes it on leaving', async () => {
		served = [review('art-first'), { ...review('art-first'), key: 'review:again', title: 'Again' }];
		await render();
		await vi.waitFor(() => expect(inFront()?.artifactId).toBe('art-first'));
		const visit = inFront()!.visitId;
		rows()[1].click();
		await vi.waitFor(() => {
			expect(artifacts()).toEqual(['art-first']);
			expect(inFront()?.visitId).not.toBe(visit);
		});
		await settle();
		expect(artifacts()).toEqual(['art-first']);
		leave();
		await vi.waitFor(() => expect(tabs()).toEqual([]));
	});

	it('keeps the tab in its chat, behind the chat’s own, when its text can’t be saved', async () => {
		openInChat('art-mine');
		await render();
		await openNotification(0);
		const opened = inFront()!;
		refuseSaves = true;
		await vi.waitFor(() => expect(existingDraft({ instanceId: opened.instanceId })).toBeTruthy());
		setDraftText({ instanceId: opened.instanceId }, 'Words typed here');
		leave();
		const kept = () => tabs().find((tab) => tab.instanceId === opened.instanceId);
		await vi.waitFor(() => expect(kept()).toMatchObject({ visitId: undefined }));
		expect(artifacts()).toEqual(['art-mine', 'art-plan-pane']);
		expect(inFront()?.artifactId).toBe('art-mine');
		expect(existingDraft({ instanceId: opened.instanceId })?.editText).toBe('Words typed here');
	});

	it('keeps a tab the person opens in the chat while its save is still running', async () => {
		await render();
		await openNotification(0);
		const opened = inFront()!;
		await vi.waitFor(() => expect(existingDraft({ instanceId: opened.instanceId })).toBeTruthy());
		let release = () => {};
		holdSaves = new Promise<void>((resolve) => { release = resolve; });
		setDraftText({ instanceId: opened.instanceId }, 'Words typed here');
		leave();
		openInChat('art-plan-pane');
		release();
		await settle();
		await settle();
		expect(artifacts()).toEqual(['art-plan-pane']);
		expect(inFront()?.instanceId).toBe(opened.instanceId);
	});

	it('saves the chat as it was for a restart while an item is open', async () => {
		const mine = openInChat('art-mine');
		await render();
		await openNotification(0);
		const saved = JSON.parse(localStorage.getItem('corsia:artifactWorkspace:v1')!).threads[CHAT];
		expect(saved.tabs.map((tab: { artifactId: string }) => tab.artifactId)).toEqual(['art-mine']);
		expect(saved.activeTabId).toBe(mine);
		expect(saved.visit).toBeUndefined();
	});

	it('sends the comments waiting on the item’s document when the person moves on or leaves Activity', async () => {
		const sends = () => vi.mocked(fetch).mock.calls
			.filter(([url]) => String(url).includes('/api/doc-feedback/send'))
			.map(([, init]) => JSON.parse(String(init?.body)).artifact_id);
		openInChat('art-mine');
		await render();
		await openNotification(0);
		expect(sends()).toEqual([]);
		rows()[1].click();
		await vi.waitFor(() => expect(sends()).toEqual(['art-plan-pane']));
		await vi.waitFor(() => expect(inFront()?.artifactId).toBe('art-tabs'));
		unmount(component!);
		component = null;
		await vi.waitFor(() => expect(sends()).toEqual(['art-plan-pane', 'art-tabs']));
		await settle();
		expect(sends(), 'the chat’s other document is the chat’s to send').toHaveLength(2);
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
		expect(onOpenLightbox).toHaveBeenCalledWith({ url: expect.stringContaining('/api/uploads/f1'), kind: 'image' });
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

	it('keeps checking the chat’s files when the document before this one finishes leaving', async () => {
		uiScope.set(null);
		unread = ['art-first'];
		served = [review('art-first'), review('art-second')];
		const mine = openInChat('art-mine');
		const leaving = holdAnimations();
		const stop = startArtifactRevisionWatch();
		try {
			await render({ projectId: null });
			await vi.waitFor(() => expect(pane().querySelector('[data-doc-jump]')).not.toBeNull());
			rows()[1].click();
			await vi.waitFor(() => expect(inFront()?.artifactId).toBe('art-second'));
			await settle();
			expect(pane().querySelector('[data-doc-jump]')).not.toBeNull();
			await leaving.finish();
			expect(pane().querySelector('[data-doc-jump]')).toBeNull();
			applyTabLoadSignal(CHAT, { instanceId: mine, status: 'ready', revision: 'r0', artifactId: 'art-mine', writable: true });
			emit('artifacts_changed', { artifact_id: 'art-mine' });
			await vi.waitFor(() => expect(tabs().find((tab) => tab.instanceId === mine)?.latestRevision).toBe('changed-outside'));
		} finally {
			stop();
		}
	});
});

/** An item from another chat than `CHAT`. */
const elsewhere = (id: string, chat = `thread-${id}`) => ({ ...review(id), source: activitySource('Structured Plans', chat) });

/** Types in the item now open, whose saves are refused, then opens the next one. Returns the tab that couldn't save. */
async function moveOnUnsaved(next: number): Promise<string> {
	const { instanceId } = inFront()!;
	refuseSaves = true;
	await vi.waitFor(() => expect(existingDraft({ instanceId })).toBeTruthy());
	setDraftText({ instanceId }, 'Words typed here');
	rows()[next].click();
	await settle();
	await vi.waitFor(() => expect(existingDraft({ instanceId })?.status).toBe('error'));
	await settle();
	return instanceId;
}

describe('a review that closes with another of its chat’s documents open', () => {
	/** The next project's one item, waiting once the person switches to it. */
	const waiting = () => activityItem({ key: 'task:elsewhere', kind: 'task', title: 'Waiting elsewhere' });
	const titles = () => rows().map((row) => row.querySelector('strong')?.textContent);
	let view: { switchProject: (next: string | null) => void };
	let mine: string;

	async function openReview() {
		notes = [];
		served = [review('art-review')];
		asked = ['art-review'];
		mine = openInChat('art-mine');
		component = view = mount(ActivityScopeHost, { target: host });
		await vi.waitFor(() => expect(pane().querySelector('.cm-content')?.textContent).toContain('Text of art-review'));
		await vi.waitFor(() => expect(ask()).toContain('Is art-review right?'));
	}

	async function switchToWaiting() {
		served = [waiting()];
		view.switchProject('project-2');
		await vi.waitFor(() => expect(titles()).toEqual(['Waiting elsewhere']));
		await vi.waitFor(() => expect(pane().getAttribute('aria-label')).toBe('Waiting elsewhere'));
	}

	it('shows the next project’s items when the person switches with the review open', async () => {
		await openReview();
		await switchToWaiting();
		expect(pane().querySelector('.cm-content')).toBeNull();
		expect(inFront()?.instanceId, 'the chat is as it was').toBe(mine);
		expect(artifacts()).toEqual(['art-mine']);
	});

	it('keeps showing what waits after the last review is approved', async () => {
		await openReview();
		served = [];
		[...pane().querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Approve')!.click();
		await vi.waitFor(() => expect(pane().getAttribute('aria-label')).toBe('Nothing open'));
		await vi.waitFor(() => expect(artifacts()).toEqual(['art-mine']));
		expect(pane().querySelector('.cm-content')).toBeNull();
		await switchToWaiting();
	});
});

describe('a document whose save failed as the person moved on', () => {
	const strip = () => [...pane().querySelectorAll<HTMLElement>('.strip .tab')];
	// A tab draws its name more than once, to cut it in the middle.
	const nameOf = (tab: HTMLElement) => /art-\w+\.md/.exec(tab.textContent ?? '')?.[0];
	const names = () => strip().map(nameOf);
	const selected = () => strip().filter((tab) => tab.getAttribute('aria-selected') === 'true').map(nameOf);
	const tabOfPane = (name: string) => strip().find((tab) => tab.textContent?.includes(name))!;
	const puts = () => vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === 'PUT').length;

	beforeEach(() => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		served = [review('art-first'), elsewhere('art-next'), elsewhere('art-third')];
	});
	afterEach(() => vi.mocked(console.error).mockRestore());

	it('is listed beside the next item, which stays in front', async () => {
		await render();
		await moveOnUnsaved(1);
		expect(names()).toEqual(['art-first.md', 'art-next.md']);
		expect(selected()).toEqual(['art-next.md']);
		expect(artifacts('thread-art-next')).toEqual(['art-next']);
	});

	it('opens there with its text, and closing it returns to the item', async () => {
		await render();
		const instanceId = await moveOnUnsaved(1);
		tabOfPane('art-first').click();
		await settle();
		expect(selected()).toEqual(['art-first.md']);
		await vi.waitFor(() => expect(pane().querySelector('.cm-content')?.textContent).toContain('Words typed here'));
		refuseSaves = false;
		pane().querySelector<HTMLButtonElement>('[aria-label="Close art-first.md"]')!.click();
		await vi.waitFor(() => expect(existingDraft({ instanceId })).toBeUndefined());
		await settle();
		expect(names()).toEqual(['art-next.md']);
		expect(selected()).toEqual(['art-next.md']);
	});

	it('gives its own chat its view back when the person picked it here and moved on', async () => {
		openInChat('art-mine');
		await render();
		await moveOnUnsaved(1);
		tabOfPane('art-first').click();
		await settle();
		leave();
		await settle();
		expect(artifacts()).toEqual(['art-mine', 'art-first']);
		expect(inFront()?.artifactId).toBe('art-mine');
		expect(get(threadWorkspaces)[CHAT].visit).toBeUndefined();
	});

	it('tries its save again when another item opens, and stays listed while that fails', async () => {
		await render();
		await moveOnUnsaved(1);
		const before = puts();
		rows()[2].click();
		await settle();
		await vi.waitFor(() => expect(puts()).toBe(before + 1));
		await settle();
		expect(names()).toEqual(['art-first.md', 'art-third.md']);
	});

	it('leaves the list once it is saved', async () => {
		await render();
		const instanceId = await moveOnUnsaved(1);
		refuseSaves = false;
		rows()[2].click();
		await vi.waitFor(() => expect(existingDraft({ instanceId })?.savedText).toBe('Words typed here'));
		await settle();
		expect(names()).toEqual(['art-third.md']);
	});

	it('is listed too when the chat already had it open', async () => {
		openInChat('art-first');
		await render();
		await moveOnUnsaved(1);
		expect(names()).toEqual(['art-first.md', 'art-next.md']);
	});

	it('is listed once when the next item is from the same chat', async () => {
		served = [review('art-first'), review('art-next')];
		await render();
		await moveOnUnsaved(1);
		expect(names().sort()).toEqual(['art-first.md', 'art-next.md']);
		expect(selected()).toEqual(['art-next.md']);
	});

	it('is the item’s own again when the person returns to it, and its comments wait until they leave', async () => {
		await render();
		const instanceId = await moveOnUnsaved(1);
		const before = puts();
		const sent = () => vi.mocked(fetch).mock.calls
			.filter(([url, init]) => String(url).includes('/api/doc-feedback/send') && String(init?.body).includes('art-first')).length;
		refuseSaves = false;
		rows()[0].click();
		await vi.waitFor(() => expect(puts()).toBe(before + 1));
		await settle();
		expect(names()).toEqual(['art-first.md']);
		expect(inFront()?.instanceId).toBe(instanceId);
		expect(sent()).toBe(0);
		rows()[1].click();
		await vi.waitFor(() => expect(sent()).toBe(1));
	});

	it('takes a file opened from it out of its chat again when the person moves on', async () => {
		await render();
		await moveOnUnsaved(1);
		tabOfPane('art-first').click();
		await settle();
		openInChat('art-linked');
		await settle();
		expect(names()).toEqual(['art-first.md', 'art-linked.md', 'art-next.md']);
		expect(selected()).toEqual(['art-linked.md']);
		rows()[1].click();
		await settle();
		expect(selected()).toEqual(['art-next.md']);
		rows()[2].click();
		await vi.waitFor(() => expect(artifacts()).toEqual(['art-first']));
	});

	it('is counted among a phone’s open files, and opens from them', async () => {
		mobile.store!.set(true);
		await render();
		rows()[0].click();
		await settle();
		await moveOnUnsaved(1);
		expect(get(activityPhoneItem)?.artifact).toMatchObject({ title: 'art-next.md', tabCount: 2 });
		get(activityPhoneItem)!.artifact!.onTabs();
		await settle();
		const row = [...document.querySelectorAll<HTMLButtonElement>('.sheet-pick')].find((entry) => entry.textContent?.includes('art-first'))!;
		row.click();
		await settle();
		expect(get(activityPhoneItem)?.artifact?.title).toBe('art-first.md');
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

	it('keeps the document’s name in the header when the one before it finishes leaving', async () => {
		unread = ['art-first'];
		served = [review('art-first'), review('art-second')];
		const leaving = holdAnimations();
		await render();
		rows()[0].click();
		await vi.waitFor(() => expect(pane().querySelector('[data-doc-jump]')).not.toBeNull());
		get(activityPhoneItem)!.onBack();
		await settle();
		rows()[1].click();
		await vi.waitFor(() => expect(get(activityPhoneItem)?.artifact?.title).toBe('art-second.md'));
		expect(pane().querySelector('[data-doc-jump]')).not.toBeNull();
		await leaving.finish();
		expect(pane().querySelector('[data-doc-jump]')).toBeNull();
		expect(get(activityPhoneItem)?.artifact?.title).toBe('art-second.md');
	});
});
