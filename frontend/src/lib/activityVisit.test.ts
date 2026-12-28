import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('$lib/api/docFeedback', async (original) => ({
	...(await original<typeof import('$lib/api/docFeedback')>()), sendDocFeedback: vi.fn(async () => ({})),
}));
const writeContent = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/docs', async (original) => ({ ...(await original<typeof import('$lib/api/docs')>()), writeContent }));

import { coverChat, endActivityVisit, leftUnsaved, retryUnsaved, startActivityVisit } from './activityVisit';
import { landOnChat } from './artifactVisitTabs';
import { sendDocFeedback } from '$lib/api/docFeedback';
import {
	closeArtifactTab, mutateWorkspace, openAgentDocumentTab, openArtifactTab, openBrowserPane, openLinkLoadingTab,
	resolveArtifactTab, setActiveSurface, setActiveTab, setLeafVisible, settleLinkLoadingTab, shownWorkspace, threadWorkspaces,
} from '$lib/stores/artifactWorkspace';
import { patchDraft } from '$lib/stores/docSaveDrafts';
import { token } from '$lib/stores/sessionToken';
import { toasts } from '$lib/stores/toast';
import { clearDraft, existingDraft, flushDraft, seedDraft, setDraftText } from '$lib/stores/docSaveQueue';

const CHAT = 'thread-1';
const LINK = { href: 'notes.md', projectId: 'project-1' };

const doc = (id: string) => ({ artifactId: `art-${id}`, path: `/docs/${id}.md`, title: `${id}.md` });
const ws = () => get(threadWorkspaces)[CHAT];
const paths = () => (ws()?.tabs ?? []).map((tab) => tab.path);
/** The tabs the chat's and Activity's views draw. */
const shown = () => shownWorkspace(get(threadWorkspaces), CHAT).tabs.map((tab) => tab.path);
const front = () => ws()?.tabs.find((tab) => tab.instanceId === ws().activeTabId);

function open(id: string): string {
	openArtifactTab(CHAT, doc(id));
	return front()!.instanceId;
}

beforeEach(() => threadWorkspaces.set({}));
afterEach(async () => {
	endActivityVisit();
	// With its tab gone, a document left unsaved goes from the list, which outlives a test.
	threadWorkspaces.set({});
	await vi.waitFor(() => {
		retryUnsaved(null);
		expect(get(leftUnsaved)).toEqual([]);
	});
	vi.clearAllMocks();
});

describe('a visit from Activity to a chat’s tabs', () => {
	it('gives the chat its own view back at once, before any tab has closed', () => {
		const mine = open('mine');
		open('other');
		setActiveTab(CHAT, mine);
		setLeafVisible(CHAT, false);
		setActiveSurface(CHAT, 'chat');
		startActivityVisit(CHAT);
		open('item');
		endActivityVisit();
		expect(ws()).toMatchObject({ activeTabId: mine, visible: false, activeSurface: 'chat' });
	});

	it('closes what was opened, and sends the comments waiting on it', async () => {
		open('mine');
		startActivityVisit(CHAT);
		open('item');
		endActivityVisit();
		await vi.waitFor(() => expect(paths()).toEqual(['/docs/mine.md']));
		expect(vi.mocked(sendDocFeedback).mock.calls).toEqual([['art-item']]);
	});

	describe('while what was typed is still being saved', () => {
		let settle: { resolve: (value: unknown) => void; reject: (error: Error) => void };
		let target: Parameters<typeof seedDraft>[0];

		beforeEach(() => {
			writeContent.mockReturnValue(new Promise((resolve, reject) => { settle = { resolve, reject }; }));
			open('mine');
			startActivityVisit(CHAT);
			target = { instanceId: open('item'), path: '/docs/item.md', name: 'item.md', artifactId: 'art-item', projectId: null, threadId: CHAT };
			seedDraft(target, 'server text');
			setDraftText(target, 'typed text');
			expect(shown()).toEqual(['/docs/mine.md', '/docs/item.md']);
		});
		afterEach(() => clearDraft(target));

		it('the chat never shows the tab, and it closes once the save is in', async () => {
			endActivityVisit();
			expect(shown()).toEqual(['/docs/mine.md']);
			expect(paths()).toEqual(['/docs/mine.md', '/docs/item.md']);
			settle.resolve({});
			await vi.waitFor(() => expect(paths()).toEqual(['/docs/mine.md']));
		});

		it('the next item in the same chat doesn’t show it either', async () => {
			startActivityVisit(CHAT);
			open('next');
			expect(shown()).toEqual(['/docs/mine.md', '/docs/next.md']);
			settle.resolve({});
			await vi.waitFor(() => expect(paths()).toEqual(['/docs/mine.md', '/docs/next.md']));
		});

		it('the tab shows once the save fails, and the chat’s own file stays in front', async () => {
			const logged = vi.spyOn(console, 'error').mockImplementation(() => {});
			endActivityVisit();
			expect(shown()).toEqual(['/docs/mine.md']);
			await vi.waitFor(() => expect(writeContent).toHaveBeenCalled());
			settle.reject(new Error('Failed to fetch'));
			await vi.waitFor(() => expect(shown()).toEqual(['/docs/mine.md', '/docs/item.md']));
			expect(front()?.path).toBe('/docs/mine.md');
			logged.mockRestore();
		});

		it('the tab shows again when the person opens it before the save is in', async () => {
			endActivityVisit();
			open('item');
			expect(shown()).toEqual(['/docs/mine.md', '/docs/item.md']);
			settle.resolve({});
			await new Promise((resolve) => setTimeout(resolve));
			expect(shown()).toEqual(['/docs/mine.md', '/docs/item.md']);
		});
	});

	it('keeps typed text whose file is gone, though the person has read that: they moved on, they did not press close', async () => {
		const logged = vi.spyOn(console, 'error').mockImplementation(() => {});
		writeContent.mockRejectedValue(new Error('404 {"detail":{"code":"no_such_file","message":"This document was deleted."}}'));
		open('mine');
		startActivityVisit(CHAT);
		const instanceId = open('item');
		const target = { instanceId, path: '/docs/item.md', name: 'item.md', artifactId: 'art-item', projectId: null, threadId: CHAT };
		seedDraft(target, 'server text');
		setDraftText(target, 'typed text');
		await flushDraft(target);
		patchDraft(instanceId, { failure: { ...existingDraft(target)!.failure!, read: true } });
		endActivityVisit();
		await vi.waitFor(() => expect(shown()).toEqual(['/docs/mine.md', '/docs/item.md']));
		expect(existingDraft(target)).toMatchObject({ editText: 'typed text', failure: { code: 'no_such_file', read: true } });
		clearDraft(target);
		logged.mockRestore();
	});

	it('ends once: a late end of an earlier visit leaves the next one alone', async () => {
		const first = startActivityVisit(CHAT);
		open('first');
		startActivityVisit(CHAT);
		open('second');
		endActivityVisit(first);
		await vi.waitFor(() => expect(paths()).toEqual(['/docs/second.md']));
		expect(ws().visit).toBeDefined();
	});

	it('closes a link that is still loading, and opens nothing when it resolves later', async () => {
		open('mine');
		startActivityVisit(CHAT);
		const loading = openLinkLoadingTab(CHAT, LINK, 'notes.md')!;
		endActivityVisit();
		await vi.waitFor(() => expect(paths()).toEqual(['/docs/mine.md']));
		settleLinkLoadingTab(CHAT, loading, doc('notes'));
		expect(paths()).toEqual(['/docs/mine.md']);
	});

	it('closes a link’s tab after it resolved to a file', async () => {
		startActivityVisit(CHAT);
		settleLinkLoadingTab(CHAT, openLinkLoadingTab(CHAT, LINK, 'notes.md')!, doc('notes'));
		expect(paths()).toEqual(['/docs/notes.md']);
		endActivityVisit();
		await vi.waitFor(() => expect(paths()).toEqual([]));
	});

	it('keeps the chat’s tab when a link resolves to the file it shows', async () => {
		const mine = open('mine');
		open('other');
		startActivityVisit(CHAT);
		settleLinkLoadingTab(CHAT, openLinkLoadingTab(CHAT, LINK, 'mine.md')!, doc('mine'));
		expect(front()?.instanceId).toBe(mine);
		endActivityVisit();
		await Promise.resolve();
		expect(paths()).toEqual(['/docs/mine.md', '/docs/other.md']);
		expect(front()?.path).toBe('/docs/other.md');
	});

	it.each([['the chat’s first', true], ['the visit’s first', false]])('keeps the chat’s tab when two turn out to be one file, %s', async (_name, chatFirst) => {
		const byPath = { artifactId: null, path: '/docs/moved.md', title: 'moved.md' };
		if (chatFirst) open('same');
		startActivityVisit(CHAT);
		openArtifactTab(CHAT, byPath);
		const opened = front()!.instanceId;
		if (!chatFirst) openAgentDocumentTab(CHAT, doc('same'));
		expect(ws().tabs).toHaveLength(2);
		resolveArtifactTab(CHAT, opened, 'art-same');
		expect(ws().tabs).toHaveLength(1);
		endActivityVisit();
		await new Promise((resolve) => setTimeout(resolve));
		expect(ws().tabs).toHaveLength(1);
		expect(ws().tabs[0].visitId).toBeUndefined();
	});

	it('leaves the chat a tab the person had opened once its agent opens it too', async () => {
		open('mine');
		startActivityVisit(CHAT);
		const opened = open('item');
		openAgentDocumentTab(CHAT, doc('item'));
		endActivityVisit();
		await new Promise((resolve) => setTimeout(resolve));
		expect(paths()).toEqual(['/docs/mine.md', '/docs/item.md']);
		expect(front()?.instanceId).toBe(opened);
	});

	it('closes a browser pane the person opened, and keeps one an agent opened', async () => {
		startActivityVisit(CHAT);
		openBrowserPane(CHAT);
		endActivityVisit();
		await vi.waitFor(() => expect(ws().tabs).toEqual([]));
		startActivityVisit(CHAT);
		openBrowserPane(CHAT, true);
		endActivityVisit();
		await new Promise((resolve) => setTimeout(resolve));
		expect(ws().tabs.map((tab) => tab.kind)).toEqual(['browser']);
	});

	it.each([
		['browser', () => openBrowserPane(CHAT, true), 'browser'],
		['document', () => openAgentDocumentTab(CHAT, doc('agents')), 'document'],
	] as const)('keeps the item’s document in front when the chat’s agent opens a %s, which is in front in the chat afterwards', (_name, agentOpens, kind) => {
		// A new session: no agent has shown this chat's browser yet.
		token.set(`session-${kind}`);
		open('mine');
		startActivityVisit(CHAT);
		const item = open('item');
		agentOpens();
		expect(ws()).toMatchObject({ activeTabId: item, visible: true, activeSurface: 'artifact' });
		expect(ws().tabs).toHaveLength(3);
		endActivityVisit();
		expect(front()).toMatchObject({ kind });
		expect(front()?.path).not.toBe('/docs/item.md');
	});

	it('puts another of the chat’s tabs in front when its front tab was closed meanwhile', () => {
		open('left');
		const mine = open('mine');
		startActivityVisit(CHAT);
		open('item');
		closeArtifactTab(CHAT, mine);
		endActivityVisit();
		expect(front()?.path).toBe('/docs/left.md');
	});

	it('shows the chat itself on a phone after Open chat, not the document it had in front', () => {
		const mine = open('mine');
		expect(ws().activeSurface).toBe('artifact');
		startActivityVisit(CHAT);
		open('item');
		mutateWorkspace(CHAT, landOnChat);
		endActivityVisit();
		expect(ws()).toMatchObject({ activeSurface: 'chat', activeTabId: mine });
	});

	it('gives a second chat shown in the same visit its own view back too, and closes what was opened there', async () => {
		const OTHER = 'thread-2';
		openArtifactTab(OTHER, doc('theirs'));
		const theirs = get(threadWorkspaces)[OTHER].activeTabId;
		open('mine');
		startActivityVisit(CHAT);
		open('item');
		coverChat(OTHER);
		openArtifactTab(OTHER, doc('linked'));
		endActivityVisit();
		expect(get(threadWorkspaces)[OTHER].activeTabId).toBe(theirs);
		await vi.waitFor(() => expect(get(threadWorkspaces)[OTHER].tabs.map((tab) => tab.path)).toEqual(['/docs/theirs.md']));
		expect(paths()).toEqual(['/docs/mine.md']);
		expect(get(threadWorkspaces)[OTHER].visit).toBeUndefined();
	});

	describe('a document left with its save failed', () => {
		let target: Parameters<typeof seedDraft>[0];
		const left = () => get(leftUnsaved).map((place) => place.instanceId);

		beforeEach(async () => {
			vi.spyOn(console, 'error').mockImplementation(() => {});
			writeContent.mockRejectedValue(new Error('Failed to fetch'));
			startActivityVisit(CHAT);
			target = { instanceId: open('item'), path: '/docs/item.md', name: 'item.md', artifactId: 'art-item', projectId: null, threadId: CHAT };
			seedDraft(target, 'server text');
			setDraftText(target, 'typed text');
			endActivityVisit();
			await vi.waitFor(() => expect(left()).toEqual([target.instanceId]));
		});
		afterEach(() => {
			clearDraft(target);
			vi.mocked(console.error).mockRestore();
		});

		it('stays on the list, its comments unsent and nothing more said, while the save is refused again', async () => {
			writeContent.mockClear();
			expect(get(toasts), 'said once, when it was left').toHaveLength(1);
			toasts.dismiss(get(toasts)[0].id);
			retryUnsaved('art-next');
			await vi.waitFor(() => expect(writeContent).toHaveBeenCalledOnce());
			await new Promise((resolve) => setTimeout(resolve));
			expect(left()).toEqual([target.instanceId]);
			expect(get(toasts)).toEqual([]);
			expect(sendDocFeedback).not.toHaveBeenCalled();
		});

		it('leaves the list once the save is in, and its comments go once', async () => {
			writeContent.mockResolvedValue({});
			retryUnsaved('art-next');
			await vi.waitFor(() => expect(left()).toEqual([]));
			retryUnsaved('art-third');
			await new Promise((resolve) => setTimeout(resolve));
			expect(vi.mocked(sendDocFeedback).mock.calls).toEqual([['art-item']]);
			expect(paths()).toEqual(['/docs/item.md']);
		});

		it('isn’t tried while it is the item now open', async () => {
			writeContent.mockClear();
			retryUnsaved('art-item');
			await new Promise((resolve) => setTimeout(resolve));
			expect(writeContent).not.toHaveBeenCalled();
			expect(left()).toEqual([target.instanceId]);
		});

		it('leaves the list when its tab was closed in the chat', async () => {
			closeArtifactTab(CHAT, target.instanceId);
			retryUnsaved('art-next');
			await vi.waitFor(() => expect(left()).toEqual([]));
		});
	});
});
