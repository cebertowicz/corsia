import { afterEach, describe, expect, it, vi } from 'vitest';
import * as Y from 'yjs';
import { get } from 'svelte/store';
import { connectionState } from './connection';
import { emit } from '$lib/ws/events';
import { decodeUpdate, encodeUpdate, textDigest } from './documentWire';
import { liveDocumentBindings, openLiveDocument, reopenLiveSession, startLiveDocuments } from './liveDocuments';
import type { LiveDocumentSession } from './liveDocumentSession';
import { closeTabWithSaveGate, seedDraft, setDraftText } from './docSaveQueue';
import { closeArtifactTab, openArtifactTab, resolveArtifactTab, setActiveTab, threadWorkspaces } from './artifactWorkspace';

const copies = vi.hoisted(() => ({ destroy: vi.fn(async () => {}), clearData: vi.fn(async () => {}) }));
vi.mock('./deviceDocument', () => ({ DeviceDocument: class {
	ready = Promise.resolve(); saved = true; error = '';
	persistence = { clearData: copies.clearData };
	destroy = copies.destroy;
	subscribe(listener: (copy: unknown) => void) { listener(this); return () => {}; }
} }));
vi.mock('./deviceRecovery', () => ({ readDeviceRecovery: async () => [] }));
vi.mock('$lib/api/docs', () => ({ writeContent: vi.fn() }));
vi.mock('./docComments', () => ({ flushPositions: vi.fn() }));
const wire = vi.hoisted(() => ({ frames: [] as Record<string, any>[] }));
vi.mock('$lib/ws/state', () => ({ ws: { readyState: 1, send: (text: string) => wire.frames.push(JSON.parse(text)) } }));

const THREAD = 'close-thread', OTHER = 'other-thread';
let stop: (() => void) | null = null;

/** Answers the latest open with the server's live document. */
function answerOpen() {
	const request = wire.frames.findLast(frame => frame.type === 'doc_open')!;
	const server = new Y.Doc(); server.getText('text').insert(0, 'server text');
	emit('doc_opened', { type: 'doc_opened', live: true, writable: true, artifact_id: 'artifact', store_id: 'store',
		request_id: request.request_id, update: encodeUpdate(Y.encodeStateAsUpdate(server)), vector: encodeUpdate(Y.encodeStateVector(server)) });
	server.destroy();
}

/** Opens a document tab and its live binding under that tab's instance; a
 * `path` opens a tab that has not resolved its artifact id yet. */
async function openTab(thread = THREAD, path?: string) {
	openArtifactTab(thread, path ? { path, title: 'doc.md' } : { artifactId: 'artifact', path: '/documents/doc.md', title: 'doc.md' });
	const tab = get(threadWorkspaces)[thread].tabs.at(-1)!;
	const target = { instanceId: tab.instanceId, path: tab.path, name: 'doc.md', projectId: null, threadId: thread, artifactId: 'artifact' };
	const opening = openLiveDocument(target);
	answerOpen();
	// A live answer resolves a session.
	const session = (await opening) as LiveDocumentSession;
	seedDraft(target, session.text.toString());
	return { tab, target, session };
}

/** A local edit the close gate has to write. */
function edit({ target, session }: { target: Parameters<typeof setDraftText>[0]; session: LiveDocumentSession }) {
	session.text.insert(0, 'local ');
	setDraftText(target, session.text.toString());
}

/** Answers the close gate's one flush: the lane acks what it received, then the flush lands. */
async function answerFlush() {
	await vi.waitFor(() => expect(wire.frames.some(frame => frame.type === 'doc_flush')).toBe(true));
	const flush = wire.frames.findLast(frame => frame.type === 'doc_flush')!;
	emit('doc_ack', { type: 'doc_ack', artifact_id: 'artifact', store_id: 'store',
		message_ids: wire.frames.flatMap(frame => frame.message_id ? [frame.message_id] : []) });
	emit('doc_saved', { type: 'doc_saved', artifact_id: 'artifact', store_id: 'store', request_id: flush.request_id,
		server_saved: true, pending: false, held: null, digest: await textDigest('server text') });
}

const after = (type: string) => wire.frames.slice(wire.frames.findLastIndex(frame => frame.type === type) + 1);

afterEach(() => {
	stop?.(); stop = null;
	threadWorkspaces.set({});
	wire.frames.length = 0;
	copies.destroy.mockClear(); copies.clearData.mockClear();
});

describe('closing a document tab closes its live binding', () => {
	it('sends the close sync, then doc_close, never waits on their ack, and keeps the device copy', async () => {
		connectionState.set('connected'); stop = startLiveDocuments();
		const opened = await openTab();
		const { tab, target } = opened;
		edit(opened);
		const onClose = vi.fn();
		const closing = closeTabWithSaveGate(target, { onClose, onBringIntoView: vi.fn() });
		await answerFlush();
		// Settled by the flush answer alone: nothing acknowledges the close sync or doc_close.
		expect(await closing).toEqual({ closed: true });
		expect(after('doc_flush').map(frame => frame.type)).toEqual(['doc_sync', 'doc_close']);
		expect(get(liveDocumentBindings)[tab.instanceId]).toBeUndefined();
		expect(copies.destroy).toHaveBeenCalledOnce();
		expect(copies.clearData).not.toHaveBeenCalled();
	});

	it('closes a tab with no unwritten edit without a flush: the close sync and doc_close go at once', async () => {
		connectionState.set('connected'); stop = startLiveDocuments();
		const { tab, target, session } = await openTab();
		// The lane commits the open's sync and acks it, as it acks every message it receives.
		emit('doc_ack', { type: 'doc_ack', artifact_id: 'artifact', store_id: 'store',
			message_ids: wire.frames.flatMap(frame => frame.type === 'doc_sync' ? [frame.message_id] : []) });
		await vi.waitFor(() => expect(session.durability.clean).toBe(true));
		const closing = closeTabWithSaveGate(target, { onClose: vi.fn(), onBringIntoView: vi.fn() });
		expect(await closing).toEqual({ closed: true });
		expect(wire.frames.filter(frame => frame.type === 'doc_flush')).toEqual([]);
		expect(wire.frames.slice(-2).map(frame => frame.type)).toEqual(['doc_sync', 'doc_close']);
		expect(get(liveDocumentBindings)[tab.instanceId]).toBeUndefined();
	});

	it.each([
		['no typed reason', { kind: 'cleanup_running', message: 'no' }],
		['a store that cannot be opened now', { kind: 'store_unavailable', title: 'Live editing is unavailable for this document.', message: 'Not right now.' }],
		['a failed setup', { kind: 'setup_failed', message: 'Document setup failed' }],
	])('holds the close while a reconnect is refused for %s, and saves the edits once it is live again', async (_reason, error) => {
		const logged = vi.spyOn(console, 'error').mockImplementation(() => {});
		connectionState.set('connected'); stop = startLiveDocuments();
		const opened = await openTab();
		const { tab, target, session } = opened;
		connectionState.set('disconnected');
		edit(opened);
		connectionState.set('connected');
		const reopening = wire.frames.findLast(frame => frame.type === 'doc_open')!;
		emit('doc_error', { type: 'doc_error', ...error, request_id: reopening.request_id });
		await vi.waitFor(() => expect(session.connection).toBe('refused'));
		session.text.insert(0, 'later '); setDraftText(target, session.text.toString());
		const onClose = vi.fn(), onBringIntoView = vi.fn();
		expect(await closeTabWithSaveGate(target, { onClose, onBringIntoView })).toEqual({ closed: false });
		expect([onClose.mock.calls.length, onBringIntoView.mock.calls.length]).toEqual([0, 1]);
		expect(get(liveDocumentBindings)[tab.instanceId]).toBe(session);
		// The refusal's Retry: the live answer sends what was typed meanwhile, and the tab can close.
		reopenLiveSession(session);
		answerOpen();
		await vi.waitFor(() => expect(session.connection).toBe('connected'));
		await answerFlush();
		await vi.waitFor(() => expect(session.durability.saved).toBe(true));
		const received = new Y.Doc();
		for (const frame of after('doc_open')) if (frame.type === 'doc_sync') Y.applyUpdate(received, decodeUpdate(frame.update));
		expect(received.getText('text').toString()).toContain('later local ');
		received.destroy();
		expect(await closeTabWithSaveGate(target, { onClose, onBringIntoView })).toEqual({ closed: true });
		logged.mockRestore();
	});

	it('keeps a second tab bound when the first closes, keeps bindings across tab switches, and the last close reaches the server', async () => {
		connectionState.set('connected'); stop = startLiveDocuments();
		const first = await openTab(THREAD);
		const second = await openTab(OTHER);
		expect(second.session).toBe(first.session);
		openArtifactTab(THREAD, { path: '/documents/notes.md', title: 'notes.md' });
		setActiveTab(THREAD, first.tab.instanceId);
		expect(Object.keys(get(liveDocumentBindings)).sort()).toEqual([first.tab.instanceId, second.tab.instanceId].sort());
		edit(first);
		const closing = closeTabWithSaveGate(first.target, { onClose: vi.fn(), onBringIntoView: vi.fn() });
		await answerFlush();
		expect(await closing).toEqual({ closed: true });
		closeArtifactTab(THREAD, first.tab.instanceId);
		expect(get(liveDocumentBindings)[first.tab.instanceId]).toBeUndefined();
		expect(get(liveDocumentBindings)[second.tab.instanceId]).toBe(second.session);
		expect(wire.frames.filter(frame => frame.type === 'doc_close')).toEqual([]);
		expect(copies.destroy).not.toHaveBeenCalled();
		closeArtifactTab(OTHER, second.tab.instanceId);
		expect(get(liveDocumentBindings)).toEqual({});
		expect(wire.frames.filter(frame => frame.type === 'doc_close')).toEqual([{ type: 'doc_close', artifact_id: 'artifact', store_id: 'store' }]);
		expect(copies.clearData).not.toHaveBeenCalled();
	});

	it('a duplicate tab dropped by a merge closes its binding and the survivor keeps the session', async () => {
		connectionState.set('connected'); stop = startLiveDocuments();
		const survivor = await openTab(THREAD);
		const duplicate = await openTab(THREAD, '/documents/alias.md');
		expect(duplicate.session).toBe(survivor.session);
		resolveArtifactTab(THREAD, duplicate.tab.instanceId, 'artifact');
		expect(get(threadWorkspaces)[THREAD].tabs.map(tab => tab.instanceId)).toEqual([survivor.tab.instanceId]);
		expect(Object.keys(get(liveDocumentBindings))).toEqual([survivor.tab.instanceId]);
		expect(wire.frames.filter(frame => frame.type === 'doc_close')).toEqual([]);
		expect(copies.destroy).not.toHaveBeenCalled();
	});

	it('a merge that drops the last bound tab closes the session', async () => {
		connectionState.set('connected'); stop = startLiveDocuments();
		openArtifactTab(THREAD, { artifactId: 'artifact', path: '/documents/doc.md', title: 'doc.md' });
		const duplicate = await openTab(THREAD, '/documents/alias.md');
		resolveArtifactTab(THREAD, duplicate.tab.instanceId, 'artifact');
		expect(get(threadWorkspaces)[THREAD].tabs).toHaveLength(1);
		expect(get(liveDocumentBindings)).toEqual({});
		expect(wire.frames.filter(frame => frame.type === 'doc_close')).toEqual([{ type: 'doc_close', artifact_id: 'artifact', store_id: 'store' }]);
		expect(copies.destroy).toHaveBeenCalledOnce();
		expect(copies.clearData).not.toHaveBeenCalled();
	});
});
