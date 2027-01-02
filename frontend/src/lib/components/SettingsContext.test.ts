import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import SettingsContext from './SettingsContext.svelte';
import { token } from '$lib/stores/auth';
import { coreSettings } from '$lib/stores/settings';
import { projects } from '$lib/stores/projects';
import { threadWorkspaces } from '$lib/stores/artifactWorkspace';
import { activeThreadId } from '$lib/stores/threads';
import { contextAttachTarget } from '$lib/stores/contextAttach';
import { recordSettingsHomeThread, resetSettingsNavigation } from '$lib/stores/settingsNavigation';
import { showArtifactThreadRequest } from '$lib/openArtifactInThread';

let host: HTMLElement;
let component: Record<string, unknown> | null = null;

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	token.set('test-token');
	activeThreadId.set(null);
	resetSettingsNavigation();
	threadWorkspaces.set({});
	projects.set([]);
	coreSettings.set({
		workspace_context_files: [
			{
				source_id: 'workspace-context:AGENTS.md',
				name: 'AGENTS.md',
				label: 'AGENTS.md',
				path: '/Users/alice/Documents/AGENTS.md',
				exists: true,
				editable: false,
				owner_surface: 'document-viewer',
			},
		],
	} as never);
	vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ projects: [] }) })));
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	token.set(null);
	activeThreadId.set(null);
	resetSettingsNavigation();
	threadWorkspaces.set({});
	coreSettings.set(null);
	contextAttachTarget.set(null);
	showArtifactThreadRequest.set(null);
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

const row = (name: string) => host.querySelector<HTMLElement>(`[data-settings-row="${name}"]`);

describe('SettingsContext', () => {
	it('opens a context file as a tab in the thread Settings was opened over', () => {
		recordSettingsHomeThread('settings', 'home-thread');
		component = mount(SettingsContext, { target: host, props: {} });
		flushSync();

		expect(host.textContent).toContain('All projects');
		row('AGENTS.md')!.querySelector<HTMLButtonElement>('button')!.click();

		// Read-only bootstrap files still need a home thread, so their comments have somewhere to route.
		const tabs = get(threadWorkspaces)['home-thread']?.tabs ?? [];
		expect(tabs).toHaveLength(1);
		expect(tabs[0]).toMatchObject({ path: '/Users/alice/Documents/AGENTS.md', title: 'AGENTS.md' });
		expect(get(showArtifactThreadRequest)).toEqual({ threadId: 'home-thread' });
	});

	it('Remove names the chosen row’s saved entry, not the list or the file it leads to', async () => {
		// CLAUDE.md is a link to AGENTS.md: two rows, one path.
		coreSettings.update((settings) => {
			const [agents] = settings!.workspace_context_files!;
			const link = { ...agents, source_id: 'workspace-context:CLAUDE.md', name: 'CLAUDE.md', label: 'CLAUDE.md' };
			return { ...settings!, workspace_context_files: [agents, link] };
		});
		component = mount(SettingsContext, { target: host, props: {} });
		flushSync();

		row('CLAUDE.md')!.dispatchEvent(
			new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 8, clientY: 8 }),
		);
		flushSync();
		[...document.querySelectorAll<HTMLElement>('[role="menuitem"]')]
			.find((item) => item.textContent?.includes('Remove from context'))!.click();

		await vi.waitFor(() => {
			const call = vi.mocked(fetch).mock.calls.find((c) => String(c[0]) === '/api/context/bootloader');
			expect(call?.[1]?.method).toBe('PATCH');
			expect(JSON.parse(String(call?.[1]?.body))).toEqual({ scope: 'workspace', remove: 'CLAUDE.md' });
		});
	});

	it('leaves the row unopenable when no thread can own the tab', () => {
		component = mount(SettingsContext, { target: host, props: {} });
		flushSync();

		expect(row('AGENTS.md')).toBeTruthy();
		expect(row('AGENTS.md')!.querySelector('button')).toBeNull();
		expect(get(threadWorkspaces)).toEqual({});
	});

	it('starts workspace context attach mode and returns to Settings › Context', () => {
		const onBrowseContextFiles = vi.fn();
		component = mount(SettingsContext, { target: host, props: { onBrowseContextFiles } });
		flushSync();

		Array.from(host.querySelectorAll<HTMLButtonElement>('button'))
			.find((button) => button.textContent?.trim() === 'Add existing')
			?.click();

		expect(onBrowseContextFiles).toHaveBeenCalledTimes(1);
		expect(get(contextAttachTarget)).toEqual({
			scope: 'workspace',
			targetLabel: 'Workspace context',
			existingFiles: ['/Users/alice/Documents/AGENTS.md'],
			returnTo: 'settings',
			returnSection: 'context',
		});
	});

	it('with no thread on screen, opens a context file beside the CORSIA agent\'s thread', async () => {
		vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => ({
			ok: true,
			json: async () => (String(input).startsWith('/api/corsia-agent') ? { thread_id: 'corsia-thread' } : { projects: [] }),
		})));
		component = mount(SettingsContext, { target: host, props: {} });
		flushSync();

		await vi.waitFor(() => expect(row('AGENTS.md')!.querySelector('button')).toBeTruthy());
		row('AGENTS.md')!.querySelector<HTMLButtonElement>('button')!.click();

		expect(get(threadWorkspaces)['corsia-thread']?.tabs.map((tab) => tab.title)).toEqual(['AGENTS.md']);
		expect(get(showArtifactThreadRequest)).toEqual({ threadId: 'corsia-thread' });
		expect(host.textContent).not.toContain('Open a chat to view this.');
	});

	it('with no thread on screen and none for the workspace, the row is text and says what to do', async () => {
		component = mount(SettingsContext, { target: host, props: {} });
		flushSync();

		await vi.waitFor(() => expect(host.textContent).toContain('Open a chat to view this.'));
		expect(row('AGENTS.md')!.querySelector('button')).toBeNull();
	});

	it('a failed lookup says so instead of claiming there is no thread, and Retry asks again', async () => {
		let lookupOk = false;
		const fetchStub = vi.fn(async (input: RequestInfo | URL) => {
			if (!String(input).startsWith('/api/corsia-agent')) return { ok: true, json: async () => ({ projects: [] }) };
			return lookupOk ? { ok: true, json: async () => ({ thread_id: 'corsia-thread' }) } : { ok: false, json: async () => ({}) };
		});
		vi.stubGlobal('fetch', fetchStub);
		component = mount(SettingsContext, { target: host, props: {} });
		flushSync();

		await vi.waitFor(() => expect(host.textContent).toContain("Couldn’t find where to open these."));
		expect(host.textContent).not.toContain('Open a chat to view this.');
		expect(row('AGENTS.md')!.querySelector('button')).toBeNull();

		lookupOk = true;
		Array.from(host.querySelectorAll<HTMLButtonElement>('button')).find((button) => button.textContent?.trim() === 'Retry')!.click();
		await vi.waitFor(() => expect(row('AGENTS.md')!.querySelector('button')).toBeTruthy());
		expect(host.textContent).not.toContain("Couldn’t find where to open these.");
	});
});
