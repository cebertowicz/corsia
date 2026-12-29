import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { EditorView } from '@codemirror/view';
import DocViewerEditorSurface from '$lib/components/DocViewerEditorSurface.svelte';
import { EMAIL_DRAFT_SETTLED, headerLayout, type EmailDraftInfo, type EmailDraftState } from '$lib/emailDraft';
import { emailDraftHeaders, noteDocumentLoad, sendsUnderWay } from '$lib/stores/emailDraftHeaders';

/**
 * Send now and Don't send belong to the draft they were pressed on. The pane keeps one document surface and swaps the
 * document in it, so a person can open draft b while draft a's action is still under way (#5381).
 */
const { apiFetch } = vi.hoisted(() => ({ apiFetch: vi.fn() }));
vi.mock('$lib/api/request', () => ({ apiFetch }));

const UNCONFIRMED = 'Couldn\u2019t confirm the email left. Check your Sent mail. If it isn\u2019t there, ask the agent for a new draft.';
const TEXT_A = 'To: dana@example.com\nSubject: Re: Sign-ups\n\nEight so far.\n';
const TEXT_B = 'To: sam@example.com\nSubject: Re: Chairs\n\nNot finished yet\n';
const header = (text: string) => ({ text: headerLayout(text.split('\n')).text, recipients: [] });
const reply = (body: unknown, status = 200) => ({ ok: status === 200, status, json: async () => body });
const context = (state: string, version: string) => reply({ status: 'ready', state, target_version: version, read_at: `read-${version}`, conversation: [], notes: [], attachments: [] });
const settle = async () => { await new Promise((done) => setTimeout(done, 10)); flushSync(); };

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let answer: (response: unknown) => void;
let serverState: Record<string, string>;
const press = (name: string) => { [...host.querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === name)!.click(); flushSync(); };
const actions = () => apiFetch.mock.calls.filter(([, init]) => init?.method === 'POST').map(([url, init]) => ({ url, body: init.body ? JSON.parse(init.body) : null }));
const bar = () => host.querySelector('.email-send-bar')!;
const line = () => bar().querySelector('.bar-text')!.textContent!.trim();
/** What a document load does with the draft's state it read (docViewerApplyContent). */
const load = (id: string, state: string) => { noteDocumentLoad(id, { ...get(emailDraftHeaders)[id], state } as EmailDraftInfo); flushSync(); };
const states = () => { const all = get(emailDraftHeaders); return { a: all.a.state, b: all.b.state }; };

async function openA(onFlush: () => Promise<boolean> = async () => true, activity: { settled?: (id: string) => void; state?: EmailDraftState } = {}) {
	emailDraftHeaders.set({ a: { id: 'd', state: activity.state ?? 'open', header: header(TEXT_A) }, b: { id: 'e', state: 'open', header: header(TEXT_B) } });
	const props = $state({
		docState: 'ready' as const, value: TEXT_A, typingAllowed: true, highlights: [], presence: [], scrollTo: null, readOnly: false, saveError: '', pendingSel: null, artifactId: 'a',
		onFlush, onSave() {}, onSelect() {}, onAnchorFocus() {}, onEdit() {}, onLayout() {}, onStartComment() {}, onUseFile() {},
	});
	component = mount(DocViewerEditorSurface, { target: host, props, context: new Map(activity.settled ? [[EMAIL_DRAFT_SETTLED, activity.settled]] : []) });
	flushSync();
	await settle();
	const to = async (id: string, text: string) => { props.artifactId = id; props.value = text; flushSync(); await settle(); };
	return { toB: () => to('b', TEXT_B), toA: () => to('a', TEXT_A) };
}

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	serverState = { a: 'open', b: 'open' };
	vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
	vi.spyOn(EditorView.prototype, 'coordsAtPos').mockReturnValue(null);
	apiFetch.mockReset().mockImplementation((url: string, init?: { method?: string }) => init?.method === 'POST'
		? new Promise((done) => { answer = done; })
		: Promise.resolve(context(serverState[url.split('/')[3]], `version-${url.split('/')[3]}`)));
});
afterEach(async () => {
	if (component) await unmount(component);
	component = null;
	host.remove();
	emailDraftHeaders.set({});
	sendsUnderWay.set(new Set());
	vi.restoreAllMocks();
	vi.unstubAllGlobals();
});

describe('an email draft action when another draft is opened before it finishes', () => {
	it('sends the draft it was pressed on, as it was shown at the click', async () => {
		let saved!: (ok: boolean) => void;
		const { toB } = await openA(() => new Promise((done) => { saved = done; }));
		press('Send now');
		await toB();
		expect(actions()).toEqual([]);
		saved(true);
		await settle();
		expect(actions()).toEqual([{ url: '/api/email-drafts/a/send', body: { text: TEXT_A, target_version: 'version-a', read_at: 'read-version-a' } }]);
	});

	it('sends nothing when the save it waited for fails', async () => {
		let saved!: (ok: boolean) => void;
		const { toB } = await openA(() => new Promise((done) => { saved = done; }));
		press('Send now');
		await toB();
		saved(false);
		await settle();
		expect(actions()).toEqual([]);
		expect(states()).toEqual({ a: 'open', b: 'open' });
	});

	it.each([['sent', 'sent'], ['sending', 'sending'], ['unconfirmed', 'sending'], ['failed', 'open']])('records a send answered %s on its own draft, as %s', async (answered, stored) => {
		const { toB } = await openA();
		press('Send now');
		await settle();
		await toB();
		answer(reply({ state: answered }));
		await settle();
		expect(states()).toEqual({ a: stored, b: 'open' });
		expect(host.querySelector('.email-send-bar')?.textContent).toContain('Send now');
	});

	it('still says the send couldn\u2019t be confirmed, and offers no second send, on coming back to that draft', async () => {
		const { toB, toA } = await openA();
		press('Send now');
		await settle();
		await toB();
		answer(reply({ state: 'unconfirmed' }));
		await settle();
		await toA();
		const bar = host.querySelector('.email-send-bar')!;
		expect(bar.textContent).toContain('Couldn\u2019t confirm the email left.');
		expect(bar.textContent).not.toContain('Send now');
	});

	it('says the same when neither the send nor the read of its state gets an answer', async () => {
		const { toB, toA } = await openA();
		press('Send now');
		await settle();
		await toB();
		delete serverState.a;
		answer(reply({}, 500));
		await settle();
		expect(states()).toEqual({ a: 'sending', b: 'open' });
		await toA();
		const bar = host.querySelector('.email-send-bar')!;
		expect(bar.textContent).toContain('Couldn\u2019t confirm the email left.');
		expect(bar.textContent).not.toContain('Send now');
	});

	it.each([['unconfirmed', 'Couldn\u2019t confirm the email left.'], ['sent', 'Sent'], ['discarded', 'Not sent.']])('shows the answer %s when it comes after the person is back on that draft', async (answered, line) => {
		const { toB, toA } = await openA();
		if (answered === 'discarded') press('Don\u2019t send');
		press(answered === 'discarded' ? 'Don\u2019t send' : 'Send now');
		await settle();
		await toB();
		await toA();
		answer(reply({ state: answered }));
		await settle();
		const bar = host.querySelector('.email-send-bar')!;
		expect(bar.textContent).toContain(line);
		expect(bar.textContent).not.toContain('Send now');
	});

	// A load while the send is under way reads the draft as claimed; the server opens it again when the send fails.
	it.each([['before', true], ['after', false]])('says the email didn\u2019t leave when the send fails %s the bar read it as under way', async (_when, answeredFirst) => {
		const { toB, toA } = await openA();
		press('Send now');
		await settle();
		await toB();
		load('a', 'sending');
		if (answeredFirst) { answer(reply({ state: 'failed' })); await settle(); }
		await toA();
		if (!answeredFirst) {
			expect(line()).toBe('Sending\u2026');
			answer(reply({ state: 'failed' }));
			await settle();
			expect(bar().textContent).toContain('Couldn\u2019t send. The email didn\u2019t leave, and the draft is kept.');
			expect(bar().textContent).toContain('Retry');
		} else expect(bar().textContent).toContain('Send now');
		expect(states()).toEqual({ a: 'open', b: 'open' });
	});

	it('offers the send again when a load after no answer at all finds the draft open', async () => {
		const { toB, toA } = await openA();
		press('Send now');
		await settle();
		await toB();
		delete serverState.a;
		answer(reply({}, 500));
		await settle();
		await toA();
		expect(bar().textContent).toContain('Couldn\u2019t confirm the email left.');
		load('a', 'open');
		await settle();
		expect(bar().textContent).toContain('Couldn\u2019t send. The email didn\u2019t leave, and the draft is kept.');
		expect(bar().textContent).toContain('Retry');
	});

	it.each([['sent', 'Sent'], ['discarded', 'Not sent. This draft is marked as not to send.']])('keeps a draft the server said is %s when an earlier send then gets no answer', async (known, shown) => {
		const { toB, toA } = await openA();
		press('Send now');
		await settle();
		await toB();
		load('a', known);
		await toA();
		expect(line()).toBe(shown);
		delete serverState.a;
		answer(reply({}, 500));
		await settle();
		expect(states()).toEqual({ a: known, b: 'open' });
		expect(line()).toBe(shown);
	});

	it.each([['no answer', {}, 500], ['a failure', { state: 'failed' }, 200]])('shows Sent on a bar that never left when its own send gets %s after a load read it as sent', async (_what, body, status) => {
		await openA();
		press('Send now');
		await settle();
		load('a', 'sent');
		delete serverState.a;
		answer(reply(body, status));
		await settle();
		expect(states()).toEqual({ a: 'sent', b: 'open' });
		expect(line()).toBe('Sent');
	});

	const FAILED = 'Couldn\u2019t send. The email didn\u2019t leave, and the draft is kept.';
	it.each([
		['sent', { state: 'sent' }, 200, 'Sent'], ['unconfirmed', { state: 'unconfirmed' }, 200, UNCONFIRMED], ['failed', { state: 'failed' }, 200, FAILED],
		['refused', { detail: { state: 'newer', message: 'A newer email came in.' } }, 409, FAILED],
	])('says Sending on coming back while the send is under way, offers no second one, and then says how it ended: %s', async (_how, body, status, shown) => {
		const { toB, toA } = await openA();
		press('Send now');
		await settle();
		await toB();
		await toA();
		expect(line()).toBe('Sending\u2026');
		expect(bar().querySelectorAll('button')).toHaveLength(0);
		answer(reply(body, status));
		await settle();
		expect(line()).toBe(shown);
		expect(get(sendsUnderWay).size).toBe(0);
	});

	it('names the addresses that didn\u2019t get it on coming back, during the send and after it', async () => {
		const { toB, toA } = await openA();
		press('Send now');
		await settle();
		await toB();
		await toA();
		answer(reply({ state: 'sent', not_delivered_to: ['lee@example.com'] }));
		await settle();
		expect(line()).toBe('Sent. lee@example.com didn\u2019t get it.');
		await toB();
		load('a', 'sent');
		await toA();
		expect(line()).toBe('Sent. lee@example.com didn\u2019t get it.');
	});

	it('says Sending while the last edit is still being saved, and that nothing left when that save fails', async () => {
		let saved!: (ok: boolean) => void;
		const { toB, toA } = await openA(() => new Promise((done) => { saved = done; }));
		press('Send now');
		await toB();
		await toA();
		expect(line()).toBe('Sending\u2026');
		saved(false);
		await settle();
		expect(actions()).toEqual([]);
		expect(line()).toBe(FAILED);
	});

	it('keeps the refusal\u2019s own line on a bar that never left', async () => {
		await openA();
		press('Send now');
		await settle();
		load('a', 'sending');
		answer(reply({ detail: { state: 'newer', message: 'A newer email came in.' } }, 409));
		await settle();
		expect(line()).toBe('A newer email came in.');
		expect(bar().textContent).toContain('Send now');
	});

	it('says a send this page didn\u2019t start couldn\u2019t be confirmed, as before', async () => {
		const { toB, toA } = await openA();
		await toB();
		load('a', 'sending');
		await toA();
		expect(line()).toBe(UNCONFIRMED);
	});

	it('keeps saying Sent when a later load reads the draft as still under way', async () => {
		await openA();
		press('Send now');
		await settle();
		answer(reply({ state: 'sent' }));
		await settle();
		load('a', 'sending');
		await settle();
		expect(line()).toBe('Sent');
		expect(states().a).toBe('sent');
	});

	it.each([
		['Send now', ['Send now'], 'open', reply({ state: 'sent' })],
		['Don\u2019t send', ['Don\u2019t send', 'Don\u2019t send'], 'open', reply({ state: 'discarded' })],
		['Done', ['Done'], 'sending', reply(null, 204)],
	] as const)('tells Activity which draft %s settled', async (_name, presses, state, response) => {
		const settled = vi.fn();
		const { toB } = await openA(undefined, { settled, state });
		presses.forEach(press);
		await settle();
		await toB();
		answer(response);
		await settle();
		expect(settled.mock.calls).toEqual([['a']]);
	});

	it('records Don\u2019t send on its own draft', async () => {
		const { toB } = await openA();
		press('Don\u2019t send'); press('Don\u2019t send');
		await toB();
		answer(reply({ state: 'discarded' }));
		await settle();
		expect(states()).toEqual({ a: 'discarded', b: 'open' });
	});

	it('reads back its own draft\u2019s state when the server gives no answer', async () => {
		const { toB } = await openA();
		press('Send now');
		await settle();
		await toB();
		serverState = { a: 'sent', b: 'open' };
		answer(reply({}, 500));
		await settle();
		expect(states()).toEqual({ a: 'sent', b: 'open' });
	});

	it.each([[404, {}], [401, {}], [409, { detail: { state: 'newer', message: 'A newer email came in.' } }]])('leaves the page now open alone when the send is refused with %i', async (status, body) => {
		const { toB } = await openA();
		press('Send now');
		await settle();
		await toB();
		const shown = host.textContent, reads = apiFetch.mock.calls.length;
		answer(reply(body, status));
		await settle();
		expect(host.textContent).toBe(shown);
		expect(apiFetch.mock.calls.length).toBe(reads);
		expect(states()).toEqual({ a: 'open', b: 'open' });
	});
});
