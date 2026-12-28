import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { emailDraftHeaders } from '$lib/stores/emailDraftHeaders';

const api = vi.hoisted(() => ({ apiFetch: vi.fn(), context: vi.fn(), state: vi.fn() }));
vi.mock('$lib/api/request', () => ({ apiFetch: (...args: unknown[]) => api.apiFetch(...args) }));
// Only the two reads are stubbed: the send itself runs for real against the mocked request, so its text is what the bar was given.
vi.mock('$lib/api/emailDrafts', async (importOriginal) => ({
	...await importOriginal<typeof import('$lib/api/emailDrafts')>(),
	fetchEmailDraftContext: (...args: unknown[]) => api.context(...args),
	readEmailDraftState: (...args: unknown[]) => api.state(...args),
}));

import DocViewerEditorSurface from './DocViewerEditorSurface.svelte';

/** A draft file with Windows line endings, whose To holds one entry. */
const draftWith = (to: string) => `From: me@example.com\r\nTo: ${to}\r\nSubject: Hi\r\n\r\nHello\r\n`;
/**
 * What the server reads of a header whose To holds `to` (`connections/mail/email_document.py`, `read_header`): it
 * normalises the line breaks, so its text and its ranges are the ones the editor draws. The entry runs from 25.
 */
const headerWith = (to: string, full: boolean) => ({
	text: `From: me@example.com\nTo: ${to}\nSubject: Hi`,
	recipients: [{ field: 'to' as const, text: to, from: 25, to: 25 + to.length, full }],
});

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	api.apiFetch.mockReset(); api.context.mockReset(); api.state.mockReset();
	api.apiFetch.mockResolvedValue({ ok: true, status: 200, json: async () => ({ state: 'open' }) });
	api.context.mockResolvedValue({ status: 'ready', conversation: [], notes: [], attachments: [] });
	api.state.mockResolvedValue('open');
});
afterEach(() => { if (component) unmount(component); component = null; host.remove(); emailDraftHeaders.set({}); });

/** Lets the reads the component makes on mount answer. */
async function settled() { for (let n = 0; n < 12; n++) await Promise.resolve(); flushSync(); }

async function opened(value: string, header: ReturnType<typeof headerWith>, answered: string[]) {
	emailDraftHeaders.set({ draft: { id: 'd1', state: 'open', header } });
	api.context.mockResolvedValue({ status: 'ready', conversation: [], notes: [], attachments: [], answered });
	component = mount(DocViewerEditorSurface, {
		target: host,
		props: {
			docState: 'ready', highlights: [], presence: [], scrollTo: null, onSave: () => {}, onSelect: () => {},
			onStartComment: () => {}, saveError: '', value, artifactId: 'draft', onUseFile: () => {}, typingAllowed: true,
			onAnchorFocus: () => {}, onEdit: () => {}, onLayout: () => {}, readOnly: false, pendingSel: null,
		},
	});
	flushSync();
	await settled();
}
const lines = () => [...host.querySelectorAll('.email-loud li span')].map((el) => el.textContent);
const marked = (name: string) => host.querySelector(`.cm-email-${name}`)?.textContent;

describe('an email draft with Windows line endings', () => {
	it('names the entry the send would refuse, read the way the person sees the header', async () => {
		const to = 'not-an-address';
		await opened(draftWith(to), headerWith(to, false), []);
		expect(lines()).toContain(`${to} isn’t a full email address.`);
	});
	it('marks the entry the send would refuse where the person reads it in the header', async () => {
		const to = 'not-an-address';
		await opened(draftWith(to), headerWith(to, false), []);
		expect(marked('bad')).toBe(to);
	});
	it('marks an address added to the reply at the end of the address the person reads', async () => {
		const to = 'friend@example.com';
		await opened(draftWith(to), headerWith(to, true), ['someone@example.com']);
		// The last six characters of the address and the “!” are one piece, so the tail mark holds them both.
		expect(marked('added-tail')!.startsWith(to.slice(-6))).toBe(true);
	});
	it('sends the draft as its file holds it, not as the editor draws it', async () => {
		const to = 'not-an-address';
		await opened(draftWith(to), headerWith(to, false), []);
		const value = draftWith(to);
		[...host.querySelectorAll<HTMLButtonElement>('button')].find((el) => el.textContent?.trim() === 'Send now')!.click();
		await settled();
		const call = api.apiFetch.mock.calls.find(([url]) => String(url).endsWith('/send'));
		expect(call).toBeDefined();
		expect(JSON.parse(String(call![1].body)).text).toBe(value);
	});
});