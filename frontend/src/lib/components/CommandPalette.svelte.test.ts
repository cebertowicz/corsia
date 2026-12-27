import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import CommandPalette from './CommandPalette.svelte';
import { paletteOpen } from '$lib/stores/palette';
import { threads, coordinationThreads } from '$lib/stores/threads';
import { _setProjectsForTests } from '$lib/stores/projects';

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let onPickProject: ReturnType<typeof vi.fn>;
let onPickConversation: ReturnType<typeof vi.fn>;
let onNewChat: ReturnType<typeof vi.fn>;
let onGoWorkspace: ReturnType<typeof vi.fn>;

function renderPalette() {
	component = mount(CommandPalette, {
		target: host,
		props: {
			onPickProject,
			onPickConversation,
			onNewChat,
			onGoWorkspace,
		},
	});
	paletteOpen.set(true);
	flushSync();
}

/** Presses a key on the focused element as a browser does: the key event first, then on Enter a button's own click unless a handler prevented it. */
function press(key: string) {
	const target = document.activeElement as HTMLElement;
	const allowed = target.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
	if (key === 'Enter' && allowed && target instanceof HTMLButtonElement) target.click();
	flushSync();
}

function focusButton(name: string) {
	const button = [...host.querySelectorAll('button')].find((b) => (b.getAttribute('aria-label') ?? b.textContent?.trim()) === name)!;
	button.focus();
	expect(document.activeElement).toBe(button);
}

function typeQuery(value: string) {
	const input = host.querySelector('input')!;
	input.value = value;
	input.dispatchEvent(new Event('input', { bubbles: true }));
	flushSync();
}

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	_setProjectsForTests([
		{ id: 'project-alpha', name: 'Alpha', status: 'active', accent_color: null },
		{ id: 'project-archived', name: 'Archived Atlas', status: 'archived', accent_color: null },
	]);
	threads.set([
		{
			id: 'conversation-beta', user_id: 'user-1', profile: 'personal', title: 'Beta conversation',
			model: 'test', created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z',
		},
	]);
	onPickProject = vi.fn();
	onPickConversation = vi.fn();
	onNewChat = vi.fn();
	onGoWorkspace = vi.fn();
	Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
});

afterEach(() => {
	paletteOpen.set(false);
	threads.set([]);
	coordinationThreads.set([]);
	_setProjectsForTests([]);
	if (component) unmount(component);
	component = null;
	host.remove();
	delete (HTMLElement.prototype as { scrollIntoView?: unknown }).scrollIntoView;
});

describe('CommandPalette query results', () => {
	it('finds coordination threads by their stored names', () => {
		coordinationThreads.set([
			{ id: 'corsia', user_id: 'user-1', profile: 'personal', title: 'CORSIA', model: null, coordination: 'corsia', created_at: '2026-10-02', updated_at: '2026-10-02' },
			{ id: 'alpha', user_id: 'user-1', profile: 'personal', title: 'Alpha Conductor', model: null, coordination: 'conductor', project_id: 'project-alpha', created_at: '2026-10-03', updated_at: '2026-10-03' },
		]);
		renderPalette();
		typeQuery('conductor');
		expect(host.textContent).toContain('Alpha Conductor');
		host.querySelector<HTMLButtonElement>('.res.sel')!.click();
		expect(onPickConversation).toHaveBeenCalledWith('alpha');
		paletteOpen.set(true);
		flushSync();
		typeQuery('corsia');
		expect(host.textContent).toContain('CORSIA');
	});
	it('hides unmatched actions while showing empty result groups', () => {
		renderPalette();
		typeQuery('no-match');

		expect(host.textContent).not.toContain('New chat');
		expect(host.textContent).not.toContain('Go to workspace');
		expect(host.textContent).not.toContain('New project');
		expect(host.textContent).toContain('No matching projects.');
		expect(host.textContent).toContain('No matching chats.');
	});

	it('hides archived projects in empty and matching-query results', () => {
		renderPalette();

		expect(host.textContent).toContain('Alpha');
		expect(host.textContent).not.toContain('Archived');
		expect(host.textContent).not.toContain('Archived Atlas');

		typeQuery('atlas');

		expect(host.textContent).not.toContain('Archived');
		expect(host.textContent).not.toContain('Archived Atlas');
	});

	it('highlights the first visible match and Enter invokes that match', () => {
		renderPalette();
		typeQuery('alpha');

		expect(host.querySelector('.res.sel')?.textContent).toContain('Alpha');
		window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));

		expect(onPickProject).toHaveBeenCalledWith(expect.objectContaining({ id: 'project-alpha' }));
		expect(onPickConversation).not.toHaveBeenCalled();
	});

});

describe('CommandPalette Enter', () => {
	const ran = () => [onNewChat, onGoWorkspace, onPickProject, onPickConversation].map((run) => run.mock.calls.length);

	it('on Close search closes the palette and runs nothing', () => {
		renderPalette();
		focusButton('Close search');
		press('Enter');

		expect(get(paletteOpen)).toBe(false);
		expect(ran()).toEqual([0, 0, 0, 0]);
	});

	it('on a focused result runs that result once, not the highlighted one', () => {
		renderPalette();
		expect(host.querySelector('.res.sel')?.textContent).toContain('New chat');
		focusButton('Alpha');
		press('Enter');

		expect(onPickProject).toHaveBeenCalledWith(expect.objectContaining({ id: 'project-alpha' }));
		expect(ran()).toEqual([0, 0, 1, 0]);
	});

	it('in the search box runs the highlighted result', () => {
		renderPalette();
		host.querySelector('input')!.focus();
		press('ArrowDown');
		press('Enter');

		expect(ran()).toEqual([0, 1, 0, 0]);
	});

	it('on a button behind the palette runs the highlighted result and leaves that button alone', () => {
		const behind = document.createElement('button');
		const pressed = vi.fn();
		behind.addEventListener('click', pressed);
		host.before(behind);
		renderPalette();
		behind.focus();
		press('Enter');
		behind.remove();

		expect(pressed).not.toHaveBeenCalled();
		expect(ran()).toEqual([1, 0, 0, 0]);
	});

	it.each(['Close search', 'Alpha'])('after an arrow key runs the highlighted result, also from %s', (name) => {
		renderPalette();
		focusButton(name);
		press('ArrowDown');
		press('Enter');

		expect(ran()).toEqual([0, 1, 0, 0]);
	});
});
