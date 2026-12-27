import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const writeContent = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/docs', async (original) => ({ ...(await original<typeof import('$lib/api/docs')>()), writeContent }));

import { showArtifactThreadRequest } from '$lib/openArtifactInThread';
import { openArtifactTab, setActiveSurface, setActiveTab, threadWorkspaces } from './artifactWorkspace';
import { LEAVING_MS, showsSaveBar } from './docSaveBars';
import { clearDraft, flushDraft, seedDraft, setDraftText } from './docSaveQueue';
import { openUnsaved, unsavedDocuments } from './unsavedDocuments';

const CHAT = 'chat';
const names = () => get(unsavedDocuments).map(({ name }) => name);
let keys: string[] = [];
let stop: () => void;

/** A document open in the chat, whose typed text was refused. */
async function failed(id: string): Promise<string> {
	openArtifactTab(CHAT, { artifactId: id, path: `/docs/${id}.md`, title: `${id}.md` });
	const instanceId = get(threadWorkspaces)[CHAT].activeTabId!;
	keys.push(instanceId);
	seedDraft({ instanceId, path: `/docs/${id}.md`, name: `${id}.md`, artifactId: id, projectId: null, threadId: CHAT }, 'saved');
	setDraftText({ instanceId }, 'typed');
	expect(await flushDraft({ instanceId })).toBe(false);
	return instanceId;
}

/** Its editor is on screen until the returned function is called. */
function onScreen(key: string): () => void {
	return showsSaveBar(document.createElement('div'), key).destroy;
}
const moment = () => vi.advanceTimersByTime(LEAVING_MS);

beforeEach(() => {
	vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
	vi.stubGlobal('IntersectionObserver', class {
		constructor(private callback: (entries: { isIntersecting: boolean }[]) => void) {}
		observe() { this.callback([{ isIntersecting: true }]); }
		disconnect() {}
	});
	vi.spyOn(console, 'error').mockImplementation(() => {});
	writeContent.mockReset().mockRejectedValue(new Error('Failed to fetch'));
	threadWorkspaces.set({});
	stop = unsavedDocuments.subscribe(() => {});
});
afterEach(() => {
	for (const instanceId of keys) clearDraft({ instanceId });
	keys = [];
	vi.runAllTimers();
	vi.useRealTimers();
	stop();
	vi.restoreAllMocks();
	vi.unstubAllGlobals();
});

describe('the documents that didn’t save', () => {
	it('names one while it isn’t on screen, and again when the person leaves it still unsaved', async () => {
		const key = await failed('plan');
		expect(names()).toEqual(['plan.md']);
		const leave = onScreen(key);
		expect(names()).toEqual([]);
		leave();
		moment();
		expect(names()).toEqual(['plan.md']);
	});

	it('keeps the same count while the person goes from one view of a document to another', async () => {
		const key = await failed('plan');
		await failed('notes');
		const counts: number[] = [];
		const leave = onScreen(key);
		const unsubscribe = unsavedDocuments.subscribe((list) => counts.push(list.length));
		leave();
		vi.advanceTimersByTime(LEAVING_MS - 1);
		const leaveAgain = onScreen(key);
		moment();
		expect(new Set(counts)).toEqual(new Set([1]));
		unsubscribe();
		leaveAgain();
	});

	it('never names one that failed while the person was looking at it, until they leave', async () => {
		openArtifactTab(CHAT, { artifactId: 'plan', path: '/docs/plan.md', title: 'plan.md' });
		const leave = onScreen(get(threadWorkspaces)[CHAT].activeTabId!);
		await failed('plan');
		expect(names()).toEqual([]);
		leave();
		moment();
		expect(names()).toEqual(['plan.md']);
	});

	it('drops one once its text is saved', async () => {
		const instanceId = await failed('plan');
		writeContent.mockResolvedValue({});
		expect(await flushDraft({ instanceId })).toBe(true);
		expect(names()).toEqual([]);
	});

	it('drops one once its tab is gone, so Open always has something to open', async () => {
		await failed('plan');
		threadWorkspaces.set({});
		expect(names()).toEqual([]);
	});

	it('puts the longest-waiting first, and one opened and left unsaved last', async () => {
		const first = await failed('first');
		await failed('second');
		await failed('third');
		expect(names()).toEqual(['first.md', 'second.md', 'third.md']);
		const leave = onScreen(first);
		expect(names()).toEqual(['second.md', 'third.md']);
		leave();
		moment();
		expect(names()).toEqual(['second.md', 'third.md', 'first.md']);
	});

	it('opens in front in its chat, with the document showing on a phone', async () => {
		const key = await failed('plan');
		openArtifactTab(CHAT, { artifactId: 'other', path: '/docs/other.md', title: 'other.md' });
		setActiveTab(CHAT, get(threadWorkspaces)[CHAT].activeTabId!);
		setActiveSurface(CHAT, 'chat');
		openUnsaved(get(unsavedDocuments)[0]);
		expect(get(threadWorkspaces)[CHAT]).toMatchObject({ activeTabId: key, visible: true, activeSurface: 'artifact' });
		expect(get(showArtifactThreadRequest)).toEqual({ threadId: CHAT });
		expect(names(), 'its line goes with the press').toEqual([]);
	});
});
