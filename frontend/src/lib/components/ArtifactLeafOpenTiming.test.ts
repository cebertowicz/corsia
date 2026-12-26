import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({ fetchContent: vi.fn(), emitProductEvent: vi.fn() }));
vi.mock('$lib/product_events', async (importOriginal) => ({
	...(await importOriginal<typeof import('$lib/product_events')>()),
	emitProductEvent: mocks.emitProductEvent,
}));
vi.mock('$lib/ws', () => ({ on: vi.fn(() => () => {}) }));
vi.mock('$lib/api/docs', () => ({
	fetchContent: mocks.fetchContent,
	fetchRevision: vi.fn(),
	fetchComments: vi.fn(async () => ({ comments: [], feedback: { owner_label: null, undelivered_batches: [] } })),
	writeContent: vi.fn(),
	registerArtifact: vi.fn(),
}));
vi.mock('$lib/stores/liveDocuments', async (importOriginal) => ({
	...(await importOriginal<typeof import('$lib/stores/liveDocuments')>()),
	openLiveDocument: vi.fn(async () => null),
}));

import ArtifactLeaf from './ArtifactLeaf.svelte';
import { threadWorkspaces, openArtifactTab, applyTabRevisionCheck } from '$lib/stores/artifactWorkspace';
import { token } from '$lib/stores/auth';
import { abandonArtifactOpen } from '$lib/openTimingRuntime';

const THREAD = 'thread-open-timing';
const DOC = { text: '# Notes', revision: 'r-doc', writable: true, artifact: null, freshness: null };
let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let realRO: typeof ResizeObserver;
let answerRead: (content: typeof DOC) => void;

async function settle() {
	for (let i = 0; i < 8; i++) {
		await Promise.resolve();
		flushSync();
	}
}

function openDocument() {
	openArtifactTab(THREAD, { artifactId: 'art-1', path: '/ws/notes.md', title: 'notes.md' });
}

function checkFindsNoFile() {
	applyTabRevisionCheck(THREAD, get(threadWorkspaces)[THREAD].tabs[0].instanceId, {
		exists: false, path: null, revision: null, writable: false, artifactId: null, gone: 'missing',
	});
}

/** What each recorded document open said, oldest first. */
function recordedOpens() {
	return mocks.emitProductEvent.mock.calls
		.filter(([category, action]) => category === 'navigation' && action === 'artifact_open')
		.map(([, , properties]) => properties);
}

beforeEach(() => {
	realRO = globalThis.ResizeObserver;
	globalThis.ResizeObserver = class {
		observe() {}
		unobserve() {}
		disconnect() {}
	} as unknown as typeof ResizeObserver;
	localStorage.clear();
	threadWorkspaces.set({});
	token.set('test-bearer');
	mocks.emitProductEvent.mockReset();
	mocks.fetchContent.mockReset().mockImplementation(() => new Promise((resolve) => { answerRead = resolve; }));
	host = document.createElement('div');
	document.body.appendChild(host);
	component = mount(ArtifactLeaf, { target: host, props: { threadId: THREAD, mode: 'expanded' } });
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	// The timing state is shared by the whole app: a failed test must not leave its open to the next one.
	abandonArtifactOpen();
	host.remove();
	globalThis.ResizeObserver = realRO;
});

describe('what a document open is recorded as', () => {
	it('records an open that ended on the unavailable message as failed, also when the read answers later', async () => {
		openDocument();
		await settle();
		checkFindsNoFile();
		await settle();
		expect(host.textContent).toContain('notes.md is unavailable.');
		expect(recordedOpens()).toEqual([{ click_to_content_ms: null, outcome: 'error', kind: 'document' }]);

		answerRead(DOC);
		await settle();
		expect(host.textContent).toContain('notes.md is unavailable.');
		expect(recordedOpens()).toHaveLength(1);
	});

	it('records an open whose read and check answer together by what is on screen', async () => {
		openDocument();
		await settle();
		answerRead(DOC);
		checkFindsNoFile();
		await settle();
		expect(host.textContent).toContain('notes.md is unavailable.');
		expect(recordedOpens()).toEqual([{ click_to_content_ms: null, outcome: 'error', kind: 'document' }]);
	});

	it('records an open that showed the document as settled once, also when its file goes later', async () => {
		openDocument();
		await settle();
		answerRead(DOC);
		await settle();
		expect(recordedOpens()).toEqual([{ click_to_content_ms: expect.any(Number), outcome: 'settled', kind: 'document' }]);

		checkFindsNoFile();
		await settle();
		expect(host.textContent).toContain('notes.md is unavailable.');
		expect(recordedOpens()).toHaveLength(1);
	});
});
