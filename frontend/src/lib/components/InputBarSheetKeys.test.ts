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

/** A mouse press as a browser makes it: the button takes focus only when nothing cancels the press. */
function mousePress(chip: HTMLElement) {
	const sent = ['pointerdown', 'mousedown'].map((type) =>
		chip.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true })));
	if (sent.every(Boolean)) chip.focus();
	chip.click();
	flushSync();
}

/** A field beside the chat that has the caret, and cancels what is written in it on Escape, as a comment box does. */
function fieldWithCaret() {
	const field = document.body.appendChild(document.createElement('textarea'));
	const cancelled = vi.fn();
	field.addEventListener('keydown', (event) => { if (event.key === 'Escape') cancelled(); });
	field.focus();
	return { field, cancelled };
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

	it.each([0, 1, 2, 3])('Escape closes sheet %i, and nothing else, when it was opened with the caret in a field beside the chat', (index) => {
		const { field, cancelled } = fieldWithCaret();
		mousePress(chips()[index]);
		expect(sheet()).not.toBeNull();
		expect(document.activeElement).toBe(field);
		press('Escape');
		expect(sheet()).toBeNull();
		expect(cancelled).not.toHaveBeenCalled();
		expect(document.activeElement).toBe(field);
		press('Escape');
		expect(cancelled).toHaveBeenCalledTimes(1);
	});

	it('Tab enters the sheet from the field the caret was in, and Escape then returns to the chip', () => {
		fieldWithCaret();
		mousePress(chips()[1]);
		press('Shift');
		press('Tab', undefined, { shiftKey: true });
		expect(document.activeElement).toBe(focusableElements(sheet()!).at(-1));
		press('Escape');
		expect(sheet()).toBeNull();
		expect(document.activeElement).toBe(chips()[1]);
	});

	it('gives the keys back to that field once the person types in it again', () => {
		const { field, cancelled } = fieldWithCaret();
		mousePress(chips()[1]);
		press('a');
		expect(press('Tab').defaultPrevented).toBe(false);
		press('Escape');
		expect(cancelled).toHaveBeenCalledTimes(1);
		expect(sheet()).not.toBeNull();
		expect(document.activeElement).toBe(field);
	});

	it.each(['ArrowDown', 'Enter', 'a'])('keeps the keys after %s on a button beside the chat, which takes no typing', (key) => {
		const button = document.body.appendChild(document.createElement('button'));
		button.focus();
		mousePress(chips()[1]);
		expect(document.activeElement).toBe(button);
		expect(press(key).defaultPrevented).toBe(false);
		press('Tab');
		expect(document.activeElement).toBe(focusableElements(sheet()!)[0]);
		button.focus();
		press(key);
		press('Escape');
		expect(sheet()).toBeNull();
		expect(document.activeElement).toBe(button);
	});

	it('opening a sheet in another composer closes this one, so Escape closes the sheet just opened', async () => {
		const beside = document.body.appendChild(document.createElement('div'));
		const other = mount(InputBar, { target: beside, props: { onSend: vi.fn(), threadId: 'side-thread' } });
		flushSync();
		const otherChip = beside.querySelector<HTMLElement>('[data-sheet-trigger]')!;
		mousePress(chips()[0]);
		mousePress(otherChip);
		expect(sheet()).toBeNull();
		expect(beside.querySelector('.action-sheet')).not.toBeNull();
		press('Escape', document.body);
		expect(beside.querySelector('.action-sheet')).toBeNull();
		expect(document.activeElement).toBe(otherChip);
		await unmount(other);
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

describe('a sheet above the composer while a comment is picked in the chat\'s margin', () => {
	let picked: string | null;

	beforeEach(async () => {
		vi.stubGlobal('CSS', { escape: (value: string) => value });
		await unmount(component);
		picked = null;
		component = mount(InputBar, { target: host, props: {
			onSend: vi.fn(), marginComments: true,
			get selectedCommentId() { return picked; },
			set selectedCommentId(id: string | null) { picked = id; },
		} });
		flushSync();
		picked = 'one';
	});

	it.each([0, 1, 2, 3])('Escape closes sheet %i and keeps the comment picked; the next Escape lets the comment go', (index) => {
		const chip = chips()[index];
		chip.focus();
		open(chip);
		press('Escape');
		expect(sheet()).toBeNull();
		expect(picked).toBe('one');
		press('Escape');
		expect(picked).toBeNull();
	});

	it('Escape still lets the comment go when the person is typing beside the chat, where the open sheet takes no keys', () => {
		fieldWithCaret();
		mousePress(chips()[1]);
		press('a');
		press('Escape');
		expect(sheet()).not.toBeNull();
		expect(picked).toBeNull();
	});
});

describe('the Add model window opened from the model sheet', () => {
	const recommended = {
		name: 'Gemma 4 31B IT', repository: 'google/gemma-4-31b-it', download_size_bytes: 20e9, download_size_gb: 20, context_window: 262144,
		quantization_bits: 4, relative_speed: 0.85, smarts_level: 4, tokens_per_second: 24, resident_bytes: 22e9, disk: { state: 'ready' },
	};
	const requests: string[] = [];
	const dialog = () => document.querySelector<HTMLElement>('.modal-layer [role="dialog"]');
	const control = (name: string) => [...document.querySelectorAll<HTMLElement>('button')].find((button) => button.textContent?.trim().startsWith(name));

	async function openAddModel() {
		requests.length = 0;
		vi.stubGlobal('fetch', vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
			const path = String(url);
			if (init?.method && init.method !== 'GET') requests.push(`${init.method} ${path.split('?')[0]}`);
			const body = path.includes('/local/recommendations') ? { state: 'ready', memory_gb: 64, disk_free_gb: 200, recommended_repository: recommended.repository, models: [recommended] }
				: path.includes('/providers/sources') ? { sources: [{ source: 'omlx', name: 'Local model', state: 'ready', eligible: true, corsia_omlx: true, corsia_omlx_online: true, settings_download: null }] }
					: { models: catalog, preview };
			return { ok: true, status: 200, json: async () => body };
		}));
		open(chips().find((chip) => chip.textContent?.includes('Model One'))!);
		await vi.waitFor(() => { flushSync(); expect(control('Add a local model')).toBeDefined(); });
		mousePress(control('Add a local model')!);
		await vi.waitFor(() => { flushSync(); expect(control('Speed')).toBeDefined(); });
	}

	it('stays open when its controls are pressed, and they work', async () => {
		await openAddModel();
		mousePress(control('Speed')!);
		expect(dialog(), 'the window after a press on Speed').not.toBeNull();
		expect(control('Speed')!.getAttribute('aria-checked')).toBe('true');
		mousePress(control('Download')!);
		await vi.waitFor(() => expect(requests).toEqual(['POST /api/providers/local/downloads']));
		expect(dialog(), 'the window after a press on Download').not.toBeNull();
		// A toast is drawn over the window, outside it.
		mousePress(document.body.appendChild(document.createElement('button')));
		expect(dialog(), 'the window after a press on a toast').not.toBeNull();
		expect(sheet()).not.toBeNull();
	});

	it('closes alone on a press beside it, as with Escape, and the next press outside closes the sheet', async () => {
		await openAddModel();
		mousePress(document.querySelector<HTMLElement>('.modal-layer .bg')!);
		await vi.waitFor(() => { flushSync(); expect(document.querySelector('.modal-layer')).toBeNull(); });
		expect(sheet()).not.toBeNull();
		mousePress(document.body);
		expect(sheet()).toBeNull();
	});
});
