import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('$lib/ws', () => ({ on: () => () => {}, sendMessage: vi.fn(), stopTurn: vi.fn() }));
vi.mock('$lib/product_events', () => ({ emitProductEvent: vi.fn() }));

import InputBar from './InputBar.svelte';
import { focusableElements } from '$lib/actions/focusTrap';
import { token } from '$lib/stores/auth';
import { connectionState } from '$lib/stores/connection';
import { activeModelId, models } from '$lib/stores/models';
import { clearAllContextUsage, contextPreviewByThread } from '$lib/stores/contextUsageByThread';
import { activeThreadId, threads } from '$lib/stores/threads';

const model = (id: string, name: string) => ({
	id, name, size: '', backend: 'network', speed: '', status: 'ready' as const,
	capabilities: {
		context_window_max: 262144, supports_vision: true, supports_tools: true, supports_reasoning: true,
		reasoning_config: { type: 'effort_levels' as const, values: ['low', 'medium', 'high'], default: 'medium' },
	},
});
const catalog = [model('network/one', 'Model One'), model('network/two', 'Model Two')];

const source = (source_id: string, origin_section: string, label: string) => ({
	source_id, origin_section, label, inclusion: 'included', prompt_tokens: 300,
	stable_reference: `/workspace/${label}`, freshness: 'fresh', reason: 'loaded', owner_surface: 'document-viewer',
});
const loadedPreview = {
	model_context_window: 1000, system_tokens: 0, tool_def_tokens: 0, history_tokens: 600, user_tokens: 0,
	total_used: 600, utilization: 0.6, token_source: 'measured', token_usage_available: true,
	snapshot_id: 'preview-1', was_trimmed: false, history_messages: 2,
	context_snapshot: { snapshot_id: 'preview-1', source_inventory: [
		source('workspace-file', 'workspace', 'WORKSPACE.md'), source('project-file', 'project', 'PROJECT.md'),
	] },
};
let preview: typeof loadedPreview | null = null;

let host: HTMLElement;
let component: ReturnType<typeof mount>;

beforeEach(() => {
	token.set('synthetic');
	connectionState.set('connected');
	activeThreadId.set('top-thread');
	activeModelId.set('network/one');
	models.set(catalog);
	threads.set([]);
	vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ models: catalog, preview }) })));
	host = document.createElement('div');
	document.body.appendChild(host);
	component = mount(InputBar, { target: host, props: { onSend: vi.fn() } });
	flushSync();
});

afterEach(async () => {
	await unmount(component);
	document.body.innerHTML = '';
	vi.unstubAllGlobals();
	preview = null;
	clearAllContextUsage();
	contextPreviewByThread.set(new Map());
	token.set(null);
	connectionState.set('disconnected');
	activeThreadId.set(null);
	activeModelId.set(null);
	models.set([]);
	threads.set([]);
});

const chips = () => [...host.querySelectorAll<HTMLElement>('[data-sheet-trigger]')];
const sheet = () => host.querySelector<HTMLElement>('.action-sheet');

function open(chip: HTMLElement) {
	chip.click();
	flushSync();
	expect(sheet()).not.toBeNull();
}

function press(key: string, target: EventTarget = document.activeElement ?? document.body, init: KeyboardEventInit = {}) {
	const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init });
	target.dispatchEvent(event);
	flushSync();
	return event;
}

describe('a sheet above the composer, by keyboard', () => {
	it('shows a chip for each of the four sheets, so every one is checked below', () => {
		expect(chips()).toHaveLength(4);
	});

	it.each([0, 1, 2, 3])('Escape closes sheet %i and leaves focus on the chip that opened it', (index) => {
		const chip = chips()[index];
		chip.focus();
		open(chip);
		const event = press('Escape');
		expect(sheet()).toBeNull();
		expect(document.activeElement).toBe(chip);
		// The page's own Escape, which closes the pane or the navigation, skips a prevented one.
		expect(event.defaultPrevented).toBe(true);
	});

	it.each([0, 1, 2, 3])('Escape reaches sheet %i when a click left focus on the page, as WebKit does', (index) => {
		const chip = chips()[index];
		open(chip);
		(document.activeElement as HTMLElement | null)?.blur();
		expect(document.activeElement).toBe(document.body);
		press('Escape');
		expect(sheet()).toBeNull();
		expect(document.activeElement).toBe(chip);
	});

	it.each([0, 1, 2, 3])('Tab enters sheet %i from its chip and goes round its controls, both ways', (index) => {
		const chip = chips()[index];
		chip.focus();
		open(chip);
		const controls = focusableElements(sheet()!);
		// Only the context sheet, still loading here, has nothing to stop at; Tab is then the browser's.
		if (!controls.length) {
			expect(sheet()!.classList.contains('context-sheet')).toBe(true);
			expect(press('Tab').defaultPrevented).toBe(false);
			return;
		}
		press('Tab');
		expect(document.activeElement).toBe(controls[0]);
		press('Tab', undefined, { shiftKey: true });
		expect(document.activeElement).toBe(controls.at(-1));
		press('Tab');
		expect(document.activeElement).toBe(controls[0]);
		press('Escape');
		expect(document.activeElement).toBe(chip);
	});

	// WebKit's own Tab skips buttons, so a step left to the browser there would leave the sheet. Option+Tab is the same key.
	it.each([1, 2].flatMap((index) => [{ index, altKey: false }, { index, altKey: true }]))(
		'moves through every control of sheet $index itself (Option held: $altKey)', ({ index, altKey }) => {
			open(chips()[index]);
			const controls = focusableElements(sheet()!);
			expect(controls.length).toBeGreaterThan(1);
			for (const control of [...controls, controls[0]]) {
				expect(press('Tab', undefined, { altKey }).defaultPrevented).toBe(true);
				expect(document.activeElement).toBe(control);
			}
			for (const control of [...controls].reverse()) {
				press('Tab', undefined, { altKey, shiftKey: true });
				expect(document.activeElement).toBe(control);
			}
		},
	);

	it('Tab goes round the loaded context sheet by its group headings, not the rows a closed group hides', async () => {
		preview = loadedPreview;
		const chip = chips()[3];
		chip.focus();
		open(chip);
		await vi.waitFor(() => { flushSync(); expect(sheet()!.querySelectorAll('details button')).toHaveLength(2); });
		expect(sheet()!.querySelector('details[open]')).toBeNull();
		const headings = [...sheet()!.querySelectorAll<HTMLElement>('summary')];

		press('Tab', undefined, { shiftKey: true });
		expect(document.activeElement).toBe(headings.at(-1));
		press('Tab');
		expect(document.activeElement).toBe(focusableElements(sheet()!)[0]);
	});

	it('leaves focus where the person put it', () => {
		open(chips()[1]);
		const field = host.querySelector<HTMLElement>('[role="textbox"]')!;
		field.tabIndex = 0; // jsdom does not focus an editable element without it
		field.focus();
		expect(document.activeElement).toBe(field);
		press('Escape');
		expect(sheet()).toBeNull();
		expect(document.activeElement).toBe(field);
	});

	it('leaves the keys to a dialog over it, to another part of the page, and to a layer that already took them', () => {
		open(chips()[1]);
		const elsewhere = document.body.appendChild(document.createElement('button'));
		elsewhere.focus();
		expect(press('Tab').defaultPrevented).toBe(false);
		press('Escape');
		expect(sheet()).not.toBeNull();

		const dialog = document.body.appendChild(document.createElement('div'));
		dialog.className = 'modal-layer';
		press('Escape', document.body);
		expect(press('Tab', document.body).defaultPrevented).toBe(false);
		expect(sheet()).not.toBeNull();
		dialog.remove();

		const taken = (event: Event) => event.preventDefault();
		document.body.addEventListener('keydown', taken);
		press('Escape', document.body);
		document.body.removeEventListener('keydown', taken);
		expect(sheet()).not.toBeNull();
	});

	it('takes no key once the sheet is closed', () => {
		const chip = chips()[1];
		chip.focus();
		open(chip);
		press('Escape');
		expect(press('Escape').defaultPrevented).toBe(false);
		expect(press('Tab').defaultPrevented).toBe(false);
	});
});
