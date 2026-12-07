import { mount, unmount } from 'svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import SettingsLogins from './SettingsLogins.svelte';
import { listNeverSites, listSavedLogins, removeNeverSite } from '$lib/stores/savedLogins';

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
	await vi.waitFor(() => expect(host.textContent).toContain('Never offered'));
	(host.querySelector('button[aria-label="Remove example.com from Never offered"]') as HTMLButtonElement).click();
	await vi.waitFor(() => expect(host.textContent).not.toContain('Never offered'));
	expect(removeNeverSite).toHaveBeenCalledWith('https://example.com');
});

it('keeps a Never choice and reports an error if removal fails', async () => {
	vi.mocked(removeNeverSite).mockRejectedValue(new Error('offline'));
	component = mount(SettingsLogins, { target: host, props });
	await vi.waitFor(() => expect(host.textContent).toContain('Never offered'));
	(host.querySelector('button[aria-label="Remove example.com from Never offered"]') as HTMLButtonElement).click();
	await vi.waitFor(() => expect(host.querySelector('[role="alert"]')?.textContent).toContain('Couldn’t update this site. Try again.'));
	expect(host.textContent).toContain('Never offered');
});
