import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import CredentialScopePicker from './CredentialScopePicker.svelte';
import { CredentialChoiceConflict, loadCredentialChoice, loadScopeOptions, saveCredentialChoice } from '$lib/api/credentialScope';

vi.mock('$lib/api/credentialScope', () => ({
	CredentialChoiceConflict: class extends Error {},
	loadCredentialChoice: vi.fn(), loadScopeOptions: vi.fn(), saveCredentialChoice: vi.fn(),
}));

const selection = { everyone: false, projects: ['p'], outside: false, agents: [] };
const options = { projects: [{ id: 'p', name: 'Project', status: 'active' }], agents: [
	{ id: 'a', title: 'Bookkeeper', project_id: 'p', project_status: 'active', active: 1 },
	{ id: 'b', title: 'Outside agent', project_id: null, project_status: null, active: 1 },
], hidden_matched_agents: [] };
let host: HTMLDivElement;
let component: ReturnType<typeof mount>;

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	vi.mocked(loadCredentialChoice).mockResolvedValue({ selection, revision: 12 });
	vi.mocked(loadScopeOptions).mockResolvedValue(options);
});
afterEach(async () => { if (component) await unmount(component); host.remove(); vi.resetAllMocks(); });

async function open(kind: 'login' | 'item' = 'login') {
	const saved = vi.fn();
	component = mount(CredentialScopePicker, { target: host, props: { kind, id: 'id', name: 'the login', site: 'example.com', onClose: vi.fn(), onSaved: saved } });
	await vi.waitFor(() => expect(document.body.textContent).toContain('Project'));
	return saved;
}
function checkbox(name: string): HTMLInputElement {
	const label = [...document.body.querySelectorAll('label')].find((row) => row.textContent?.trim() === name);
	if (!label) throw new Error(`No choice for ${name}`);
	return label.querySelector('input')!;
}

it('expands agents, previews narrowing and saves the revision the person saw', async () => {
	const saved = await open();
	(document.body.querySelector('button[aria-label="Expand Project"]') as HTMLButtonElement).click();
	flushSync();
	expect(checkbox('Bookkeeper').checked).toBe(true);
	expect(checkbox('Bookkeeper').disabled).toBe(true);
	checkbox('Project').click();
	flushSync();
	expect(document.body.textContent).toContain('Access will be removed from Bookkeeper, future agents in Project.');
	checkbox('Bookkeeper').click();
	flushSync();
	vi.mocked(saveCredentialChoice).mockResolvedValue({ selection: { ...selection, projects: [], agents: ['a'] }, revision: 13 });
	[...document.body.querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Save')!.click();
	await vi.waitFor(() => expect(saved).toHaveBeenCalledOnce());
	expect(saveCredentialChoice).toHaveBeenCalledWith('login', 'id', { selection: { ...selection, projects: [], agents: ['a'] }, revision: 12, signs_out: false });
});

it('treats Everyone as exclusive and keeps the prior checks when toggled back', async () => {
	await open();
	checkbox('Everyone').click();
	flushSync();
	expect(checkbox('Project').checked).toBe(true);
	expect(checkbox('Project').disabled).toBe(true);
	checkbox('Everyone').click();
	flushSync();
	expect(checkbox('Project').checked).toBe(true);
	expect(checkbox('Project').disabled).toBe(false);
});

it('explains what happens when the last chosen recipient is removed', async () => {
	await open();
	checkbox('Project').click();
	flushSync();
	expect(document.body.textContent).toContain("No one: agents ask you for approval to fill each time; scripts and commands can’t use it.");
});

it.each(['login', 'item'] as const)('shows sign-out warning only for a narrowed login (%s)', async (kind) => {
	await open(kind);
	const warning = 'Saving signs the shared browser out of example.com.';
	expect(document.body.textContent).not.toContain(warning);
	checkbox('Project').click();
	flushSync();
	if (kind === 'login') expect(document.body.textContent).toContain(warning);
	else expect(document.body.textContent).not.toContain(warning);
	checkbox('Project').click();
	flushSync();
	expect(document.body.textContent).not.toContain(warning);
});

it.each(['login', 'item'] as const)('sends whether the sign-out warning is shown (%s)', async (kind) => {
	await open(kind);
	checkbox('Project').click();
	flushSync();
	const shown = document.body.textContent!.includes('Saving signs the shared browser out of example.com.');
	vi.mocked(saveCredentialChoice).mockResolvedValue({ selection: { ...selection, projects: [] }, revision: 13 });
	[...document.body.querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Save')!.click();
	await vi.waitFor(() => expect(saveCredentialChoice).toHaveBeenCalledWith(kind, 'id', expect.objectContaining({ signs_out: shown })));
});

it('warns when Everyone becomes narrower, even with no listed agents', async () => {
	vi.mocked(loadCredentialChoice).mockResolvedValue({ selection: { everyone: true, projects: [], outside: false, agents: [] }, revision: 12 });
	vi.mocked(loadScopeOptions).mockResolvedValue({ projects: [], agents: [], hidden_matched_agents: [] });
	component = mount(CredentialScopePicker, { target: host, props: { kind: 'login', id: 'id', name: 'the login', site: 'example.com', onClose: vi.fn(), onSaved: vi.fn() } });
	await vi.waitFor(() => expect(checkbox('Everyone').checked).toBe(true));
	checkbox('Everyone').click();
	flushSync();
	expect(document.body.textContent).toContain('Saving signs the shared browser out of example.com.');
});

it('warns when removing outside access from an archived unlisted agent', async () => {
	vi.mocked(loadCredentialChoice).mockResolvedValue({ selection: { everyone: false, projects: [], outside: true, agents: [] }, revision: 12 });
	vi.mocked(loadScopeOptions).mockResolvedValue({ projects: [], agents: [], hidden_matched_agents: [{ id: 'archived', project_id: null }] });
	component = mount(CredentialScopePicker, { target: host, props: { kind: 'login', id: 'id', name: 'the login', site: 'example.com', onClose: vi.fn(), onSaved: vi.fn() } });
	await vi.waitFor(() => expect(checkbox('Workspace chats').checked).toBe(true));
	checkbox('Workspace chats').click();
	flushSync();
	const footer = document.body.querySelector('.foot-content')!;
	const statuses = [...footer.querySelectorAll('[role="status"]')];
	expect(statuses.map((node) => node.textContent)).toEqual([
		'Access will be removed from future Workspace chats.',
		'Saving signs the shared browser out of example.com.',
	]);
	checkbox('Workspace chats').click();
	flushSync();
	expect(footer.textContent).not.toContain('Saving signs the shared browser out of');
});

it('shows Workspace chats when searching for workspace', async () => {
	await open();
	const search = document.body.querySelector<HTMLInputElement>('input[placeholder="Search agents and projects"]')!;
	search.value = 'workspace';
	search.dispatchEvent(new Event('input', { bubbles: true }));
	flushSync();
	expect(checkbox('Workspace chats')).not.toBeNull();
});

it('keeps the edit and shows a conflict next to Save', async () => {
	const saved = await open();
	checkbox('Project').click();
	flushSync();
	vi.mocked(saveCredentialChoice).mockRejectedValue(new CredentialChoiceConflict('Review the changed choice.'));
	[...document.body.querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Save')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Review the changed choice.'));
	expect(loadCredentialChoice).toHaveBeenCalledOnce();
	expect(loadScopeOptions).toHaveBeenCalledOnce();
	expect(checkbox('Project').checked).toBe(false);
	expect(document.body.querySelector('.foot-content [role="alert"]')?.textContent).toBe('Review the changed choice.');
	expect(document.body.querySelector('.picker [role="alert"]')).toBeNull();
	expect(saved).not.toHaveBeenCalled();
});

it('returns a provisional choice on Done without saving or loading it', async () => {
	const saved = vi.fn();
	component = mount(CredentialScopePicker, { target: host, props: { kind: 'login', id: '', name: 'the login', provisional: { selection, options, expandProject: 'p' }, onClose: vi.fn(), onSaved: saved } });
	await vi.waitFor(() => expect(checkbox('Bookkeeper').checked).toBe(true));
	checkbox('Project').click();
	flushSync();
	checkbox('Bookkeeper').click();
	flushSync();
	[...document.body.querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Done')!.click();
	await vi.waitFor(() => expect(saved).toHaveBeenCalledOnce());
	expect(saved).toHaveBeenCalledWith({ selection: { ...selection, projects: [], agents: ['a'] }, revision: 0 }, options);
	expect(loadCredentialChoice).not.toHaveBeenCalled();
	expect(loadScopeOptions).not.toHaveBeenCalled();
	expect(saveCredentialChoice).not.toHaveBeenCalled();
});

it('shows a stale-save error without claiming the choice saved', async () => {
	const saved = await open();
	vi.mocked(saveCredentialChoice).mockRejectedValue(new Error('This choice changed.'));
	[...document.body.querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Save')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('This choice changed.'));
	expect(saved).not.toHaveBeenCalled();
});
