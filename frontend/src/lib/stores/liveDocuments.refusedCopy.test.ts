import { afterEach, expect, it, vi } from 'vitest';
import * as Y from 'yjs';
import { get } from 'svelte/store';
import { connectionState } from './connection';
import { emit } from '$lib/ws/events';
import { encodeUpdate } from './documentWire';
import { openLiveDocument, reopenLiveSession, startLiveDocuments } from './liveDocuments';
import type { LiveDocumentSession } from './liveDocumentSession';
import { openArtifactTab, threadWorkspaces } from './artifactWorkspace';

// The real DeviceDocument over a stand-in for y-indexeddb that stores each update, under its database's name, when its transaction completes: no browser database is used.
const disk = vi.hoisted(() => ({ stored: [] as { name: string; update: Uint8Array }[], destroyed: 0, cleared: 0 }));
vi.mock('y-indexeddb', () => ({ IndexeddbPersistence: class {
	_db: Promise<EventTarget>;
	whenSynced: Promise<void>;
	constructor(name: string, doc: Y.Doc) {
		const db = Object.assign(new EventTarget(), { transaction: (_stores: string[], mode = 'readonly') => {
			const tx = Object.assign(new EventTarget(), { mode, error: null });
			setTimeout(() => tx.dispatchEvent(new Event('complete')));
			return tx;
		} });
		this._db = Promise.resolve(db);
		this.whenSynced = Promise.resolve();
		doc.on('update', (update: Uint8Array) => {
			db.transaction(['updates'], 'readwrite').addEventListener('complete', () => disk.stored.push({ name, update }));
		});
	}
	async destroy() { disk.destroyed++; }
	async clearData() { disk.cleared++; }
} }));
vi.mock('./deviceRecovery', () => ({ readDeviceRecovery: async () => [] }));
vi.mock('$lib/api/docs', () => ({ writeContent: vi.fn() }));
vi.mock('./docComments', () => ({ flushPositions: vi.fn() }));
const wire = vi.hoisted(() => ({ frames: [] as Record<string, any>[] }));
vi.mock('$lib/ws/state', () => ({ ws: { readyState: 1, send: (text: string) => wire.frames.push(JSON.parse(text)) } }));

let stop: (() => void) | null = null;
afterEach(() => {
	stop?.(); stop = null;
	threadWorkspaces.set({});
	wire.frames.length = 0;
	Object.assign(disk, { stored: [], destroyed: 0, cleared: 0 });
	vi.restoreAllMocks();
});

const lastOpen = () => wire.frames.findLast(frame => frame.type === 'doc_open')!;
/** The text a later open of this document, in this store, would read back. */
function onDisk(): string {
	const doc = new Y.Doc();
	for (const { name, update } of disk.stored) if (name === 'corsia-document:artifact:store') Y.applyUpdate(doc, update);
	const text = doc.getText('text').toString();
	doc.destroy();
	return text;
}

it.each([
	['no typed reason', { kind: 'cleanup_running', message: 'no' }],
	['a store that cannot be opened now', { kind: 'store_unavailable', title: 'Live editing is unavailable for this document.', message: 'Not right now.' }],
	['a failed setup', { kind: 'setup_failed', message: 'Document setup failed' }],
])('text typed while refused for %s is in the device copy, and stays there when a Retry finds the store damaged', async (_reason, error) => {
	vi.spyOn(console, 'error').mockImplementation(() => {});
	connectionState.set('connected'); stop = startLiveDocuments();
	openArtifactTab('thread', { path: '/documents/doc.md', name: 'doc.md', projectId: null, artifactId: 'artifact' } as never);
	const tab = get(threadWorkspaces)['thread'].tabs.at(-1)!;
	const opening = openLiveDocument({ instanceId: tab.instanceId, path: tab.path, name: 'doc.md', projectId: null, threadId: 'thread', artifactId: 'artifact' });
	const server = new Y.Doc(); server.getText('text').insert(0, 'server text');
	emit('doc_opened', { type: 'doc_opened', live: true, writable: true, artifact_id: 'artifact', store_id: 'store',
		request_id: lastOpen().request_id, update: encodeUpdate(Y.encodeStateAsUpdate(server)), vector: encodeUpdate(Y.encodeStateVector(server)) });
	server.destroy();
	const session = (await opening) as LiveDocumentSession;
	connectionState.set('disconnected');
	connectionState.set('connected');
	emit('doc_error', { type: 'doc_error', ...error, request_id: lastOpen().request_id });
	await vi.waitFor(() => expect(session.connection).toBe('refused'));
	expect(session.writable).toBe(true);
	expect(onDisk()).not.toContain('later ');

	session.text.insert(0, 'later ');
	await vi.waitFor(() => expect(onDisk()).toBe('later server text'));
	await vi.waitFor(() => expect(session.deviceSaved).toBe(true));

	const opens = wire.frames.filter(frame => frame.type === 'doc_open').length;
	reopenLiveSession(session);
	await vi.waitFor(() => expect(wire.frames.filter(frame => frame.type === 'doc_open').length).toBe(opens + 1));
	emit('doc_opened', { type: 'doc_opened', request_id: lastOpen().request_id, live: false, live_unavailable: 'store_damaged' });
	await vi.waitFor(() => expect(session.connection).toBe('refused'));
	expect(session.writable).toBe(false);
	expect(session.text.toString()).toBe('later server text');
	expect(onDisk()).toBe('later server text');
	expect([disk.destroyed, disk.cleared]).toEqual([0, 0]);
});
