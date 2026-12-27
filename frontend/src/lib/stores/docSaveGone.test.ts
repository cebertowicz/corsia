import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as Y from 'yjs';

const mocks = vi.hoisted(() => ({ writeContent: vi.fn(), toast: vi.fn() }));
vi.mock('$lib/api/docs', () => ({ writeContent: mocks.writeContent }));
vi.mock('$lib/stores/docComments', () => ({ flushPositions: vi.fn() }));
vi.mock('$lib/stores/toast', () => ({ toasts: { show: mocks.toast } }));

import { docSaveBars } from './docSaveBars';
import { docSaveDrafts } from './docSaveDrafts';
import { toasts } from './toast';
import { clearDraft, closeTabWithSaveGate, existingDraft, flushDraft, seedDraft, setDraftText } from './docSaveQueue';
import { GONE_READ_MS, readsGoneRefusal } from './docSaveGone';
import { liveDocumentBindings } from './liveDocuments';
import { LiveDocumentSession } from './liveDocumentSession';

const MESSAGE = 'Couldn’t save because this document was deleted. Your text stays here until you close it, so copy it to keep it.';
const doc = { instanceId: 'gone-tab', path: '/project/note.md', name: 'note.md', artifactId: 'artifact', projectId: null, threadId: null };
const refusal = (status: number, detail: unknown) => new Error(`${status} ${JSON.stringify({ detail })}`);
const gone = () => refusal(404, { code: 'no_such_file', message: MESSAGE });
const onClose = vi.fn(), onBringIntoView = vi.fn();
const close = (pressed = true) => closeTabWithSaveGate(doc, { onClose, onBringIntoView, pressed });
const wait = (ms: number) => vi.advanceTimersByTimeAsync(ms);
/** The first look comes one interval after the message appears, and the reading time runs from that look. */
const READ = GONE_READ_MS + 200;
const message = document.createElement('div');
let inFront: Element | null = message;
let hide = () => {};
/** Draws the message as the viewer does: only while the draft's save has failed. */
function show() {
	let drawn: ReturnType<typeof readsGoneRefusal> | undefined;
	const stop = docSaveDrafts.subscribe((all) => {
		const up = all[doc.instanceId]?.status === 'error';
		if (up && !drawn) drawn = readsGoneRefusal(message, { key: doc.instanceId, message: MESSAGE });
		else if (!up && drawn) { drawn.destroy(); drawn = undefined; }
	});
	hide = () => { stop(); drawn?.destroy(); hide = () => {}; };
}

beforeEach(() => {
	vi.useFakeTimers();
	vi.spyOn(console, 'error').mockImplementation(() => {});
	mocks.writeContent.mockReset().mockImplementation(async () => { throw gone(); });
	onClose.mockReset(); onBringIntoView.mockReset();
	docSaveBars.reset();
	inFront = message;
	message.scrollIntoView = vi.fn();
	message.getBoundingClientRect = () => ({ top: 10, left: 10, right: 300, bottom: 300, width: 290, height: 290 }) as DOMRect;
	document.elementFromPoint = () => inFront;
	seedDraft(doc, 'server text');
	setDraftText(doc, 'typed text');
});
afterEach(() => { hide(); clearDraft(doc); vi.restoreAllMocks(); vi.useRealTimers(); });

describe('closing a document whose file is gone', () => {
	it('closes on the first press of its own button once the refusal has been on screen long enough to read', async () => {
		show();
		await flushDraft(doc);
		expect(existingDraft(doc)).toMatchObject({ status: 'error', error: MESSAGE, failure: { code: 'no_such_file', generic: false } });
		await wait(READ);
		expect(await close()).toEqual({ closed: true });
		expect(onClose).toHaveBeenCalledOnce();
		expect(onBringIntoView).not.toHaveBeenCalled();
		expect(existingDraft(doc)).toBeUndefined();
	});

	it('keeps the text through a double press, then closes on a later one', async () => {
		show();
		expect(await Promise.all([close(), close()])).toEqual([{ closed: false }, { closed: false }]);
		await wait(GONE_READ_MS - 1);
		expect(await close()).toEqual({ closed: false });
		expect(existingDraft(doc)?.editText).toBe('typed text');
		await wait(READ);
		expect(await close()).toEqual({ closed: true });
	});

	it('holds the first close of a tab whose refusal was never drawn, and closes once it was drawn and read', async () => {
		await flushDraft(doc);
		await wait(60_000);
		expect(await close()).toEqual({ closed: false });
		expect(onBringIntoView).toHaveBeenCalledOnce();
		show();
		await wait(READ);
		expect(message.scrollIntoView).toHaveBeenCalledOnce();
		expect(await close()).toEqual({ closed: true });
	});

	it.each([
		['something drawn over it, such as an image of the document', () => { inFront = document.body; }, () => { inFront = message; }],
		['nothing drawn at its place, as when it is hidden', () => { inFront = null; }, () => { inFront = message; }],
		['another browser tab', () => { vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden'); }, () => { vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible'); }],
		['being scrolled off the screen', () => { message.getBoundingClientRect = () => ({ top: 5000, left: 10, right: 300, bottom: 5290, width: 290, height: 290 }) as DOMRect; inFront = null; },
			() => { message.getBoundingClientRect = () => ({ top: 10, left: 10, right: 300, bottom: 300, width: 290, height: 290 }) as DOMRect; inFront = message; }],
	])('does not count time the refusal was out of sight behind %s', async (_name, cover, uncover) => {
		show();
		cover();
		await flushDraft(doc);
		await wait(60_000);
		expect(await close()).toEqual({ closed: false });
		expect(existingDraft(doc)?.editText).toBe('typed text');
		uncover();
		await wait(READ);
		expect(await close()).toEqual({ closed: true });
	});

	it('counts nothing while the browser tab is hidden, a toast included', async () => {
		show();
		await flushDraft(doc);
		await close();
		vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
		const toast = vi.mocked(toasts.show).mockClear();
		await wait(60_000);
		expect(toast).not.toHaveBeenCalled();
		expect(await close()).toEqual({ closed: false });
	});

	it('says why once in a toast when something still covers the message after a held close, and closes after that', async () => {
		show();
		await flushDraft(doc);
		const toast = vi.mocked(toasts.show).mockClear();
		inFront = document.body;
		await close();
		toast.mockClear();
		await wait(5_000);
		expect(toast).toHaveBeenCalledExactlyOnceWith(MESSAGE, 'error');
		expect(await close()).toEqual({ closed: true });
	});

	it('shows no toast when a held close leaves the message in front', async () => {
		show();
		await flushDraft(doc);
		await close();
		const toast = vi.mocked(toasts.show).mockClear();
		await wait(5_000);
		expect(toast).not.toHaveBeenCalled();
	});

	it('needs the reading time without a break', async () => {
		show();
		await flushDraft(doc);
		await wait(800);
		inFront = document.body;
		await wait(400);
		inFront = message;
		await wait(800);
		expect(await close()).toEqual({ closed: false });
	});

	it('still knows the refusal was read after the person goes to another tab', async () => {
		show();
		await flushDraft(doc);
		await wait(READ);
		hide();
		expect(await close()).toEqual({ closed: true });
	});

	it('never drops the text for a close nobody pressed', async () => {
		show();
		await flushDraft(doc);
		await wait(60_000);
		expect(await close(false)).toEqual({ closed: false });
		expect(existingDraft(doc)?.editText).toBe('typed text');
	});

	it('saves and closes when the file is back', async () => {
		show();
		await flushDraft(doc);
		await wait(READ);
		mocks.writeContent.mockReset().mockResolvedValue({ saved: true });
		expect(await close()).toEqual({ closed: true });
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
		expect(await close()).toEqual({ closed: false });
		// The other failure replaced the refusal, so a deletion found again starts its own reading time.
		mocks.writeContent.mockImplementation(async () => { throw gone(); });
		expect(await close()).toEqual({ closed: false });
		expect(existingDraft(doc)?.editText).toBe('typed text');
	});

	it('keeps the text when the person typed again, until the refusal of that text has been up long enough', async () => {
		show();
		await flushDraft(doc);
		await wait(60_000);
		// Typing hides the message, and the close comes right after the last key.
		setDraftText(doc, 'typed text and more');
		expect(await close()).toEqual({ closed: false });
		expect(existingDraft(doc)?.editText).toBe('typed text and more');
		await wait(READ);
		expect(await close()).toEqual({ closed: true });
	});

	it('counts only the refusal now up, not one that flashed between two bursts of typing', async () => {
		show();
		await flushDraft(doc);
		setDraftText(doc, 'typed text and more');
		await wait(60_000);
		setDraftText(doc, 'typed text and still more');
		await wait(700);
		expect(existingDraft(doc)).toMatchObject({ status: 'error', failure: { code: 'no_such_file' } });
		expect(await close()).toEqual({ closed: false });
		expect(existingDraft(doc)?.editText).toBe('typed text and still more');
	});

	it('holds a close again when the person typed after reading, until they have read it for the new text', async () => {
		show();
		expect(await close()).toEqual({ closed: false });
		await wait(60_000);
		setDraftText(doc, 'typed text and more');
		expect(await close()).toEqual({ closed: false });
		expect(existingDraft(doc)?.editText).toBe('typed text and more');
		await wait(READ);
		expect(await close()).toEqual({ closed: true });
	});


	it('keeps what was typed while the close was still saving', async () => {
		show();
		await flushDraft(doc);
		await wait(60_000);
		mocks.writeContent.mockImplementation(() => new Promise((_resolve, reject) => { setTimeout(() => reject(gone()), 50); }));
		const closing = close();
		await wait(10);
		setDraftText(doc, 'typed text and more');
		await wait(200);
		expect(await closing).toEqual({ closed: false });
		expect(existingDraft(doc)?.editText).toBe('typed text and more');
	});

	it('does not count the time a slow retry of the same text hid the refusal', async () => {
		show();
		await flushDraft(doc);
		await wait(100);
		mocks.writeContent.mockImplementationOnce(() => new Promise((_resolve, reject) => { setTimeout(() => reject(gone()), 10_000); }));
		const retry = flushDraft(doc);
		await wait(10_000);
		await retry;
		expect(await close()).toEqual({ closed: false });
		expect(existingDraft(doc)?.editText).toBe('typed text');
		await wait(READ);
		expect(await close()).toEqual({ closed: true });
	});



	it('starts over when the text went back to what was saved', async () => {
		show();
		await flushDraft(doc);
		await wait(60_000);
		setDraftText(doc, 'server text');
		setDraftText(doc, 'typed again');
		expect(await close()).toEqual({ closed: false });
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
		expect(await close()).toEqual({ closed: false });
		await wait(READ);
		expect(await close()).toEqual({ closed: true });
		expect(mocks.writeContent).not.toHaveBeenCalled();
	});

	it('keeps the tab when the connection drops during the close, though the old refusal had been read', async () => {
		show();
		await flushDraft(doc);
		await wait(60_000);
		answers = false;
		const closing = close();
		await wait(0);
		session.disconnected();
		expect(await closing).toEqual({ closed: false });
		expect(existingDraft(doc)).toMatchObject({ status: 'dirty', editText: 'typed server text' });
	});

	it('counts the refusal again once a lost connection is back', async () => {
		show();
		await flushDraft(doc);
		await wait(60_000);
		answers = false;
		const closing = close();
		await wait(0);
		session.disconnected();
		await closing;
		await wait(60_000);
		session.connection = 'connected';
		answers = true;
		await flushDraft(doc);
		expect(existingDraft(doc)).toMatchObject({ status: 'error', failure: { code: 'no_such_file' } });
		expect(await close()).toEqual({ closed: false });
	});
});
