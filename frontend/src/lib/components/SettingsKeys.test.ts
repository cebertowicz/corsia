import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('$lib/ws/connection', () => ({ disconnect: vi.fn() }));

import SettingsKeys from './SettingsKeys.svelte';
import { token, user } from '$lib/stores/auth';
import { connectionError } from '$lib/stores/connection';
import { KEYS_SIGNED_OUT } from '$lib/stores/keys';
import { providerCardRequest, requestConnectedAppKey, resetSettingsNavigation, settingsNavigation } from '$lib/stores/settingsNavigation';
import { disconnect } from '$lib/ws/connection';
import type { CredentialChoices } from '$lib/api/credentialScope';

const VALUE = 'BSAmarkup-test-value-0123';
const PASSWORD = 'typed-in-the-form';

const webSearch = {
	name: 'web-search', label: 'Web search', description: '', builtin: true, added_by: null, used_by: 'web search',
	is_set: false, source: null, set_at: null, checkable: true, ignored_env_var: null,
};
const maps = {
	name: 'maps', label: 'Maps', description: 'Map tiles', builtin: false, added_by: 'Conductor', used_by: null,
	is_set: false, source: null, set_at: null, checkable: false, ignored_env_var: null,
};

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let entries: Record<string, unknown>[];
let providerKeys: Record<string, unknown>[];
let serverKeys: Record<string, unknown>[];
let writeAnswer: { status: number; body: unknown };
let checkAnswer: unknown;
let fetchMock: ReturnType<typeof vi.fn>;
let connectedAppsAnswers: ({ servers: unknown[] } | Error)[];
let savedLogins: Record<string, unknown>[];
/** The status the logins list answers with; anything but 200 is a load failure. */
let loginsStatus: number;
let scopeChoices: CredentialChoices;

function json(status: number, body: unknown) {
	return { ok: status < 400, status, json: async () => body } as Response;
}

beforeEach(() => {
	token.set('session-token');
	user.set({ id: 'owner', name: 'Owner' });
	connectionError.set(null);
	entries = [{ ...webSearch }, { ...maps }];
	providerKeys = [];
	serverKeys = [];
	providerCardRequest.set(null);
	resetSettingsNavigation();
	writeAnswer = { status: 200, body: { key: webSearch } };
	checkAnswer = { outcome: 'works', reason: null };
	connectedAppsAnswers = [];
	savedLogins = [];
	loginsStatus = 200;
	scopeChoices = { logins: {}, items: {}, app_keys: {}, app_projects: [], project_names: {}, agent_names: {} };
	fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
		if (url === '/api/credential-scope/choices' && (!init?.method || init.method === 'GET')) return json(200, scopeChoices);
		if (url === '/api/saved-logins' && (!init?.method || init.method === 'GET')) {
			return loginsStatus === 200 ? json(200, { logins: savedLogins }) : json(loginsStatus, {});
		}
		if (String(url).startsWith('/api/saved-logins/') && init?.method === 'DELETE') {
			if (writeAnswer.status < 400) savedLogins = savedLogins.filter((login) => `/api/saved-logins/${login.id}` !== url);
			return json(writeAnswer.status, writeAnswer.status < 400 ? { deleted: true } : writeAnswer.body);
		}
		if (url === '/api/keys') return json(200, { keys: entries, provider_keys: providerKeys, server_keys: serverKeys });
		if (String(url).startsWith('/api/mcp/servers')) {
			const answer = connectedAppsAnswers.shift() ?? { servers: [] };
			if (answer instanceof Error) throw answer;
			return json(200, answer);
		}
		if (url.endsWith('/check')) return json(200, checkAnswer);
		return json(writeAnswer.status, writeAnswer.body);
	});
	vi.stubGlobal('fetch', fetchMock);
	host = document.createElement('div');
	document.body.appendChild(host);
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	vi.unstubAllGlobals();
	vi.clearAllMocks();
	token.set(null);
	user.set(null);
	connectionError.set(null);
});

async function mountKeys(firstEntry = 'web-search') {
	component = mount(SettingsKeys, { target: host });
	await vi.waitFor(() => expect(host.querySelector(`[data-key-entry="${firstEntry}"]`)).not.toBeNull());
}

function button(card: string, label: string): HTMLButtonElement {
	const found = [...host.querySelectorAll<HTMLButtonElement>(`[data-key-entry="${card}"] button`)]
		.find((b) => b.textContent?.trim() === label);
	if (!found) throw new Error(`no ${label} button on ${card}`);
	return found;
}

function inputs(card: string) {
	const form = host.querySelector(`[data-key-entry="${card}"] form`)!;
	return {
		form,
		value: form.querySelector<HTMLInputElement>('input[aria-label="Key"]'),
		password: form.querySelector<HTMLInputElement>('input[aria-label="CORSIA password"]')!,
	};
}

function type(input: HTMLInputElement, text: string) {
	input.value = text;
	input.dispatchEvent(new Event('input', { bubbles: true }));
}

async function submit(card: string) {
	inputs(card).form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
	await vi.waitFor(() => expect(host.querySelector('.btn.loading, button[disabled][type="submit"]')).toBeNull());
	flushSync();
}

describe('Settings › Credentials', () => {
	it('spaces the status separator for saved items and connected app keys', async () => {
		entries = [
			{ ...maps, name: 'item', label: 'Item', description: '', added_by: null, is_set: true },
			{ ...maps, name: 'app-key', label: 'App key', description: 'Used by this connected app.', added_by: null, is_set: true },
		];
		scopeChoices.items.item = { selection: null, revision: 0 };
		scopeChoices.app_keys['app-key'] = { id: 'app', name: 'App', state: 'working', revision: 1,
			reach: { mode: 'selected', project_ids: ['finance'], outside_projects: false } };
		scopeChoices.project_names.finance = 'Finance';
		await mountKeys('item');
		await vi.waitFor(() => {
			expect(host.querySelector('[data-key-entry="item"] .sub')?.textContent).toBe('Set · Not chosen');
			expect(host.querySelector('[data-key-entry="app-key"] .sub')?.textContent).toBe('Set · Used by this connected app · Finance');
		});
	});

	it('names unknown app reach without revealing project IDs', async () => {
		entries = [{ ...maps, name: 'app-key', label: 'App key' }];
		scopeChoices.app_keys['app-key'] = { id: 'app', name: 'Example app', state: 'working', revision: 1,
			reach: { mode: 'selected', project_ids: ['missing-id'], outside_projects: true } };
		await mountKeys('app-key');
		await vi.waitFor(() => expect(host.querySelector('[data-key-entry="app-key"]')?.textContent).toContain('1 more'));
		expect(host.querySelector('[data-key-entry="app-key"]')?.textContent).not.toContain('missing-id');
		expect(button('app-key', 'Change in Connected apps').getAttribute('aria-label')).toBe('Change in Connected apps for App key');
		button('app-key', 'Change in Connected apps').click();
		expect(get(settingsNavigation).section).toBe('connected-apps');
		expect(get(settingsNavigation).connectedAppId).toBe('app');
	});

	it('names an archived project in a connected app key’s reach', async () => {
		entries = [{ ...maps, name: 'app-key', label: 'App key' }];
		scopeChoices.app_keys['app-key'] = { id: 'app', name: 'Example app', state: 'disconnected', revision: 1,
			reach: { mode: 'selected', project_ids: ['old'], outside_projects: false } };
		scopeChoices.project_names.old = 'Archived project';
		scopeChoices.app_projects = [{ id: 'old', name: 'Archived project', status: 'archived' }];
		await mountKeys('app-key');
		await vi.waitFor(() => expect(host.querySelector('[data-key-entry="app-key"]')?.textContent).toContain('Archived project'));
	});

	it('shows the help text and each row with its use or who added it', async () => {
		await mountKeys();
		expect(host.textContent).toContain(
			"Agents can use these keys but can never see them. They’re stored on this computer, and a backup of CORSIA’s state folder includes them.",
		);
		const web = host.querySelector('[data-key-entry="web-search"]')!.textContent!;
		expect(web).toContain('Used by: web search');
		expect(web).toContain('Not set');
		expect(web).not.toContain('Check');
		expect(web).not.toContain('Remove');
		const added = host.querySelector('[data-key-entry="maps"]')!.textContent!;
		expect(added).toContain('Added by Conductor');
		expect(added).not.toContain('Used by');
		expect(added).toContain('Remove');
	});

	it('labels every referenced card with its app and key name when Connected apps opens a multi-key app', async () => {
		const originalScroll = HTMLElement.prototype.scrollIntoView;
		Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
		try {
			entries = [
				{ ...maps, name: 'linear-primary', label: 'Linear primary key' },
				{ ...maps, name: 'linear-secondary', label: 'Linear secondary key' },
			];
			requestConnectedAppKey('Linear', 'linear-primary', [
				{ entry: 'linear-primary', name: 'LINEAR_PRIMARY_KEY' },
				{ entry: 'linear-secondary', name: 'LINEAR_SECONDARY_KEY' },
			]);
			await mountKeys('linear-primary');
			expect(host.querySelector('[data-key-entry="linear-primary"] .name')?.textContent).toBe('Linear key: LINEAR_PRIMARY_KEY');
			expect(host.querySelector('[data-key-entry="linear-secondary"] .name')?.textContent).toBe('Linear key: LINEAR_SECONDARY_KEY');
		} finally {
			if (originalScroll) Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: originalScroll });
			else delete (HTMLElement.prototype as Partial<HTMLElement>).scrollIntoView;
		}
	});

	it('says on the entry card that an environment variable is ignored, and not when none is', async () => {
		const withEnv = { ...webSearch, ignored_env_var: 'BRAVE_API_KEY' };
		entries = [withEnv, maps];
		await mountKeys();
		expect(host.querySelector('[data-key-entry="web-search"] [data-row-note]')!.textContent)
			.toBe('BRAVE_API_KEY in the environment is ignored. Change the key here.');
		expect(host.querySelector('[data-key-entry="maps"] [data-row-note]')).toBeNull();
	});

	it('names when a set key was saved', async () => {
		entries = [{ ...webSearch, is_set: true, source: 'keys', set_at: '2026-10-08T17:00:00Z' }];
		await mountKeys();
		expect(host.textContent).toContain('Set Oct 8');
		expect(host.textContent).not.toContain('environment');
		expect(button('web-search', 'Replace')).toBeTruthy();
		expect(button('web-search', 'Clear')).toBeTruthy();
		expect(button('web-search', 'Check')).toBeTruthy();
	});

	it('marks the value field so nothing saves or fills it, and leaves the password field to the browser', async () => {
		await mountKeys();
		button('web-search', 'Set').click();
		flushSync();
		const { form, value, password } = inputs('web-search');
		expect(form.hasAttribute('autocomplete')).toBe(false);
		expect(value!.type).toBe('password');
		expect(value!.getAttribute('autocomplete')).toBe('off');
		for (const attr of ['data-1p-ignore', 'data-lpignore', 'data-bwignore', 'data-form-type']) {
			expect(value!.hasAttribute(attr)).toBe(true);
		}
		for (const field of [value!, password]) {
			expect(field.hasAttribute('name')).toBe(false);
			expect(field.hasAttribute('id')).toBe(false);
			expect(field.value).toBe('');
		}
		expect(password.type).toBe('password');
		expect(password.getAttribute('autocomplete')).toBe('current-password');
	});

	it('calls the field App password for a mail-host key and Key for every other key', async () => {
		const mailKey = { ...maps, name: 'connected-account--mailhost--abc', label: 'you@work.test', description: 'App password for this email account.' };
		entries = [{ ...webSearch }, mailKey];
		await mountKeys();
		button('connected-account--mailhost--abc', 'Set').click();
		flushSync();
		const mailForm = host.querySelector('[data-key-entry="connected-account--mailhost--abc"] form')!;
		expect(mailForm.querySelector('input[aria-label="App password"]')).not.toBeNull();
		expect(mailForm.querySelector('input[aria-label="Key"]')).toBeNull();
		expect(mailForm.textContent).toContain('App password');
		button('web-search', 'Set').click();
		flushSync();
		expect(inputs('web-search').value).not.toBeNull();
	});

	it('asks for both fields before sending anything', async () => {
		await mountKeys();
		button('web-search', 'Set').click();
		flushSync();
		await submit('web-search');
		expect(host.textContent).toContain('Paste the key first.');
		type(inputs('web-search').value!, VALUE);
		await submit('web-search');
		expect(host.textContent).toContain('Enter your CORSIA password.');
		expect(fetchMock.mock.calls.filter(([url, init]) => url !== '/api/keys' && url !== '/api/saved-logins' && !(url === '/api/saved-logins/never-sites' && (!init?.method || init.method === 'GET')) && !(url === '/api/credential-scope/choices' && (!init?.method || init.method === 'GET')))).toHaveLength(0);
	});

	it('sends the value and password in the body with the session header, and empties both fields', async () => {
		await mountKeys();
		button('web-search', 'Set').click();
		flushSync();
		writeAnswer = { status: 403, body: { detail: { code: 'password_mismatch', message: "That password didn't match. Nothing was changed." } } };
		type(inputs('web-search').value!, VALUE);
		type(inputs('web-search').password, PASSWORD);
		await submit('web-search');
		const [url, init] = fetchMock.mock.calls.find(([u]) => String(u).endsWith('/value'))!;
		expect(url).toBe('/api/keys/web-search/value');
		expect(url).not.toContain('token');
		expect((init.headers as Record<string, string>).Authorization).toBe('Bearer session-token');
		expect(JSON.parse(init.body as string)).toEqual({ value: VALUE, password: PASSWORD });
		await vi.waitFor(() => expect(host.textContent).toContain("That password didn't match. Nothing was changed."));
		expect(inputs('web-search').value!.value).toBe('');
		expect(inputs('web-search').password.value).toBe('');
		expect(host.innerHTML).not.toContain(VALUE);
	});

	it('ends the session and shows why after the third wrong password', async () => {
		await mountKeys();
		button('web-search', 'Set').click();
		flushSync();
		writeAnswer = { status: 401, body: { detail: { code: 'signed_out', message: KEYS_SIGNED_OUT } } };
		type(inputs('web-search').value!, VALUE);
		type(inputs('web-search').password, PASSWORD);
		await submit('web-search');
		expect(get(token)).toBeNull();
		expect(get(user)).toBeNull();
		expect(get(connectionError)).toBe(KEYS_SIGNED_OUT);
		expect(disconnect).toHaveBeenCalled();
	});

	it.each([
		[{ outcome: 'works', reason: null }, 'Web search works.'],
		[{ outcome: 'key_refused', reason: null }, 'The key was refused. Check it and save it again.'],
		[{ outcome: 'failed', reason: 'network' }, "Web search didn't work just now: couldn't reach the search service."],
		[{ outcome: 'failed', reason: 'timeout' }, "Web search didn't work just now: the search service took too long."],
		[{ outcome: 'failed', reason: 'rate limit or quota' }, "Web search didn't work just now: this key has hit its usage limit."],
		[{ outcome: 'failed', reason: 'provider error' }, "Web search didn't work just now: the search service returned an error."],
	])('says what Check found: %o', async (answer, text) => {
		entries = [{ ...webSearch, is_set: true, source: 'keys', set_at: '2026-10-08T17:00:00Z' }];
		checkAnswer = answer;
		await mountKeys();
		button('web-search', 'Check').click();
		await vi.waitFor(() => expect(host.textContent).toContain(text));
	});

	describe('saved connected-app keys', () => {
		async function saveLinkedKey() {
			Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
			entries = [{ ...maps, name: 'linear-key', label: 'Linear key' }];
			requestConnectedAppKey('Linear', 'linear-key', [{ entry: 'linear-key', name: 'API key' }]);
			await mountKeys('linear-key');
			await vi.waitFor(() => expect(host.querySelector('form')).not.toBeNull());
			const form = host.querySelector('form')!;
			const fields = form.querySelectorAll<HTMLInputElement>('input');
			type(fields[0], VALUE);
			type(fields[1], PASSWORD);
			form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
		}

		const connecting = { servers: [{ name: 'Linear', state: 'connecting' }] };
		it.each([
			[[new Error('offline')], 'Saved.'],
			[[connecting, { servers: [{ name: 'Linear', state: 'working' }] }], 'Linear is connected.'],
			[[...Array.from({ length: 31 }, () => connecting)], 'Saved.'],
			[[{ servers: [{ name: 'Linear', state: 'failed', failure_class: 'timed_out' }] }], "Couldn't connect: no response"],
		])('keeps key-save status accurate after reconnect lookup: %s', async (answers, expected) => {
			vi.useFakeTimers();
			connectedAppsAnswers = [...answers];
			await saveLinkedKey();
			await vi.runAllTimersAsync();
			await vi.waitFor(() => expect(host.textContent).toContain(expected));
			vi.useRealTimers();
		});
	});

	describe('mail-host account keys', () => {
		const ENTRY = 'mailhost-example';
		const LABEL = 'example.com key: you@example.com';
		const account = (problem: string | null) => ({
			provider: 'mailhost', provider_display_name: 'example.com', mailhost: { problem, key_refs: [{ entry: ENTRY, name: LABEL, set: true }] },
		});
		/** `requested: false` opens Keys on its own, with no Set key press from Connected apps behind it. */
		async function openAccountKey(hosts?: string[], extra: Record<string, unknown> = {}, requested = true) {
			Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
			entries = [{ ...maps, name: ENTRY, label: LABEL, description: '', added_by: 'Mail host', ...(hosts ? { destination_hosts: hosts } : {}), ...extra }];
			if (requested) requestConnectedAppKey('example.com', ENTRY, [{ entry: ENTRY, name: LABEL }], true);
			await mountKeys(ENTRY);
		}
		async function saveAccountKey() {
			await vi.waitFor(() => expect(host.querySelector('form')).not.toBeNull());
			const form = host.querySelector('form')!;
			const fields = form.querySelectorAll<HTMLInputElement>('input');
			type(fields[0], VALUE);
			type(fields[1], PASSWORD);
			form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
		}

		it('names the account on its key and every host a typed-in password goes to', async () => {
			await openAccountKey(['imap.example.com', 'smtp.example.net', 'imap.example.com']);
			expect(host.querySelector(`[data-key-entry="${ENTRY}"]`)!.textContent).toContain(LABEL);
			expect(host.querySelector('.destination')?.textContent).toBe('This password goes to imap.example.com and smtp.example.net.');
		});
		it('opens that key’s Set form on arrival, its field focused and the destination line above it', async () => {
			await openAccountKey(['imap.example.com']);
			await vi.waitFor(() => expect(document.activeElement).toBe(inputs(ENTRY).value));
			const card = host.querySelector(`[data-key-entry="${ENTRY}"]`)!;
			expect(inputs(ENTRY).value?.type).toBe('password');
			expect(card.querySelectorAll('form')).toHaveLength(1);
			expect(card.querySelector('.destination')!.compareDocumentPosition(inputs(ENTRY).form) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
			expect([...card.querySelectorAll('button')].map((candidate) => candidate.textContent?.trim())).toEqual(['Save', 'Cancel']);
		});
		it('opens nothing when Keys is opened on its own', async () => {
			await openAccountKey(undefined, {}, false);
			expect(host.querySelector('form')).toBeNull();
			expect(button(ENTRY, 'Set')).toBeDefined();
		});
		it('keeps the destination line and the check result in the row’s text column, with the row', async () => {
			connectedAppsAnswers = [{ servers: [], accounts: [account(null)] } as never];
			await openAccountKey(['imap.example.com']);
			const card = host.querySelector(`[data-key-entry="${ENTRY}"]`)!;
			expect(card.querySelector('.copy .destination')?.textContent).toBe('This password goes to imap.example.com.');
			expect(card.querySelector(':scope > .destination')).toBeNull();
			await saveAccountKey();
			await vi.waitFor(() => expect(card.querySelector('.copy [role="status"]')?.textContent).toBe('example.com is connected.'));
			expect(card.querySelector(':scope > [role="status"]')).toBeNull();
		});
		it('shows destination disclosure when Keys opens on its own', async () => {
			await openAccountKey(['imap.example.com'], {}, false);
			expect(host.querySelector('.destination')?.textContent).toBe('This password goes to imap.example.com.');
		});
		it('says nothing about a destination for a known host', async () => {
			await openAccountKey(undefined);
			expect(host.querySelector('.destination')).toBeNull();
		});
		it('reads Set at once and then Connected once the check passes', async () => {
			vi.useFakeTimers();
			connectedAppsAnswers = [{ servers: [], accounts: [account('checking')] } as never, { servers: [], accounts: [account(null)] } as never];
			await openAccountKey(undefined);
			await saveAccountKey();
			await vi.waitFor(() => expect(host.textContent).toContain('Saved. Checking example.com…'));
			expect(host.querySelector(`[data-key-entry="${ENTRY}"]`)!.textContent).not.toContain('Not set');
			expect(button(ENTRY, 'Replace')).toBeDefined();
			await vi.runAllTimersAsync();
			await vi.waitFor(() => expect(host.textContent).toContain('example.com is connected.'));
			vi.useRealTimers();
		});
		it('says the host did not accept the app password and points to Replace', async () => {
			connectedAppsAnswers = [{ servers: [], accounts: [account('refused')] } as never];
			await openAccountKey(undefined);
			await saveAccountKey();
			await vi.waitFor(() => expect(host.textContent).toContain('example.com didn’t accept this app password. Make a new one in your example.com account settings, then press Replace.'));
		});
		it('shows the row status line for any other failed check', async () => {
			connectedAppsAnswers = [{ servers: [], accounts: [{ ...account('unreachable'), mailhost: { ...account('unreachable').mailhost, server: 'imap.example.com' } }] } as never];
			await openAccountKey(undefined);
			await saveAccountKey();
			await vi.waitFor(() => expect(host.textContent).toContain('Can’t reach imap.example.com'));
		});
		it('keeps Clear but hides Remove while the account row still needs the key', async () => {
			await openAccountKey(undefined, { is_set: true, removable: false }, false);
			expect(button(ENTRY, 'Clear')).toBeDefined();
			expect(() => button(ENTRY, 'Remove')).toThrow();
		});
		it('shows Remove for a key that can be removed', async () => {
			await openAccountKey(undefined, { is_set: true, removable: true }, false);
			expect(button(ENTRY, 'Remove')).toBeDefined();
		});
	});

	describe('provider keys', () => {
		const anthropic = {
			name: 'provider-anthropic', provider: 'anthropic', label: 'Anthropic',
			is_set: true, unsupported: false, ignored_env_var: null,
		};
		const openai = {
			name: 'provider-openai', provider: 'openai', label: 'OpenAI',
			is_set: false, unsupported: false, ignored_env_var: null,
		};
		const groq = {
			name: 'provider-groq', provider: 'groq', label: 'Groq',
			is_set: true, unsupported: true, ignored_env_var: null,
		};

		function row(provider: string): HTMLElement {
			return host.querySelector<HTMLElement>(`[data-provider-key="${provider}"]`)!;
		}

		it('shows each provider as set or not set, with a link to its Providers card', async () => {
			providerKeys = [anthropic, openai];
			await mountKeys();
			expect(host.textContent).toContain('Provider keys');
			expect(row('anthropic').textContent).toContain('Set');
			expect(row('anthropic').textContent).toContain('Change in Providers');
			expect(row('openai').textContent).toContain('Not set');
			expect(row('openai').textContent).not.toContain('Everywhere');
			expect(row('openai').textContent).toContain('Add in Providers');
			expect(row('anthropic').querySelector('input')).toBeNull();
			[...row('openai').querySelectorAll<HTMLButtonElement>('button')]
				.find((b) => b.textContent?.trim() === 'Add in Providers')!.click();
			expect(get(providerCardRequest)).toBe('openai');
			expect(get(settingsNavigation).section).toBe('providers');
		});

		it('shows provider keys as available everywhere without a scope picker', async () => {
			providerKeys = [anthropic];
			serverKeys = [{ name: 'server-ns-1', server_id: 'ns-1', label: 'Studio', is_set: true }];
			await mountKeys();
			for (const entry of [row('anthropic'), host.querySelector<HTMLElement>('[data-server-key="ns-1"]')!]) {
				expect(entry.textContent).toContain('Everywhere');
				expect(entry.textContent).not.toContain('Access');
			}
		});

		it('lists built-in keys first, then every provider as a row in one group with no heading per provider', async () => {
			providerKeys = [anthropic, openai, groq];
			await mountKeys();
			expect(host.textContent).not.toContain('Other keys');
			const subhead = [...host.querySelectorAll('h3')].find((h) => h.textContent?.trim() === 'Provider keys')!;
			const webCard = host.querySelector('[data-key-entry="web-search"]')!;
			expect(webCard.compareDocumentPosition(subhead) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
			const group = row('anthropic').closest('.settings-group')!;
			expect(group.querySelectorAll('[data-provider-key]')).toHaveLength(3);
			expect(group.querySelectorAll('h3')).toHaveLength(1);
		});

		it('lists each server as a row in the same group as the providers, by name, with no heading of its own', async () => {
			providerKeys = [anthropic, openai];
			serverKeys = [
				{ name: 'server-ns-1', server_id: 'ns-1', label: 'Studio', is_set: true },
				{ name: 'server-ns-2', server_id: 'ns-2', label: 'Plan API', is_set: false },
			];
			await mountKeys();
			const studio = host.querySelector<HTMLElement>('[data-server-key="ns-1"]')!;
			const plan = host.querySelector<HTMLElement>('[data-server-key="ns-2"]')!;
			const group = row('anthropic').closest('.settings-group')!;
			expect(studio.closest('.settings-group')).toBe(group);
			expect(plan.closest('.settings-group')).toBe(group);
			expect(group.querySelectorAll('h3')).toHaveLength(1);
			expect(row('openai').compareDocumentPosition(studio) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
			expect(studio.textContent).toContain('Studio');
			expect(studio.textContent).toContain('Set');
			expect(studio.textContent).toContain('Change in Providers');
			expect(plan.textContent).toContain('Not set');
			expect(plan.textContent).toContain('Add in Providers');
			expect(studio.querySelector('input')).toBeNull();
			[...plan.querySelectorAll<HTMLButtonElement>('button')]
				.find((b) => b.textContent?.trim() === 'Add in Providers')!.click();
			expect(get(providerCardRequest)).toBe('ns-2');
			expect(get(settingsNavigation).section).toBe('providers');
		});

		it('shows the Provider keys heading for servers alone', async () => {
			serverKeys = [{ name: 'server-ns-1', server_id: 'ns-1', label: 'Studio', is_set: true }];
			await mountKeys();
			expect([...host.querySelectorAll('h3')].some((h) => h.textContent?.trim() === 'Provider keys')).toBe(true);
		});

		it('says only that an environment key is ignored, since the key is changed in Providers', async () => {
			providerKeys = [{ ...anthropic, is_set: false, ignored_env_var: 'ANTHROPIC_API_KEY' }, openai];
			await mountKeys();
			expect(row('anthropic').querySelector('[data-row-note]')!.textContent).toBe('ANTHROPIC_API_KEY in the environment is ignored.');
			expect(row('openai').textContent).not.toContain('ignored');
		});

		it('offers Remove only for a legacy provider that still holds a key, and asks for the password', async () => {
			providerKeys = [anthropic, groq];
			await mountKeys();
			expect(row('anthropic').textContent).not.toContain('Remove');
			expect(row('groq').textContent).not.toContain('in Providers');
			const remove = [...row('groq').querySelectorAll<HTMLButtonElement>('button')]
				.find((b) => b.textContent?.trim() === 'Remove')!;
			remove.click();
			flushSync();
			const form = row('groq').querySelector('form')!;
			expect(form.querySelector('input[aria-label="Key"]')).toBeNull();
			type(form.querySelector<HTMLInputElement>('input[aria-label="CORSIA password"]')!, PASSWORD);
			form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
			await vi.waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).endsWith('/remove'))).toBe(true));
			const [url] = fetchMock.mock.calls.find(([u]) => String(u).endsWith('/remove'))!;
			expect(url).toBe('/api/keys/provider-groq/remove');
		});
	});

	describe('logins', () => {
		const github = { id: 'a1', site: 'https://github.com', username: 'jordan@example.com', status: 'ok', last_used_at: new Date(Date.now() - 2 * 3_600_000).toISOString() };
		const linear = { id: 'b2', site: 'https://linear.app', username: 'jordan@example.com', status: 'out_of_date', last_used_at: null };
		const long = {
			id: 'c3', site: 'https://accounts.identity.very-long-enterprise-subdomain.example.com',
			username: 'jordan.rivera.platform-engineering.region-west.emp0@corp.example', status: 'ok', last_used_at: null,
		};

		const loginRow = (id: string) => host.querySelector<HTMLElement>(`[data-login="${id}"]`)!;
		async function mountLogins(expected = 1) {
			component = mount(SettingsKeys, { target: host });
			await vi.waitFor(() => expect(host.querySelectorAll('[data-login]').length).toBe(expected));
		}

		it('lists each login by site, username, choice and last use', async () => {
			savedLogins = [linear, github];
			scopeChoices.logins = {
				a1: { selection: null, revision: 0 },
				b2: { selection: { everyone: false, projects: [], outside: false, agents: [] }, revision: 1 },
			};
			await mountLogins(2);
			await vi.waitFor(() => expect(loginRow('a1').textContent).toContain('Not chosen · Used 2 hours ago'));
			expect([...host.querySelectorAll('[data-login] .site')].map((s) => s.textContent)).toEqual(['github.com', 'linear.app']);
			expect(loginRow('a1').textContent).toContain('jordan@example.com');
			expect(loginRow('b2').textContent).toContain('No one · Not used yet');
			expect(host.textContent).toContain('Agents can fill in these logins but never see the passwords. To add one, sign in to the site yourself in the shared browser.');
		});

		it('shows named archived projects, everyone, and unmatched choices without exposing ids', async () => {
			savedLogins = [github, linear, long];
			scopeChoices.project_names = { old: 'Archived project' };
			scopeChoices.logins = {
				a1: { selection: { everyone: false, projects: ['old'], outside: false, agents: ['missing-id'] }, revision: 1 },
				b2: { selection: { everyone: true, projects: [], outside: false, agents: [] }, revision: 2 },
				c3: { selection: { everyone: false, projects: [], outside: false, agents: ['missing-id'] }, revision: 3 },
			};
			await mountLogins(3);
			await vi.waitFor(() => expect(loginRow('a1').textContent).toContain('Archived project, 1 more'));
			expect(loginRow('b2').textContent).toContain('All projects');
			expect(loginRow('c3').textContent).toContain('1 more');
			expect(host.textContent).not.toContain('missing-id');
		});

		it('orders selected project names alphabetically in the row', async () => {
			savedLogins = [github];
			scopeChoices.project_names = { z: 'Alpha', a: 'Zulu', m: 'Middle' };
			scopeChoices.logins = { a1: { selection: { everyone: false, projects: ['a', 'm', 'z'], outside: false, agents: [] }, revision: 1 } };
			await mountLogins();
			await vi.waitFor(() => expect(loginRow('a1').textContent).toContain('Alpha, Middle, 1 more'));
		});

		it('shows the server name for an untitled selected agent', async () => {
			savedLogins = [github];
			scopeChoices.agent_names = { untitled: 'New Chat' };
			scopeChoices.logins = { a1: { selection: { everyone: false, projects: [], outside: false, agents: ['untitled'] }, revision: 1 } };
			await mountLogins();
			await vi.waitFor(() => expect(loginRow('a1').textContent).toContain('New Chat'));
		});

		it('offers Access and Remove for a login', async () => {
			savedLogins = [github];
			await mountLogins();
			expect([...loginRow('a1').querySelectorAll('button')].map((b) => b.textContent?.trim())).toEqual(['Access', 'Remove']);
		});

		it('marks an out-of-date login on its own line and leaves the others unmarked', async () => {
			savedLogins = [github, linear];
			await mountLogins(2);
			expect(loginRow('b2').querySelector('[data-row-note]')?.textContent).toBe('Out of date. It updates the next time you sign in there.');
			expect(loginRow('a1').querySelector('[data-row-note]')).toBeNull();
		});

		it('keeps the full site and username for hover and screen readers when they are long', async () => {
			savedLogins = [long];
			await mountLogins();
			expect(loginRow('c3').querySelector('.site')?.getAttribute('title')).toBe('accounts.identity.very-long-enterprise-subdomain.example.com');
			expect(loginRow('c3').querySelector('.user')?.getAttribute('title')).toBe(long.username);
		});

		it('keeps a long address domain intact in the rendered username', async () => {
			const domain = '@login.sso.eng.platform.internal.emea.corp.bigcompany.example.com';
			savedLogins = [{ ...github, username: `person${domain}` }];
			await mountLogins();
			expect(loginRow('a1').querySelector('.ustart')?.textContent).toBe('person');
			expect(loginRow('a1').querySelector('.uend')?.textContent).toBe(domain);
			expect(loginRow('a1').querySelector('.user')?.getAttribute('title')).toBe(`person${domain}`);
		});

		it('says Loading logins… on the first load, then shows the empty group with the hint only and no add button', async () => {
			component = mount(SettingsKeys, { target: host });
			expect(host.textContent).toContain('Loading logins…');
			await vi.waitFor(() => expect(host.textContent).not.toContain('Loading logins…'));
			expect(host.querySelectorAll('[data-login]')).toHaveLength(0);
			expect(host.textContent).toContain('Agents can fill in these logins');
			expect(host.textContent).not.toContain('Add login');
		});

		it('shows a load error with Retry, and Retry reads the list again', async () => {
			loginsStatus = 500;
			component = mount(SettingsKeys, { target: host });
			await vi.waitFor(() => expect(host.textContent).toContain('Couldn’t load your logins.'));
			savedLogins = [github];
			loginsStatus = 200;
			[...host.querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === 'Retry')!.click();
			await vi.waitFor(() => expect(host.querySelectorAll('[data-login]')).toHaveLength(1));
			expect(host.textContent).not.toContain('Couldn’t load your logins.');
		});

		it('opens Keys\' own remove form with the effect line, and Remove sends the password and drops the row', async () => {
			savedLogins = [github, linear];
			await mountLogins(2);
			[...loginRow('a1').querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === 'Remove')!.click();
			flushSync();
			const form = loginRow('a1').querySelector('form')!;
			expect(form.querySelector('input[aria-label="Key"]')).toBeNull();
			expect(form.textContent).toContain('Agents won’t be able to use the github.com login.');
			expect([...form.querySelectorAll('button')].map((b) => b.textContent?.trim())).toEqual(['Remove', 'Cancel']);
			type(form.querySelector<HTMLInputElement>('input[aria-label="CORSIA password"]')!, PASSWORD);
			form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
			await vi.waitFor(() => expect(host.querySelectorAll('[data-login]')).toHaveLength(1));
			const [url, init] = fetchMock.mock.calls.find(([, i]) => (i as RequestInit | undefined)?.method === 'DELETE')!;
			expect(url).toBe('/api/saved-logins/a1');
			expect(JSON.parse(String((init as RequestInit).body))).toEqual({ password: PASSWORD });
			expect(host.querySelector('[data-login="a1"]')).toBeNull();
		});

		it('asks for the password first and keeps the login when it is wrong', async () => {
			savedLogins = [github];
			await mountLogins();
			[...loginRow('a1').querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === 'Remove')!.click();
			flushSync();
			const form = loginRow('a1').querySelector('form')!;
			form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
			flushSync();
			expect(loginRow('a1').textContent).toContain('Enter your CORSIA password.');
			expect(fetchMock.mock.calls.some(([, i]) => (i as RequestInit | undefined)?.method === 'DELETE')).toBe(false);
			writeAnswer = { status: 403, body: { detail: { code: 'password_mismatch', message: 'That password didn\'t match. Nothing was changed.' } } };
			type(form.querySelector<HTMLInputElement>('input[aria-label="CORSIA password"]')!, 'wrong');
			form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
			await vi.waitFor(() => expect(loginRow('a1').textContent).toContain('That password didn\'t match. Nothing was changed.'));
			expect(host.querySelectorAll('[data-login]')).toHaveLength(1);
		});

		it('names the login and next step when removal fails', async () => {
			savedLogins = [github];
			await mountLogins();
			loginRow('a1').querySelector<HTMLButtonElement>('button[aria-label="Remove github.com login"]')!.click();
			flushSync();
			writeAnswer = { status: 500, body: {} };
			const form = loginRow('a1').querySelector('form')!;
			type(form.querySelector<HTMLInputElement>('input')!, PASSWORD);
			form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
			await vi.waitFor(() => expect(form.textContent).toContain('Couldn’t remove the github.com login. Nothing was changed. Try again.'));
		});

		it('names each row\'s buttons by its site, so two rows are told apart', async () => {
			savedLogins = [github, linear];
			await mountLogins(2);
			const names = (id: string) => [...loginRow(id).querySelectorAll('button')].map((button) => button.getAttribute('aria-label'));
			expect(names('a1')).toEqual(['Access for github.com', 'Remove github.com login']);
			expect(names('b2')).toEqual(['Access for linear.app', 'Remove linear.app login']);
			[...loginRow('a1').querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === 'Remove')!.click();
			flushSync();
			expect([...loginRow('a1').querySelectorAll('form button')].map((b) => b.getAttribute('aria-label'))).toEqual(['Remove github.com login', 'Cancel removing github.com login']);
		});

		it('puts the cursor in the password field and scrolls the whole form into view when Remove opens', async () => {
			const scroll = vi.fn();
			Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: scroll });
			savedLogins = [github];
			await mountLogins();
			[...loginRow('a1').querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === 'Remove')!.click();
			flushSync();
			expect(document.activeElement).toBe(loginRow('a1').querySelector('input[aria-label="CORSIA password"]'));
			expect(scroll).toHaveBeenCalledWith(expect.objectContaining({ block: 'nearest' }));
			expect(scroll.mock.contexts[0]).toBe(loginRow('a1').querySelector('form'));
		});

		it('keeps a removed login off the list when the reload fails, and shows the error line', async () => {
			savedLogins = [github, linear];
			await mountLogins(2);
			[...loginRow('a1').querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === 'Remove')!.click();
			flushSync();
			loginsStatus = 500;
			type(loginRow('a1').querySelector<HTMLInputElement>('input[aria-label="CORSIA password"]')!, PASSWORD);
			loginRow('a1').querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
			await vi.waitFor(() => expect(host.textContent).toContain('Couldn’t load your logins.'));
			expect(host.querySelector('[data-login="a1"]')).toBeNull();
			expect(host.querySelector('[data-login="b2"]')).not.toBeNull();
		});

		it('treats a 404 on Remove as already gone: the row leaves, the form closes and no error line shows', async () => {
			savedLogins = [github, linear];
			await mountLogins(2);
			[...loginRow('a1').querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === 'Remove')!.click();
			flushSync();
			savedLogins = [linear];
			writeAnswer = { status: 404, body: { detail: 'There’s no saved login to delete.' } };
			type(loginRow('a1').querySelector<HTMLInputElement>('input[aria-label="CORSIA password"]')!, PASSWORD);
			loginRow('a1').querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
			await vi.waitFor(() => expect(host.querySelector('[data-login="a1"]')).toBeNull());
			expect(host.querySelector('form')).toBeNull();
			expect(host.textContent).not.toContain('no saved login to delete');
			expect(host.textContent).not.toContain('Couldn’t load your logins.');
			expect(host.querySelector('[data-login="b2"]')).not.toBeNull();
		});

		it('closes the form with Cancel and removes nothing', async () => {
			savedLogins = [github];
			await mountLogins();
			[...loginRow('a1').querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === 'Remove')!.click();
			flushSync();
			[...loginRow('a1').querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === 'Cancel')!.click();
			flushSync();
			expect(loginRow('a1').querySelector('form')).toBeNull();
			expect(fetchMock.mock.calls.some(([, i]) => (i as RequestInit | undefined)?.method === 'DELETE')).toBe(false);
		});
	});
});
