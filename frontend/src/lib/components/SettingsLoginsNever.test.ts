import { mount, unmount } from 'svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import SettingsLogins from './SettingsLogins.svelte';
import { NeverSiteServerError, listNeverSites, listSavedLogins, removeNeverSite } from '$lib/stores/savedLogins';

vi.mock('$lib/stores/savedLogins', async (original) => ({
	...(await original<object>()),
	listNeverSites: vi.fn(), listSavedLogins: vi.fn(), removeNeverSite: vi.fn(),
}));

let host: HTMLDivElement;
let component: ReturnType<typeof mount>;
const props = { choices: {}, names: { project_names: {}, agent_names: {} }, choicesLoading: false, onChoiceSaved: vi.fn() };

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	vi.mocked(listSavedLogins).mockResolvedValue([]);
	vi.mocked(listNeverSites).mockResolvedValue(['https://example.com']);
	vi.mocked(removeNeverSite).mockResolvedValue(undefined);
});
afterEach(async () => { if (component) await unmount(component); host.remove(); vi.resetAllMocks(); });

it('removes a Never choice and hides the list when it is empty', async () => {
	component = mount(SettingsLogins, { target: host, props });
	await vi.waitFor(() => expect(host.textContent).toContain('Never offer to save'));
	(host.querySelector('button[aria-label="Remove example.com, so saving is offered again"]') as HTMLButtonElement).click();
	await vi.waitFor(() => expect(host.textContent).not.toContain('Never offer to save'));
	expect(removeNeverSite).toHaveBeenCalledWith('https://example.com');
});

it('keeps a Never choice and reports an error if removal fails', async () => {
	vi.mocked(removeNeverSite).mockRejectedValue(new Error('offline'));
	component = mount(SettingsLogins, { target: host, props });
	await vi.waitFor(() => expect(host.textContent).toContain('Never offer to save'));
	(host.querySelector('button[aria-label="Remove example.com, so saving is offered again"]') as HTMLButtonElement).click();
	await vi.waitFor(() => expect(host.querySelector('[role="alert"]')?.textContent).toContain('CORSIA didn’t answer. Try again.'));
	expect(host.textContent).toContain('Never offer to save');
});

it('reports an answered server failure and leaves the choice available', async () => {
	vi.mocked(removeNeverSite).mockRejectedValue(new NeverSiteServerError());
	component = mount(SettingsLogins, { target: host, props });
	await vi.waitFor(() => expect(host.textContent).toContain('Never offer to save'));
	const remove = host.querySelector<HTMLButtonElement>('button[aria-label="Remove example.com, so saving is offered again"]')!;
	remove.click();
	await vi.waitFor(() => expect(host.querySelector('[role="alert"]')?.textContent).toContain('Nothing changed. Try again.'));
	expect(remove.disabled).toBe(false);
});

it('shows the Never list loading state while the list is pending', async () => {
	vi.mocked(listNeverSites).mockReturnValue(new Promise<string[]>(() => {}));
	component = mount(SettingsLogins, { target: host, props });
	// The logins list has its own role="status" (SettingsLogins.svelte:164), so the assertion reads every
	// status node rather than the first one.
	await vi.waitFor(() => expect(
		[...host.querySelectorAll('[role="status"]')].some((node) => node.textContent?.includes('Loading sites')),
	).toBe(true));
	expect(host.textContent).not.toContain('Never offer to save');
});

it('names what the Never list’s Remove does, because the visible word alone does not', async () => {
	// The row sits under "Never offer to save", so "Remove" alone would not say what comes back.
	component = mount(SettingsLogins, { target: host, props });
	await vi.waitFor(() => expect(host.textContent).toContain('Never offer to save'));
	const remove = host.querySelector('button[aria-label="Remove example.com, so saving is offered again"]') as HTMLButtonElement;
	expect(remove).toBeTruthy();
	expect(remove.textContent?.trim()).toBe('Remove');
});

it('reports a Never list load failure and asks again through its Retry', async () => {
	vi.mocked(listNeverSites).mockRejectedValue(new Error('offline'));
	component = mount(SettingsLogins, { target: host, props });
	await vi.waitFor(() => expect(host.querySelector('[role="alert"]')?.textContent).toBe('Couldn’t load these sites.'));
	const retry = [...host.querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Retry') as HTMLButtonElement;
	expect(retry).toBeTruthy();
	retry.click();
	await vi.waitFor(() => expect(listNeverSites).toHaveBeenCalledTimes(2));
});
