import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { EditorView } from '@codemirror/view';
import * as Y from 'yjs';
import DocViewer from './DocViewer.svelte';
import { headerLayout, type EmailDraftState } from '$lib/emailDraft';
import { connectionState } from '$lib/stores/connection';
import { emit } from '$lib/ws/events';
import { encodeUpdate } from '$lib/stores/documentWire';
import { closeLiveDocument, liveDocumentBindings, startLiveDocuments } from '$lib/stores/liveDocuments';
import { clearDraft } from '$lib/stores/docSaveQueue';
import { emailDraftHeaders, sendsUnderWay } from '$lib/stores/emailDraftHeaders';

/**
 * A draft whose tab is closed and opened again while its send runs is loaded read-only, as the server holds it then.
 * What that load said has to go once the send ends (#5381).
 */
const api = vi.hoisted(() => ({ fetchContent: vi.fn(), writeContent: vi.fn(), fetchRevision: vi.fn(), fetchComments: vi.fn() }));
vi.mock('$lib/api/docs', async importOriginal => ({ ...await importOriginal<typeof import('$lib/api/docs')>(), ...api }));
const { apiFetch } = vi.hoisted(() => ({ apiFetch: vi.fn() }));
vi.mock('$lib/api/request', async importOriginal => ({ ...await importOriginal<typeof import('$lib/api/request')>(), apiFetch }));
const wire = vi.hoisted(() => ({ frames: [] as Record<string, any>[] }));
vi.mock('$lib/ws/state', () => ({ ws: { readyState: 1, send: (text: string) => wire.frames.push(JSON.parse(text)) } }));
vi.mock('$lib/stores/deviceDocument', () => ({ DeviceDocument: class {
	ready = Promise.resolve(); saved = true; error = '';
	destroy = async () => {};
	subscribe(listener: (copy: unknown) => void) { listener(this); return () => {}; }
} }));
vi.mock('$lib/stores/deviceRecovery', () => ({ readDeviceRecovery: async () => [] }));

const TEXT = 'To: dana@example.com\nSubject: Re: Sign-ups\n\nEight so far.\n';
const FAILED = 'Couldn\u2019t send. The email didn\u2019t leave, and the draft is kept.';
const target = { instanceId: 'draft-tab', path: '/documents/reply.md', name: 'reply.md', projectId: 'project', threadId: 'thread', artifactId: 'artifact' };
let component: ReturnType<typeof mount> | undefined;
let host: HTMLElement;
let stop: () => void;
let server: Y.Doc;
let answered: number;
let sends: ((response: unknown) => void)[];
/** The draft's state as the server holds it: any state but open makes it read-only. */
let held: EmailDraftState;

const reply = (body: unknown) => ({ ok: true, status: 200, json: async () => body });
const content = () => ({ text: TEXT, writable: held === 'open', artifact: { id: 'artifact' }, freshness: null,
	email_draft: { id: 'd', state: held, header: { text: headerLayout(TEXT.split('\n')).text, recipients: [] } } });
const opens = () => wire.frames.filter(frame => frame.type === 'doc_open');
const settle = async () => { await new Promise(done => setTimeout(done, 15)); flushSync(); };
/** Answers every live open asked so far, as the server would now. */
async function answerOpens() {
	for (; answered < opens().length; answered += 1) emit('doc_opened', { type: 'doc_opened', live: true, writable: held === 'open', artifact_id: 'artifact',
		store_id: 'store', request_id: opens()[answered].request_id, update: encodeUpdate(Y.encodeStateAsUpdate(server)), vector: encodeUpdate(Y.encodeStateVector(server)), pending: false, held: null });
	await settle();
}
function render() {
	host = document.createElement('div'); document.body.appendChild(host);
	component = mount(DocViewer, { target: host, props: { target } });
	flushSync();
}
async function open() { render(); await settle(); await answerOpens(); }
async function closeTab() { await unmount(component!); component = undefined; host.remove(); closeLiveDocument(target.instanceId); clearDraft(target); }
const editor = () => EditorView.findFromDOM(host.querySelector<HTMLElement>('.cm-editor')!)!;
const line = () => host.querySelector('.email-send-bar .bar-text')?.textContent?.trim();
const button = (name: string) => [...host.querySelectorAll<HTMLButtonElement>('.email-send-bar button')].find(b => b.textContent?.trim() === name);
async function press(name: string) { button(name)!.click(); await settle(); }
/** The mail service refuses: the server opens the draft again, then answers the send. */
async function refuse() { held = 'open'; sends.at(-1)!(reply({ state: 'failed' })); await settle(); }

beforeEach(() => {
	vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
	Range.prototype.getClientRects = vi.fn(() => [] as unknown as DOMRectList);
	Range.prototype.getBoundingClientRect = vi.fn(() => new DOMRect());
	vi.spyOn(EditorView.prototype, 'coordsAtPos').mockReturnValue(null);
	server = new Y.Doc(); server.getText('text').insert(0, TEXT);
	answered = 0; sends = []; held = 'open';
	connectionState.set('connected');
	stop = startLiveDocuments();
	api.fetchContent.mockImplementation(async () => content());
	api.fetchRevision.mockResolvedValue({ exists: true, writable: true, artifact_id: 'artifact', freshness: null });
	api.fetchComments.mockResolvedValue({ comments: [], feedback: { open_count: 0, owner_label: null, undelivered_batches: [] } });
	apiFetch.mockImplementation((url: string, init?: { method?: string }) => {
		if (init?.method === 'POST' && url.endsWith('/send')) { held = 'sending'; return new Promise(done => { sends.push(done); }); }
		return Promise.resolve(reply({ status: 'ready', state: held, target_version: 'v', read_at: 'r', conversation: [], notes: [], attachments: [], reviews: [] }));
	});
});
afterEach(async () => {
	if (component) await closeTab();
	stop();
	clearDraft(target);
	emailDraftHeaders.set({});
	sendsUnderWay.set(new Set());
	wire.frames.length = 0;
	server.destroy();
	vi.restoreAllMocks();
	vi.unstubAllGlobals();
	for (const mock of [...Object.values(api), apiFetch]) mock.mockReset();
});

describe('a draft opened again while its send is under way', () => {
	it('has a Retry that sends, once the send has failed', async () => {
		await open();
		await press('Send now');
		await closeTab();
		await open();
		expect(line()).toBe('Sending\u2026');
		await refuse();
		await answerOpens();
		expect(line()).toBe(FAILED);
		expect(host.textContent).not.toContain('Reconnecting');
		await press('Retry');
		expect(sends).toHaveLength(2);
		expect(line()).toBe('Sending\u2026');
	});

	it('is not left unconfirmed by a load that read the draft before the send failed', async () => {
		await open();
		await press('Send now');
		await closeTab();
		render();
		await settle();
		// The live open is still out, with the draft read as sending, when the send fails.
		const stale = opens().length;
		await refuse();
		held = 'sending';
		for (; answered < stale; answered += 1) emit('doc_opened', { type: 'doc_opened', live: true, writable: false, artifact_id: 'artifact', store_id: 'store',
			request_id: opens()[answered].request_id, update: encodeUpdate(Y.encodeStateAsUpdate(server)), vector: encodeUpdate(Y.encodeStateVector(server)), pending: false, held: null });
		held = 'open';
		await settle();
		await answerOpens();
		expect(get(emailDraftHeaders).artifact.state).toBe('open');
		expect(get(liveDocumentBindings)[target.instanceId].writable).toBe(true);
		expect(button('Send now') ?? button('Retry')).toBeTruthy();
		await press(button('Retry') ? 'Retry' : 'Send now');
		expect(sends).toHaveLength(2);
	});

	it('can be sent when it was left again before the send failed', async () => {
		await open();
		await press('Send now');
		await closeTab();
		await open();
		// Another document is shown in the pane; this tab stays open behind it.
		await unmount(component!); component = undefined; host.remove();
		await refuse();
		await open();
		expect(get(liveDocumentBindings)[target.instanceId].writable).toBe(true);
		await press('Send now');
		expect(sends).toHaveLength(2);
	});

	it('keeps the comment being written on it when the send ends', async () => {
		await open();
		await press('Send now');
		await closeTab();
		await open();
		editor().dispatch({ selection: { anchor: TEXT.indexOf('Eight'), head: TEXT.indexOf(' so far') } });
		await settle();
		host.querySelector<HTMLButtonElement>('.sel-comment')!.click();
		await settle();
		const box = document.querySelector<HTMLTextAreaElement>('.composer textarea')!;
		box.value = 'Is it nine now?'; box.dispatchEvent(new Event('input', { bubbles: true }));
		await refuse();
		await answerOpens();
		expect(line()).toBe(FAILED);
		expect(get(liveDocumentBindings)[target.instanceId].writable).toBe(true);
		expect(document.querySelector('.composer textarea')).toBe(box);
		expect(box.value).toBe('Is it nine now?');
	});

	it('stays read-only, with its text, when live editing is refused as the send ends', async () => {
		await open();
		await press('Send now');
		await closeTab();
		await open();
		const session = get(liveDocumentBindings)[target.instanceId];
		await refuse();
		for (; answered < opens().length; answered += 1) emit('doc_opened', { type: 'doc_opened', live: false, live_unavailable: 'store_damaged', request_id: opens()[answered].request_id });
		await settle();
		expect(editor().state.readOnly).toBe(true);
		expect(get(liveDocumentBindings)[target.instanceId]).toBe(session);
		expect(session.refusal?.code).toBe('store_damaged');
		expect(host.querySelector('.cm-content')?.textContent).toContain('Eight so far.');
	});

	it.each([
		['a server error', new Error('500 Internal Server Error')],
		['no connection', new TypeError('Failed to fetch')],
	])('stays on screen, and can be sent, when the read after the send fails with %s', async (_name, error) => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		await open();
		await press('Send now');
		await closeTab();
		await open();
		const shown = editor();
		api.fetchContent.mockRejectedValue(error);
		await refuse();
		await answerOpens();
		expect(host.textContent).not.toContain('Couldn\u2019t open');
		expect(editor()).toBe(shown);
		expect(shown.state.readOnly).toBe(false);
		expect(line()).toBe(FAILED);
		await press('Retry');
		expect(sends).toHaveLength(2);
	});

	it('says on the document why it is still read-only when neither the read nor the live editor answers', async () => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		await open();
		await press('Send now');
		await closeTab();
		await open();
		api.fetchContent.mockRejectedValue(new Error('500 Internal Server Error'));
		await refuse();
		for (; answered < opens().length; answered += 1) emit('doc_error', { type: 'doc_error', kind: 'internal', request_id: opens()[answered].request_id, message: 'no' });
		await settle();
		expect(editor().state.readOnly).toBe(true);
		expect(host.querySelector('.cm-content')?.textContent).toContain('Eight so far.');
		expect(line()).toBe(FAILED);
		expect(host.querySelector('.live-block')?.textContent).toContain('Live editing is unavailable for this document.');
		// The server's error may clear: the document's own Retry opens it again, however often it is refused.
		const again = () => [...host.querySelectorAll<HTMLButtonElement>('.live-block button')].find(button => button.textContent?.trim() === 'Retry');
		again()!.click();
		await settle();
		for (; answered < opens().length; answered += 1) emit('doc_error', { type: 'doc_error', kind: 'cleanup_running', request_id: opens()[answered].request_id, message: 'no' });
		await settle();
		again()!.click();
		await settle();
		await answerOpens();
		expect(host.querySelector('.live-block')).toBeNull();
		expect(editor().state.readOnly).toBe(false);
		await press('Retry');
		expect(sends).toHaveLength(2);
	});

	it('is not opened again by a send that ends after its tab was closed', async () => {
		await open();
		await press('Send now');
		await closeTab();
		await open();
		await closeTab();
		const before = api.fetchContent.mock.calls.length, asked = opens().length;
		await refuse();
		expect(api.fetchContent.mock.calls.length).toBe(before);
		expect(opens()).toHaveLength(asked);
		expect(get(liveDocumentBindings)).toEqual({});
	});

	it('is read once more when the send ends, and not again', async () => {
		await open();
		await press('Send now');
		const before = api.fetchContent.mock.calls.length;
		await closeTab();
		await open();
		await refuse();
		await answerOpens();
		await settle();
		expect(api.fetchContent.mock.calls.length).toBe(before + 2);
	});

	it('is not read again after a send it stayed open for', async () => {
		await open();
		await press('Send now');
		const before = api.fetchContent.mock.calls.length;
		await refuse();
		expect(line()).toBe(FAILED);
		expect(api.fetchContent.mock.calls.length).toBe(before);
	});
});
