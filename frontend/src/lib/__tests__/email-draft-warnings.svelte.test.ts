import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import type * as Y from 'yjs';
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
const list = () => host.querySelector('.email-loud');
const lines = () => [...host.querySelectorAll('.email-loud li')].map((line) => line.textContent?.trim());
const press = (name: string) => { [...host.querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === name)!.click(); flushSync(); };
const store = (state: EmailDraftState) => { emailDraftHeaders.update((all) => ({ ...all, a: { ...all.a, state } })); flushSync(); };
const conversationRead = async () => { await vi.waitFor(() => expect(host.textContent).toContain('In this conversation')); flushSync(); };

/** Shows a stored draft the way a load does: its record's state is known before its conversation is read. */
function show(state: EmailDraftState) {
	emailDraftHeaders.set({ a: { id: 'd', state, header }, b: { id: 'e', state: 'sent', header } });
	const props = $state({
		docState: 'ready' as const, value: TEXT, liveText: null as Y.Text | null, typingAllowed: true, highlights: [], presence: [], scrollTo: null, readOnly: false, saveError: '', pendingSel: null, artifactId: 'a',
		onSave() {}, onSelect() {}, onAnchorFocus() {}, onEdit() {}, onLayout() {}, onStartComment() {}, onUseFile() {},
	});
	component = mount(DocViewerEditorSurface, { target: host, props });
	flushSync();
	return props;
}
async function open(state: EmailDraftState) {
	const props = show(state);
	await conversationRead();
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
	it('show on a draft that can still be sent', async () => {
		await open('open');
		expect(lines()).toEqual([NEWER, NOT_FULL]);
	});

	it.each(['sent', 'discarded'] as const)('are never there on a draft opened after it was %s', async (state) => {
		show(state);
		expect(list()).toBeNull();
		await conversationRead();
		expect(list()).toBeNull();
	});

	it('are gone when the person comes back to the draft after sending it', async () => {
		const props = await open('open');
		store('sent');
		for (const id of ['b', 'a']) {
			props.artifactId = id;
			flushSync();
			expect(list()).toBeNull();
		}
		await conversationRead();
		expect(list()).toBeNull();
	});

	// The lines stand above the text, so one that comes or goes would move what the person is reading.
	it.each(['sent', 'failed', 'unconfirmed'])('do not change while the draft stays open and its send ends as %s', async (ending) => {
		sendAnswer = ending;
		await open('open');
		const before = list();
		press('Send now');
		await vi.waitFor(() => expect(host.textContent).not.toContain('Sending…'));
		await vi.waitFor(() => expect(get(emailDraftHeaders).a.state).toBe({ sent: 'sent', failed: 'open', unconfirmed: 'sending' }[ending]));
		flushSync();
		expect(list()).toBe(before);
		expect(lines()).toEqual([NEWER, NOT_FULL]);
	});

	it('do not change when a draft opened during its send can be sent again', async () => {
		await open('sending');
		const before = list();
		expect(lines()).toEqual([NEWER, NOT_FULL]);
		store('open');
		expect(list()).toBe(before);
		expect(lines()).toEqual([NEWER, NOT_FULL]);
	});
});
