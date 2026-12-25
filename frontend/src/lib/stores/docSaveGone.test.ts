import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as Y from 'yjs';

const mocks = vi.hoisted(() => ({ writeContent: vi.fn(), toast: vi.fn() }));
vi.mock('$lib/api/docs', () => ({ writeContent: mocks.writeContent }));
vi.mock('$lib/stores/docComments', () => ({ flushPositions: vi.fn() }));
vi.mock('$lib/stores/toast', () => ({ toasts: { show: mocks.toast } }));

import { docSaveBars } from './docSaveBars';
import { clearDraft, closeTabWithSaveGate, existingDraft, flushDraft, seedDraft, setDraftText } from './docSaveQueue';
import { GONE_READ_MS, type CloseFrom } from './docSaveGone';
import { liveDocumentBindings } from './liveDocuments';
import { LiveDocumentSession } from './liveDocumentSession';

const MESSAGE = 'Couldn’t save because this document was deleted. Your text stays here until you close it, so copy it to keep it.';
const doc = { instanceId: 'gone-tab', path: '/project/note.md', name: 'note.md', artifactId: 'artifact', projectId: null, threadId: null };
const refusal = (status: number, detail: unknown) => new Error(`${status} ${JSON.stringify({ detail })}`);
const gone = () => refusal(404, { code: 'no_such_file', message: MESSAGE });
const onClose = vi.fn(), onBringIntoView = vi.fn();
const close = (from?: CloseFrom) => closeTabWithSaveGate(doc, { onClose, onBringIntoView, from });
const wait = (ms: number) => vi.advanceTimersByTimeAsync(ms);
let hide = () => {};
function show() {
	const bar = document.createElement('div');
	bar.getBoundingClientRect = () => ({ top: 10, left: 10, right: 300, bottom: 300, width: 290, height: 290 }) as DOMRect;
	hide = docSaveBars.shown(doc.instanceId, bar);
}

beforeEach(() => {
	vi.useFakeTimers();
	vi.spyOn(console, 'error').mockImplementation(() => {});
	mocks.writeContent.mockReset().mockImplementation(async () => { throw gone(); });
	onClose.mockReset(); onBringIntoView.mockReset();
	docSaveBars.reset();
	seedDraft(doc, 'server text');
	setDraftText(doc, 'typed text');
});
afterEach(() => { clearDraft(doc); vi.restoreAllMocks(); vi.useRealTimers(); });

describe('closing a document whose file is gone', () => {
	it('closes on the first press of its own button once the refusal has been on screen long enough to read', async () => {
		show();
		await flushDraft(doc);
		expect(existingDraft(doc)).toMatchObject({ status: 'error', error: MESSAGE, failure: { code: 'no_such_file', generic: false } });
		await wait(GONE_READ_MS);
		expect(await close('tab')).toEqual({ closed: true });
		expect(onClose).toHaveBeenCalledOnce();
		expect(onBringIntoView).not.toHaveBeenCalled();
		expect(existingDraft(doc)).toBeUndefined();
	});

	it('keeps the text through a double press, then closes on a later one', async () => {
		show();
		expect(await Promise.all([close('tab'), close('tab')])).toEqual([{ closed: false }, { closed: false }]);
		await wait(GONE_READ_MS - 1);
		expect(await close('tab')).toEqual({ closed: false });
		expect(existingDraft(doc)?.editText).toBe('typed text');
		await wait(1);
		expect(await close('tab')).toEqual({ closed: true });
	});

	it('holds the first close of a tab whose refusal was never on screen, and the next one closes it', async () => {
		await flushDraft(doc);
		await wait(60_000);
		expect(await close('tab')).toEqual({ closed: false });
		expect(onBringIntoView).toHaveBeenCalledOnce();
		await wait(GONE_READ_MS);
		expect(await close('tab')).toEqual({ closed: true });
	});

	it('holds a close when the document has since gone behind another tab', async () => {
		show();
		await flushDraft(doc);
		await wait(GONE_READ_MS);
		hide();
		expect(await close('tab')).toEqual({ closed: false });
	});

	it('holds the first close from a list of tabs, which may cover the document, and closes on the next', async () => {
		show();
		await flushDraft(doc);
		await wait(60_000);
		expect(await close('list')).toEqual({ closed: false });
		expect(onBringIntoView).toHaveBeenCalledOnce();
		await wait(GONE_READ_MS);
		expect(await close('list')).toEqual({ closed: true });
	});

	it('never drops the text for a close nobody pressed, nor counts it as shown', async () => {
		show();
		await flushDraft(doc);
		await wait(60_000);
		expect(await close()).toEqual({ closed: false });
		await wait(60_000);
		expect(await close()).toEqual({ closed: false });
		expect(await close('list')).toEqual({ closed: false });
		expect(existingDraft(doc)?.editText).toBe('typed text');
	});

	it('saves and closes when the file is back', async () => {
		show();
		await flushDraft(doc);
		await wait(GONE_READ_MS);
		mocks.writeContent.mockReset().mockResolvedValue({ saved: true });
		expect(await close('tab')).toEqual({ closed: true });
		expect(mocks.writeContent).toHaveBeenCalledOnce();
		expect(mocks.writeContent.mock.calls[0][1]).toBe('typed text');
	});

	it.each([
		['the network', () => new TypeError('Failed to fetch')],
		['a file that moved', () => refusal(409, 'Couldn’t save: this document is at b.md.')],
		['a file that changed', () => refusal(409, { code: 'stale_base', message: 'Changed.' })],
		['an older server, which names no code', () => refusal(404, MESSAGE)],
		['a chat that is gone', () => refusal(404, 'Thread not found')],
	])('keeps the tab when this close failed for %s, however long the deletion was on screen', async (_name, failure) => {
		show();
		await flushDraft(doc);
		await wait(60_000);
		mocks.writeContent.mockImplementation(async () => { throw failure(); });
		expect(await close('tab')).toEqual({ closed: false });
		// The other failure replaced the refusal, so a deletion found again starts its own reading time.
		mocks.writeContent.mockImplementation(async () => { throw gone(); });
		expect(await close('tab')).toEqual({ closed: false });
		expect(existingDraft(doc)?.editText).toBe('typed text');
	});

	it('starts over when the text went back to what was saved', async () => {
		show();
		await flushDraft(doc);
		await wait(60_000);
		setDraftText(doc, 'server text');
		setDraftText(doc, 'typed again');
		expect(await close('tab')).toEqual({ closed: false });
	});
});

describe('closing a live document whose file is gone', () => {
	let session: LiveDocumentSession;
	let answers: boolean;
	beforeEach(() => {
		answers = true;
		const text = new Y.Doc();
		text.getText('text').insert(0, 'server text');
		session = new LiveDocumentSession({ doc: text, artifactId: 'artifact', storeId: 'store', writable: true, send: (frame) => {
			if (frame.type === 'doc_flush' && answers) queueMicrotask(() => session.handle({ type: 'doc_error', artifact_id: 'artifact',
				store_id: 'store', request_id: String(frame.request_id), kind: 'no_such_file', message: MESSAGE }));
			return true;
		} });
		session.connection = 'connected';
		liveDocumentBindings.set({ [doc.instanceId]: session });
		session.text.insert(0, 'typed ');
		setDraftText(doc, session.text.toString());
	});
	afterEach(() => { liveDocumentBindings.set({}); session.destroy(); session.doc.destroy(); });

	it('closes once the refusal has been read, by the same rule', async () => {
		show();
		await flushDraft(doc);
		expect(existingDraft(doc)?.failure?.code).toBe('no_such_file');
		expect(await close('tab')).toEqual({ closed: false });
		await wait(GONE_READ_MS);
		expect(await close('tab')).toEqual({ closed: true });
		expect(mocks.writeContent).not.toHaveBeenCalled();
	});

	it('keeps the tab when the connection drops during the close, though the old refusal had been read', async () => {
		show();
		await flushDraft(doc);
		await wait(60_000);
		answers = false;
		const closing = close('tab');
		await wait(0);
		session.disconnected();
		expect(await closing).toEqual({ closed: false });
		expect(existingDraft(doc)).toMatchObject({ status: 'dirty', editText: 'typed server text' });
	});
});
