import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { EditorView } from '@codemirror/view';
import DocViewerEditorSurface from '$lib/components/DocViewerEditorSurface.svelte';
import { headerLayout } from '$lib/emailDraft';
import { emailDraftHeaders } from '$lib/stores/emailDraftHeaders';

/**
 * Send now and Don't send belong to the draft they were pressed on. The pane keeps one document surface and swaps the
 * document in it, so a person can open draft b while draft a's action is still under way (#5381).
 */
const { apiFetch } = vi.hoisted(() => ({ apiFetch: vi.fn() }));
vi.mock('$lib/api/request', () => ({ apiFetch }));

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
const states = () => { const all = get(emailDraftHeaders); return { a: all.a.state, b: all.b.state }; };

async function openA(onFlush: () => Promise<boolean> = async () => true) {
	emailDraftHeaders.set({ a: { id: 'd', state: 'open', header: header(TEXT_A) }, b: { id: 'e', state: 'open', header: header(TEXT_B) } });
	const props = $state({
		docState: 'ready' as const, value: TEXT_A, typingAllowed: true, highlights: [], presence: [], scrollTo: null, readOnly: false, saveError: '', pendingSel: null, artifactId: 'a',
		onFlush, onSave() {}, onSelect() {}, onAnchorFocus() {}, onEdit() {}, onLayout() {}, onStartComment() {}, onUseFile() {},
	});
	component = mount(DocViewerEditorSurface, { target: host, props });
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
