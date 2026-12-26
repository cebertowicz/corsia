import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import { EditorView } from '@codemirror/view';
import * as Y from 'yjs';
import DocViewer from './DocViewer.svelte';
import { connectionState } from '$lib/stores/connection';
import { emit } from '$lib/ws/events';
import { encodeUpdate } from '$lib/stores/documentWire';
import { startLiveDocuments } from '$lib/stores/liveDocuments';
import { clearDraft, closeTabWithSaveGate, existingDraft, flushDraft } from '$lib/stores/docSaveQueue';
import { GONE_READ_MS } from '$lib/stores/docSaveGone';
import type { DocViewerTarget } from '$lib/docViewerTarget';

const api = vi.hoisted(() => ({ fetchContent: vi.fn(), writeContent: vi.fn(), fetchRevision: vi.fn(), fetchComments: vi.fn() }));
vi.mock('$lib/api/docs', async importOriginal => ({ ...await importOriginal<typeof import('$lib/api/docs')>(), ...api }));
const wire = vi.hoisted(() => ({ frames: [] as Record<string, any>[] }));
vi.mock('$lib/ws/state', () => ({ ws: { readyState: 1, send: (text: string) => wire.frames.push(JSON.parse(text)) } }));
vi.mock('$lib/stores/deviceDocument', () => ({ DeviceDocument: class {
	ready = Promise.resolve(); saved = true; error = '';
	destroy = async () => {};
	subscribe(listener: (copy: unknown) => void) { listener(this); return () => {}; }
} }));
vi.mock('$lib/stores/deviceRecovery', () => ({ readDeviceRecovery: async () => [] }));

const target: DocViewerTarget = { instanceId: 'gone-close-viewer', path: '/documents/doc.md', name: 'doc.md', projectId: 'project', threadId: 'thread', artifactId: 'artifact' };
const MESSAGE = 'Couldn’t save because this document was deleted. Your text stays here until you close it, so copy it to keep it.';
const gone = () => new Error(`404 ${JSON.stringify({ detail: { code: 'no_such_file', message: MESSAGE } })}`);
let component: ReturnType<typeof mount> | undefined;
let host: HTMLElement;
let stop: () => void;
let server: Y.Doc | undefined;
const settle = async () => { for (let i = 0; i < 6; i++) { await Promise.resolve(); await tick(); flushSync(); } };
const message = () => host.querySelector<HTMLElement>('.save-error');
const liveMessage = () => [...host.querySelectorAll<HTMLElement>('.live-block span')].find(line => line.textContent === MESSAGE) ?? null;
let inFront: () => Element | null = message;
const readingTime = () => new Promise((resolve) => setTimeout(resolve, GONE_READ_MS + 600));
const pressClose = () => closeTabWithSaveGate({ instanceId: target.instanceId }, { onClose: () => {}, onBringIntoView: () => {}, pressed: true });

beforeEach(() => {
	vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
	vi.spyOn(EditorView.prototype, 'coordsAtPos').mockReturnValue(null);
	vi.spyOn(console, 'error').mockImplementation(() => {});
	Element.prototype.scrollTo = vi.fn();
	Element.prototype.scrollIntoView = vi.fn();
	// jsdom lays nothing out: the page answers with the message while the viewer draws it.
	inFront = message;
	document.elementFromPoint = () => inFront();
	connectionState.set('connected');
	stop = startLiveDocuments();
	api.fetchContent.mockResolvedValue({ text: 'base text', revision: 'r1', writable: true, history: false, artifact: { id: 'artifact' }, freshness: null, live: false });
	api.fetchRevision.mockResolvedValue({ exists: true, writable: true, artifact_id: 'artifact', freshness: null });
	api.fetchComments.mockResolvedValue({ comments: [], feedback: { open_count: 0, owner_label: null, undelivered_batches: [] } });
	api.writeContent.mockImplementation(async () => { throw gone(); });
});
afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	host?.remove();
	stop();
	clearDraft(target);
	server?.destroy();
	server = undefined;
	wire.frames.length = 0;
	vi.restoreAllMocks();
	vi.unstubAllGlobals();
	for (const mock of Object.values(api)) mock.mockReset();
});

function render() {
	host = document.createElement('div'); document.body.appendChild(host);
	component = mount(DocViewer, { target: host, props: { target } });
	flushSync();
}

async function answerOpen(live: boolean) {
	await vi.waitFor(() => expect(wire.frames.some(frame => frame.type === 'doc_open')).toBe(true));
	const request_id = wire.frames.findLast(frame => frame.type === 'doc_open')!.request_id;
	if (live) {
		server = new Y.Doc();
		server.getText('text').insert(0, 'base text');
		emit('doc_opened', { type: 'doc_opened', live: true, writable: true, artifact_id: 'artifact', store_id: 'store', request_id,
			update: encodeUpdate(Y.encodeStateAsUpdate(server)), vector: encodeUpdate(Y.encodeStateVector(server)), pending: false, held: null });
	} else emit('doc_opened', { type: 'doc_opened', request_id, live: false });
	await vi.waitFor(() => expect(host.querySelector('.cm-content')?.textContent).toBe('base text'));
	await settle();
}

async function typeAndBeRefused(live: boolean) {
	EditorView.findFromDOM(host.querySelector<HTMLElement>('.cm-editor')!)!.dispatch({ changes: { from: 9, insert: ' typed' }, userEvent: 'input.type' });
	await settle();
	const saving = flushDraft(target);
	if (live) {
		await vi.waitFor(() => expect(wire.frames.some(frame => frame.type === 'doc_flush')).toBe(true));
		const flush = wire.frames.findLast(frame => frame.type === 'doc_flush')!;
		emit('doc_error', { type: 'doc_error', artifact_id: 'artifact', store_id: 'store', request_id: flush.request_id, kind: 'no_such_file', message: MESSAGE });
	}
	await saving;
	await settle();
}

describe('closing a deleted document from the viewer that shows its message', () => {
	it('closes an ordinary document once its message has been up, and holds it before that', async () => {
		render();
		await answerOpen(false);
		await typeAndBeRefused(false);
		expect(message()?.textContent).toContain(MESSAGE);
		expect(await pressClose()).toEqual({ closed: false });
		await settle();
		expect(existingDraft(target)?.editText).toBe('base text typed');
		await readingTime();
		expect(await pressClose()).toEqual({ closed: true });
	});

	it('reads a live document’s reason in its status above the text, never in the bar that only says the save failed', async () => {
		render();
		await answerOpen(true);
		await typeAndBeRefused(true);
		expect(liveMessage()).not.toBeNull();
		expect(message()?.textContent).toBe('Couldn’t save the document — edits are still local');
		await readingTime();
		expect(existingDraft(target)?.failure?.read).toBeUndefined();
		// The middle of a message that wraps can fall between two of its lines, where the page answers with the block around them.
		inFront = () => liveMessage()?.closest('.live-block') ?? null;
		await readingTime();
		expect(existingDraft(target)?.failure?.read).toBe(true);
	});

	it('draws the message again for a tab come back to after the file went, so it can still be closed', async () => {
		render();
		await answerOpen(false);
		await typeAndBeRefused(false);
		await unmount(component!);
		component = undefined;
		host.remove();
		api.fetchRevision.mockResolvedValue({ exists: false, gone: 'missing', writable: false, artifact_id: null, freshness: null });
		render();
		await vi.waitFor(() => expect(message()?.textContent).toContain(MESSAGE));
		expect(host.querySelector('.cm-content')?.textContent).toBe('base text typed');
		await readingTime();
		expect(await pressClose()).toEqual({ closed: true });
	});
});
