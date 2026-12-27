import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({ fetchContent: vi.fn(), fetchRevision: vi.fn(), emitProductEvent: vi.fn() }));
vi.mock('$lib/product_events', async (importOriginal) => ({ ...(await importOriginal<object>()), emitProductEvent: mocks.emitProductEvent }));
vi.mock('$lib/ws', () => ({ on: vi.fn(() => () => {}) }));
vi.mock('$lib/api/docs', () => ({
	fetchContent: mocks.fetchContent,
	fetchRevision: mocks.fetchRevision,
	fetchComments: vi.fn(async () => ({ comments: [], feedback: { owner_label: null, undelivered_batches: [] } })),
	writeContent: vi.fn(),
	registerArtifact: vi.fn(),
}));
vi.mock('$lib/stores/liveDocuments', async (importOriginal) => ({
	...(await importOriginal<typeof import('$lib/stores/liveDocuments')>()),
	openLiveDocument: vi.fn(async () => null),
}));

import ArtifactLeaf from './ArtifactLeaf.svelte';
import { applyTabRevisionCheck, openArtifactTab, threadWorkspaces } from '$lib/stores/artifactWorkspace';
import { token } from '$lib/stores/auth';

const THREAD = 'thread-open-timing';
const DOC = { text: '# Notes', revision: 'r-doc', writable: true, artifact: null, freshness: null };
const GONE = { exists: false, path: null, revision: null, writable: false, artifactId: null };
let host: HTMLElement;
let component: Record<string, unknown>;

const tab = () => get(threadWorkspaces)[THREAD].tabs[0];
const outcomes = () => mocks.emitProductEvent.mock.calls
	.filter(([, action]) => action === 'artifact_open')
	.map(([, , properties]) => properties.outcome);

async function settle() {
	for (let i = 0; i < 8; i++) {
		await Promise.resolve();
		flushSync();
	}
}

/** Opens a document whose content read stays on its way until the returned function answers it. */
async function openWithPendingRead() {
	let answer!: (content: typeof DOC) => void;
	mocks.fetchContent.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
	openArtifactTab(THREAD, { path: '/notes.md', title: 'notes.md' });
	await settle();
	expect(mocks.fetchContent).toHaveBeenCalled();
	return () => answer(DOC);
}

beforeEach(() => {
	vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
	vi.stubGlobal('IntersectionObserver', class { observe() {} unobserve() {} disconnect() {} });
	localStorage.clear();
	threadWorkspaces.set({});
	token.set('test-bearer');
	mocks.emitProductEvent.mockReset();
	mocks.fetchContent.mockReset();
	mocks.fetchRevision.mockReset().mockResolvedValue({ exists: true, path: null, revision: 'r-doc', writable: true, artifact_id: null });
	host = document.createElement('div');
	document.body.appendChild(host);
	component = mount(ArtifactLeaf, { target: host, props: { threadId: THREAD, mode: 'expanded' } });
});

afterEach(() => {
	unmount(component);
	host.remove();
	vi.unstubAllGlobals();
});

describe('artifact_open for a document the leaf shows', () => {
	it('records an error, never a settled open, when a check finds the file gone before its read answers', async () => {
		const answerRead = await openWithPendingRead();
		applyTabRevisionCheck(THREAD, tab().instanceId, GONE);
		await settle();
		answerRead();
		await settle();

		expect(host.textContent).toContain('notes.md is unavailable.');
		expect(outcomes()).toEqual(['error']);
	});

	it('records an error once when the read itself finds the file gone', async () => {
		mocks.fetchContent.mockRejectedValue(new Error('404 No such file'));
		openArtifactTab(THREAD, { path: '/notes.md', title: 'notes.md' });
		await vi.waitFor(() => expect(tab().status).toBe('unavailable'));
		await settle();

		expect(outcomes()).toEqual(['error']);
	});

	it('settles once when the document comes on screen', async () => {
		const answerRead = await openWithPendingRead();
		answerRead();
		await vi.waitFor(() => expect(tab().status).toBe('ready'));
		await settle();

		expect(outcomes()).toEqual(['settled']);
	});
});
