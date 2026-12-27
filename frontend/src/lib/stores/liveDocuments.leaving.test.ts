import { afterEach, describe, expect, it, vi } from 'vitest';
import * as Y from 'yjs';
import { writeContent } from '$lib/api/docs';
import { emit } from '$lib/ws/events';
import { connectionState } from './connection';
import { clearDraft, flushDraft, seedDraft, setDraftText } from './docSaveQueue';
import { encodeUpdate } from './documentWire';
import { closeLiveDocument, openLiveDocument, startLiveDocuments } from './liveDocuments';
import type { LiveDocumentSession } from './liveDocumentSession';

vi.mock('./deviceDocument', () => ({ DeviceDocument: class {
	ready = Promise.resolve(); saved = true; error = '';
	destroy = async () => {};
	subscribe(listener: (copy: unknown) => void) { listener(this); return () => {}; }
} }));
vi.mock('./deviceRecovery', () => ({ readDeviceRecovery: async () => [] }));
vi.mock('$lib/api/docs', () => ({ writeContent: vi.fn() }));
vi.mock('./docComments', () => ({ flushPositions: vi.fn() }));
const wire = vi.hoisted(() => ({ frames: [] as Record<string, any>[] }));
vi.mock('$lib/ws/state', () => ({ ws: { readyState: 1, send: (text: string) => wire.frames.push(JSON.parse(text)) } }));

const target = { instanceId: 'tab', path: '/documents/notes.txt', name: 'notes.txt', projectId: null, threadId: 'thread', artifactId: null };
let stop: (() => void) | null = null;

/** Whether leaving the page now asks the person first. */
function leavingAsks(): boolean {
	const event = new Event('beforeunload', { cancelable: true });
	window.dispatchEvent(event);
	return event.defaultPrevented;
}

/** Opens the tab's document and answers with the server's frame. */
function open(answer: Record<string, unknown>) {
	const opening = openLiveDocument(target);
	const request = wire.frames.findLast(frame => frame.type === 'doc_open')!;
	emit('doc_opened', { type: 'doc_opened', request_id: request.request_id, ...answer });
	return opening;
}

/** A document the server opens without live editing, as it does for a skill or context file. */
async function openWithoutLiveEditing() {
	connectionState.set('connected'); stop = startLiveDocuments();
	await open({ live: false });
	seedDraft(target, 'file text');
}

afterEach(() => {
	clearDraft(target);
	closeLiveDocument(target.instanceId);
	stop?.(); stop = null;
	wire.frames.length = 0;
	vi.mocked(writeContent).mockReset();
});

describe('leaving the page with a document that has no live editing', () => {
	it('asks while typed text has not been saved yet', async () => {
		await openWithoutLiveEditing();
		expect(leavingAsks()).toBe(false);
		setDraftText(target, 'file text, typed');
		expect(leavingAsks()).toBe(true);
	});

	it('asks after a save failed, and stops asking once the text is saved', async () => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		await openWithoutLiveEditing();
		setDraftText(target, 'file text, typed');
		vi.mocked(writeContent).mockRejectedValueOnce(new Error('read-only'));
		expect(await flushDraft(target)).toBe(false);
		expect(leavingAsks()).toBe(true);
		vi.mocked(writeContent).mockResolvedValueOnce({} as Awaited<ReturnType<typeof writeContent>>);
		expect(await flushDraft(target)).toBe(true);
		expect(leavingAsks()).toBe(false);
	});

	it('asks while an older save is on its way, even with the text put back, until the file has that text', async () => {
		await openWithoutLiveEditing();
		const writes: Array<() => void> = [];
		vi.mocked(writeContent).mockImplementation(() => new Promise(done => {
			writes.push(() => done({} as Awaited<ReturnType<typeof writeContent>>));
		}));
		setDraftText(target, 'file text, typed');
		const saving = flushDraft(target);
		await vi.waitFor(() => expect(writes).toHaveLength(1));
		setDraftText(target, 'file text');
		expect(leavingAsks()).toBe(true);
		writes[0]();
		await vi.waitFor(() => expect(writes).toHaveLength(2));
		expect(vi.mocked(writeContent).mock.calls[1][1]).toBe('file text');
		expect(leavingAsks()).toBe(true);
		writes[1]();
		expect(await saving).toBe(true);
		expect(leavingAsks()).toBe(false);
	});

	it('does not ask about text the person let go by closing its tab', async () => {
		await openWithoutLiveEditing();
		setDraftText(target, 'file text, typed');
		clearDraft(target);
		expect(leavingAsks()).toBe(false);
	});
});

it('leaves a live document to its own rule: text kept on this device does not ask', async () => {
	connectionState.set('connected'); stop = startLiveDocuments();
	const server = new Y.Doc(); server.getText('text').insert(0, 'server text');
	const session = await open({ live: true, writable: true, artifact_id: 'artifact', store_id: 'store',
		update: encodeUpdate(Y.encodeStateAsUpdate(server)), vector: encodeUpdate(Y.encodeStateVector(server)) }) as LiveDocumentSession;
	server.destroy();
	seedDraft(target, session.text.toString());
	session.text.insert(0, 'local ');
	setDraftText(target, session.text.toString());
	expect(session.durability.clean).toBe(false);
	expect(leavingAsks()).toBe(false);
});
