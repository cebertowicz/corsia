import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import * as Y from 'yjs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { EditorView } from '@codemirror/view';
import DocViewerEditorSurface from '$lib/components/DocViewerEditorSurface.svelte';
import { headerLayout, type EmailDraftState } from '$lib/emailDraft';
import { emailDraftHeaders } from '$lib/stores/emailDraftHeaders';

/**
 * The amber lines above an email draft are for the moment before Send: an email that came after the one being answered,
 * and an entry the send would refuse. A sent reply is itself the newest email in its conversation (#4616).
 */
const { apiFetch } = vi.hoisted(() => ({ apiFetch: vi.fn() }));
vi.mock('$lib/api/request', () => ({ apiFetch }));

const TEXT = 'To: dana@example.com, priya.raman\nSubject: Re: Sign-ups\n\nEight so far.\n';
const at = TEXT.indexOf('priya.raman');
const header = { text: headerLayout(TEXT.split('\n')).text, recipients: [{ field: 'to' as const, text: 'priya.raman', from: at, to: at + 'priya.raman'.length, full: false }] };
const NEWER = 'Alex Kim wrote on Nov 5, after the email you’re replying to.';
const NOT_FULL = 'priya.raman isn’t a full email address.';
const answer = (body: unknown) => ({ ok: true, status: 200, json: async () => body });
const conversation = [
	{ id: 'm2', sender: 'Alex Kim <alex@example.com>', date: '2026-11-05T17:12:00Z', body: 'Eight so far.' },
	{ id: 'm1', sender: 'Dana Whitfield <dana@example.com>', date: '2026-11-04T17:12:00Z', body: 'How many sign-ups?' },
];

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let sendAnswer: string;
const lines = () => [...host.querySelectorAll('.email-loud:not(.over) li')].map((line) => line.textContent?.trim());
/** The lines that have faded but still hold their room, so the text below them stays where it is. */
const faded = () => [...host.querySelectorAll('.email-loud.over[aria-hidden="true"] li')].map((line) => line.textContent?.trim());
const press = (name: string) => { [...host.querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === name)!.click(); flushSync(); };

/** Opens a stored draft the way a load does: its record's state is known before its conversation is read. */
async function open(state: EmailDraftState) {
	emailDraftHeaders.set({ a: { id: 'd', state, header }, b: { id: 'e', state: 'sent', header } });
	const props = $state({
		docState: 'ready' as const, value: TEXT, liveText: null as Y.Text | null, typingAllowed: true, highlights: [], presence: [], scrollTo: null, readOnly: false, saveError: '', pendingSel: null, artifactId: 'a',
		onSave() {}, onSelect() {}, onAnchorFocus() {}, onEdit() {}, onLayout() {}, onStartComment() {}, onUseFile() {},
	});
	component = mount(DocViewerEditorSurface, { target: host, props });
	flushSync();
	await vi.waitFor(() => expect(host.textContent).toContain('In this conversation'));
	flushSync();
	return props;
}

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
	vi.spyOn(EditorView.prototype, 'coordsAtPos').mockReturnValue(null);
	apiFetch.mockReset().mockImplementation(async (url: string) => answer(url.endsWith('/context')
		? { status: 'ready', state: 'open', replied_to: 'm1', conversation, notes: [], attachments: [] }
		: { state: sendAnswer }));
});
afterEach(async () => {
	if (component) await unmount(component);
	component = null;
	host.remove();
	emailDraftHeaders.set({});
	vi.restoreAllMocks();
	vi.unstubAllGlobals();
});

describe('the amber lines above an email draft', () => {
	it('show while the draft is open', async () => {
		await open('open');
		expect(lines()).toEqual([NEWER, NOT_FULL]);
	});

	it.each(['sent', 'discarded', 'sending'] as const)('are not there when the stored draft is %s', async (state) => {
		await open(state);
		expect(host.querySelector('.email-loud')).toBeNull();
	});

	it('fade once the email is sent, and keep their room while the draft stays open', async () => {
		sendAnswer = 'sent';
		await open('open');
		press('Send now');
		expect(lines()).toEqual([NEWER, NOT_FULL]);
		await vi.waitFor(() => expect(host.querySelector('.email-send-bar')?.textContent?.trim()).toBe('Sent'));
		await vi.waitFor(() => expect(lines()).toEqual([]));
		expect(faded()).toEqual([NEWER, NOT_FULL]);
	});

	it('keep the room they had when the conversation is read again after the send', async () => {
		const props = await open('open');
		emailDraftHeaders.update((all) => ({ ...all, a: { ...all.a, state: 'sent' } }));
		flushSync();
		props.value = TEXT.replace('priya.raman', 'priya.raman, lee.moss');
		flushSync();
		expect(faded()).toEqual([NEWER, NOT_FULL]);
	});

	it('come back in the same room when the draft can be sent again', async () => {
		await open('open');
		const room = host.querySelector('.email-loud');
		emailDraftHeaders.update((all) => ({ ...all, a: { ...all.a, state: 'sending' } }));
		flushSync();
		expect(faded()).toEqual([NEWER, NOT_FULL]);
		emailDraftHeaders.update((all) => ({ ...all, a: { ...all.a, state: 'open' } }));
		flushSync();
		expect(lines()).toEqual([NEWER, NOT_FULL]);
		expect(host.querySelector('.email-loud')).toBe(room);
	});

	it('leave no room when the draft had none before it was sent', async () => {
		apiFetch.mockImplementation(async () => answer({ status: 'ready', state: 'open', replied_to: 'm2', conversation, notes: [], attachments: [] }));
		header.recipients[0].full = true;
		try {
			await open('open');
			expect(lines()).toEqual([]);
			emailDraftHeaders.update((all) => ({ ...all, a: { ...all.a, state: 'sent' } }));
			flushSync();
			expect(host.querySelector('.email-loud')).toBeNull();
		} finally { header.recipients[0].full = false; }
	});

	it('leave no room when the person comes back to the sent draft from another one', async () => {
		const props = await open('open');
		emailDraftHeaders.update((all) => ({ ...all, a: { ...all.a, state: 'sent' } }));
		flushSync();
		expect(faded()).toEqual([NEWER, NOT_FULL]);
		for (const id of ['b', 'a']) {
			props.artifactId = id;
			flushSync();
			expect(host.querySelector('.email-loud')).toBeNull();
		}
		await vi.waitFor(() => expect(host.textContent).toContain('In this conversation'));
		flushSync();
		expect(host.querySelector('.email-loud')).toBeNull();
	});

	it('leave with their draft when another draft takes its place', async () => {
		const props = await open('open');
		props.artifactId = 'b';
		flushSync();
		expect(host.querySelector('.email-loud')).toBeNull();
	});

	it('are the next draft’s own at once when that one is open too', async () => {
		const props = await open('open');
		const text = 'To: sam.ortiz\nSubject: Re: Chairs\n\nTwelve.\n';
		const from = text.indexOf('sam.ortiz');
		emailDraftHeaders.update((all) => ({ ...all, b: { id: 'e', state: 'open', header: { text: headerLayout(text.split('\n')).text, recipients: [{ field: 'to', text: 'sam.ortiz', from, to: from + 'sam.ortiz'.length, full: false }] } } }));
		flushSync();
		apiFetch.mockImplementation(() => new Promise(() => {}));
		props.artifactId = 'b'; props.value = text;
		flushSync();
		expect(lines()).toEqual(['sam.ortiz isn’t a full email address.']);
	});

	it('are gone at once when the next draft is open too and has none', async () => {
		const props = await open('open');
		expect(lines().length).toBeGreaterThan(0);
		const text = 'To: sam.ortiz@example.com\nSubject: Re: Chairs\n\nTwelve.\n';
		emailDraftHeaders.update((all) => ({ ...all, b: { id: 'e', state: 'open', header: { text: headerLayout(text.split('\n')).text, recipients: [] } } }));
		flushSync();
		apiFetch.mockImplementation(() => new Promise(() => {}));
		props.artifactId = 'b'; props.value = text;
		flushSync();
		expect(lines()).toEqual([]);
	});

	it('do not carry a refused entry to a draft whose header is not read yet', async () => {
		const props = await open('open');
		emailDraftHeaders.update((all) => ({ ...all, b: { id: 'e', state: 'open', header: { text: 'older', recipients: [] } } }));
		props.liveText = new Y.Doc().getText('t');
		flushSync();
		apiFetch.mockImplementation(() => new Promise(() => {}));
		props.artifactId = 'b';
		flushSync();
		expect(lines()).toEqual([]);
	});

	it('go when the server can’t confirm the send, as they are gone when that draft is opened again', async () => {
		sendAnswer = 'unconfirmed';
		await open('open');
		press('Send now');
		await vi.waitFor(() => expect(host.querySelector('.email-send-bar.unconfirmed')).not.toBeNull());
		await vi.waitFor(() => expect(lines()).toEqual([]));
		expect(get(emailDraftHeaders).a.state).toBe('sending');
	});

	it('stay when the send fails, because the draft can still be sent', async () => {
		sendAnswer = 'failed';
		await open('open');
		press('Send now');
		await vi.waitFor(() => expect(host.textContent).toContain('Couldn’t send.'));
		expect(lines()).toEqual([NEWER, NOT_FULL]);
		expect(faded()).toEqual([]);
	});
});
