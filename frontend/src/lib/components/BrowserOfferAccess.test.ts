import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import BrowserOfferAccess from './BrowserOfferAccess.svelte';
import { loadOfferOptions } from '$lib/api/savedLoginOffer';
import { scopeSummary } from '$lib/api/credentialScope';

vi.mock('$lib/api/savedLoginOffer', () => ({ loadOfferOptions: vi.fn() }));

const empty = { everyone: false, projects: [], outside: false, agents: [] };
const options = { projects: [{ id: 'p', name: 'Project', status: 'active' }], agents: [{ id: 'a', title: 'Agent', project_id: 'p', project_status: 'active', active: 1 }], hidden_matched_agents: [] };
const data = { agent: { id: 'a', title: 'Agent', project_id: 'p', active: true }, selection: { ...empty, projects: ['p'] }, options };
let host: HTMLDivElement;
let component: ReturnType<typeof mount>;

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	vi.mocked(loadOfferOptions).mockResolvedValue(data);
});
afterEach(async () => { if (component) await unmount(component); host.remove(); vi.resetAllMocks(); });

it('starts with the project and returns the selected common choice', async () => {
	const changed = vi.fn();
	component = mount(BrowserOfferAccess, { target: host, props: { threadId: 't', domain: 'example.com', onChange: changed } });
	await vi.waitFor(() => expect(changed).toHaveBeenCalledWith(data.selection, options));
	expect(host.textContent).toContain('Agents and chats in Project.');
	const only = host.querySelector<HTMLButtonElement>('button[aria-label="Only Agent"]')!;
	only.click();
	flushSync();
	expect(changed).toHaveBeenLastCalledWith({ ...empty, agents: ['a'] }, options);
	expect(only.getAttribute('aria-pressed')).toBe('true');
	expect(host.textContent).toContain('Only Agent and the workers it starts.');
});

it('labels a custom selection with its count and shared place line', async () => {
	const selection = { ...empty, projects: ['p'], agents: ['a'] };
	vi.mocked(loadOfferOptions).mockResolvedValue({ ...data, selection });
	component = mount(BrowserOfferAccess, { target: host, props: { threadId: 't', domain: 'example.com', onChange: vi.fn() } });
	await vi.waitFor(() => expect(host.textContent).toContain('2 chosen'));
	expect(host.querySelector('.note')?.textContent).toBe(scopeSummary({ selection, revision: 0 }, { project_names: { p: 'Project' }, agent_names: { a: 'Agent' } }));
});

it('retains full accessible names for long agent and project choices', async () => {
	const title = 'A very long agent title that needs space on a narrow screen';
	const name = 'A very long project title that needs space on a narrow screen';
	vi.mocked(loadOfferOptions).mockResolvedValue({ ...data, agent: { ...data.agent, title }, options: { ...options, projects: [{ ...options.projects[0], name }] } });
	component = mount(BrowserOfferAccess, { target: host, props: { threadId: 't', domain: 'example.com', onChange: vi.fn() } });
	await vi.waitFor(() => expect(host.querySelector(`button[aria-label="Only ${title}"]`)).not.toBeNull());
	expect(host.querySelector(`button[aria-label="${name}"]`)).not.toBeNull();
});

it('keeps an inactive agent unselected and permits the empty choice', async () => {
	vi.mocked(loadOfferOptions).mockResolvedValue({ ...data, agent: { ...data.agent, active: false }, selection: empty });
	const changed = vi.fn();
	component = mount(BrowserOfferAccess, { target: host, props: { threadId: 't', domain: 'example.com', onChange: changed } });
	await vi.waitFor(() => expect(changed).toHaveBeenCalledWith(empty, options));
	expect(host.textContent).toContain('Not chosen: agents ask you each time.');
	expect(host.textContent).not.toContain('Only Agent');
});

it('leaves selection unavailable on load failure and offers retry', async () => {
	vi.mocked(loadOfferOptions).mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(data);
	const changed = vi.fn();
	component = mount(BrowserOfferAccess, { target: host, props: { threadId: 't', domain: 'example.com', onChange: changed } });
	await vi.waitFor(() => expect(host.querySelector('[role="alert"]')).not.toBeNull());
	expect(changed).toHaveBeenLastCalledWith(null, null);
	[...host.querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Retry')!.click();
	await vi.waitFor(() => expect(changed).toHaveBeenLastCalledWith(data.selection, options));
});
