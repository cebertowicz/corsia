import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import BrowserLeaf from './BrowserLeaf.svelte';
import phoneTyping from '../../../../backend/tests/fixtures/browser_phone_typing.json';
import ArtifactLeaf from './ArtifactLeaf.svelte';
import { emit } from '$lib/ws/events';
import { get } from 'svelte/store';
import { openBrowserPane, threadWorkspaces } from '$lib/stores/artifactWorkspace';
import { threads, type Thread } from '$lib/stores/threads';

class FakeSocket {
	static CONNECTING = 0;
	static OPEN = 1;
	static CLOSED = 3;
	static instances: FakeSocket[] = [];
	readyState = FakeSocket.CONNECTING;
	onopen: (() => void) | null = null;
	onmessage: ((event: { data: string }) => void) | null = null;
	onclose: (() => void) | null = null;
	sent: Record<string, unknown>[] = [];
	constructor(_url: string) { FakeSocket.instances.push(this); }
	send(raw: string) { this.sent.push(JSON.parse(raw)); }
	// Like a WebSocket: a close the page asks for is reported once, after the code that asked has run.
	close() { if (this.readyState === FakeSocket.CLOSED) return; this.readyState = FakeSocket.CLOSED; queueMicrotask(() => this.onclose?.()); }
	// The server or the network ends the connection.
	drop() { this.readyState = FakeSocket.CLOSED; this.onclose?.(); }
	open() { this.readyState = FakeSocket.OPEN; this.onopen?.(); }
	receive(message: Record<string, unknown>) { this.onmessage?.({ data: JSON.stringify(message) }); }
}

class TestPointerEvent extends MouseEvent {
	pointerId: number;
	pointerType: string;
	isPrimary = true;
	constructor(type: string, init: PointerEventInit = {}) {
		super(type, init);
		this.pointerId = init.pointerId ?? 1;
		this.pointerType = init.pointerType ?? 'mouse';
	}
}

let host: HTMLDivElement;
let component: ReturnType<typeof mount> | null = null;
let drawing: string[] = [];

function pointer(type: string, x: number, y: number, pointerType = 'mouse', pointerId = 1) {
	return new TestPointerEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: y, pointerId, pointerType });
}

function render() {
	host = document.createElement('div');
	document.body.appendChild(host);
	component = mount(BrowserLeaf, { target: host, props: { threadId: 'thread' } });
	flushSync();
	const socket = FakeSocket.instances[0];
	socket.open();
	socket.receive({ type: 'control', has_control: true });
	socket.receive({ type: 'frame', metadata: { deviceWidth: 100, deviceHeight: 50 }, data: '' });
	return { canvas: host.querySelector<HTMLCanvasElement>('canvas')!, socket };
}

beforeEach(() => {
	FakeSocket.instances = [];
	threadWorkspaces.set({});
	vi.stubGlobal('WebSocket', FakeSocket);
	vi.stubGlobal('PointerEvent', TestPointerEvent);
	vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
	vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true }));
	vi.stubGlobal('Image', class { naturalWidth = 100; naturalHeight = 50; src = ''; decode() { return Promise.resolve(); } });
	vi.spyOn(HTMLCanvasElement.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 100, 100));
	drawing = [];
	vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
		setTransform() {},
		save() {},
		restore() {},
		beginPath() {},
		rect() {},
		clip() {},
		clearRect(...area: number[]) { drawing.push(`clear ${area.join(',')}`); },
		drawImage(_image: unknown, ...area: number[]) { drawing.push(`draw ${area.slice(4).join(',')}`); },
	} as unknown as CanvasRenderingContext2D);
	Object.defineProperties(HTMLCanvasElement.prototype, {
		setPointerCapture: { configurable: true, value() {} },
		releasePointerCapture: { configurable: true, value() {} },
		hasPointerCapture: { configurable: true, value: () => true },
	});
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host?.remove();
	vi.restoreAllMocks();
	vi.unstubAllGlobals();
});

describe('BrowserLeaf drawing', () => {
	it.each([[700, 1400], [1400, 500]])('sends the %ix%i pane on connect and after following a tab', (width, height) => {
		vi.spyOn(HTMLCanvasElement.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, width, height));
		const { socket } = render();
		const appearances = () => socket.sent.filter(message => message.type === 'appearance');
		expect(appearances()).toEqual([{ type: 'appearance', width, height, scale: 1, scheme: 'dark' }]);
		socket.receive({ type: 'browser_target_changed' });
		expect(appearances()).toEqual([
			{ type: 'appearance', width, height, scale: 1, scheme: 'dark' },
			{ type: 'appearance', width, height, scale: 1, scheme: 'dark' },
		]);
	});
	it('resends the pane appearance after following another page target', () => {
		const { socket } = render();
		const appearances = () => socket.sent.filter(message => message.type === 'appearance');
		expect(appearances()).toHaveLength(1);
		socket.receive({ type: 'browser_target_changed' });
		expect(appearances()).toHaveLength(2);
		expect(appearances()[1]).toEqual(appearances()[0]);
	});
	it('clears the old letterbox when the page size changes inside an unchanged pane', async () => {
		const { socket } = render();
		await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
		drawing = [];
		socket.receive({ type: 'frame', metadata: { deviceWidth: 100, deviceHeight: 50 }, data: '' });
		await vi.waitFor(() => expect(drawing).toEqual(['clear 0,0,100,100', 'draw 0,25,100,50']));
		drawing = [];
		socket.receive({ type: 'frame', metadata: { deviceWidth: 50, deviceHeight: 50 }, data: '' });
		await vi.waitFor(() => expect(drawing).toEqual(['clear 0,0,100,100', 'draw 0,0,100,100']));
	});
});

describe('BrowserLeaf touch typing', () => {
	it('focuses a field for touch typing and forwards its text without retaining it', async () => {
		const { canvas, socket } = render();
		await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
		socket.receive({ type: 'text_fields', fields: [{ x: 10, y: 5, width: 40, height: 20, kind: 'email' }] });
		canvas.dispatchEvent(pointer('pointerdown', 20, 35, 'touch'));
		canvas.dispatchEvent(pointer('pointerup', 20, 35, 'touch'));
		flushSync();
		const input = host.querySelector<HTMLInputElement>('input[data-pane-field]');
		expect(input).not.toBeNull();
		expect(document.activeElement).toBe(input);
		expect(input?.inputMode).toBe('email');
		input!.value = 'x';
		input!.dispatchEvent(new Event('input', { bubbles: true }));
		expect(input!.value).toBe('');
		input!.value = 'yz';
		input!.dispatchEvent(new Event('input', { bubbles: true }));
		expect(input!.value).toBe('');
		const typing = socket.sent.filter(message => message.type === 'input_keyboard' || message.type === 'clipboard_paste');
		expect(typing.map(({ id: _id, ...message }) => message)).toEqual(phoneTyping);
		canvas.dispatchEvent(pointer('pointerdown', 90, 65, 'touch'));
		canvas.dispatchEvent(pointer('pointerup', 90, 65, 'touch'));
		expect(document.activeElement).not.toBe(input);
	});
	it('keeps the phone keyboard through a press elsewhere on the page and gives the pane the focus once the finger lifts', async () => {
		const { canvas, socket } = render();
		await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
		socket.receive({ type: 'text_fields', fields: [{ x: 10, y: 5, width: 40, height: 20, kind: 'password' }] });
		canvas.dispatchEvent(pointer('pointerdown', 20, 35, 'touch'));
		canvas.dispatchEvent(pointer('pointerup', 20, 35, 'touch'));
		const input = host.querySelector<HTMLInputElement>('[data-pane-field]')!;
		expect(document.activeElement).toBe(input);
		// Taking the focus at the press would close the keyboard while the finger is down, and the page would move under it.
		canvas.dispatchEvent(pointer('pointerdown', 90, 65, 'touch'));
		expect(document.activeElement).toBe(input);
		canvas.dispatchEvent(pointer('pointerup', 90, 65, 'touch'));
		expect(document.activeElement).toBe(canvas);
		expect(host.querySelector('[data-pane-field]')).toBeNull();
		const presses = socket.sent.filter(message => message.type === 'input_mouse' && message.eventType !== 'mouseMoved');
		expect(presses.slice(-2).map(({ eventType, x, y }) => [eventType, x, y])).toEqual([['mousePressed', 90, 40], ['mouseReleased', 90, 40]]);
	});
	it('presses a page button after a paste even when the long press that opened the Paste menu never ended', async () => {
		const { canvas, socket } = render();
		await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
		socket.receive({ type: 'text_fields', fields: [{ x: 10, y: 5, width: 40, height: 20, kind: 'password' }] });
		canvas.dispatchEvent(pointer('pointerdown', 20, 35, 'touch'));
		canvas.dispatchEvent(pointer('pointerup', 20, 35, 'touch'));
		const input = host.querySelector<HTMLInputElement>('[data-pane-field]')!;
		input.dispatchEvent(pointer('pointerdown', 20, 35, 'touch', 2));
		input.value = 'yz';
		input.dispatchEvent(new Event('input', { bubbles: true }));
		canvas.dispatchEvent(pointer('pointerdown', 90, 65, 'touch', 3));
		canvas.dispatchEvent(pointer('pointerup', 90, 65, 'touch', 3));
		const sent = socket.sent.filter(message => message.type === 'clipboard_paste' || message.type === 'input_mouse' && message.eventType !== 'mouseMoved');
		expect(sent.slice(-3).map(({ type, eventType, x, y }) => [type, eventType, x, y])).toEqual([['clipboard_paste', undefined, undefined, undefined], ['input_mouse', 'mousePressed', 90, 40], ['input_mouse', 'mouseReleased', 90, 40]]);
	});
	it('raises a tapped field once the phone keyboard opens after the tap, as a real phone opens it', async () => {
		vi.stubGlobal('innerHeight', 852);
		const viewport = Object.assign(new EventTarget(), { height: 852, offsetTop: 0 });
		vi.stubGlobal('visualViewport', viewport);
		const { canvas, socket } = render();
		await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
		const page = canvas.parentElement!;
		const lift = () => Number.parseFloat(page.style.getPropertyValue('--pane-lift')) || 0;
		// The pane starts 440 px down the window, so the field the canvas draws near its top is under a 472 px keyboard.
		vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
			return this === page ? new DOMRect(0, 440, 393, 412) : new DOMRect(0, 0, 0, 0);
		});
		socket.receive({ type: 'browser_password_page', visible: true });
		socket.receive({ type: 'text_fields', fields: [{ x: 10, y: 5, width: 40, height: 20, kind: 'password' }] });
		flushSync();
		const notice = () => host.querySelector('.password-notice');
		expect(notice()).not.toBeNull();
		canvas.dispatchEvent(pointer('pointerdown', 20, 35, 'touch'));
		canvas.dispatchEvent(pointer('pointerup', 20, 35, 'touch'));
		expect(document.activeElement).toBe(host.querySelector('[data-pane-field]'));
		// The tap's own fit runs before the keyboard is up, so only the keyboard's own resize can raise the field.
		expect(lift()).toBe(0);
		viewport.height = 472;
		viewport.dispatchEvent(new Event('resize'));
		// The field sits 30 px into the pane and is 20 px tall: 440 + 30 + 20 + 8 px gap - 472 = 26.
		expect(lift()).toBe(26);
		// While the person types into the field, the password notice leaves: on a short phone it would cover the field.
		flushSync();
		await vi.waitFor(() => expect(notice()).toBeNull());
		viewport.height = 852;
		viewport.dispatchEvent(new Event('resize'));
		expect(lift()).toBe(0);
		flushSync();
		expect(notice()).not.toBeNull();
	});
	it.each([
		['fails', (socket: FakeSocket) => socket.receive({ type: 'browser_state', state: 'error', reason: 'gone' })],
		['ends', (socket: FakeSocket) => socket.drop()],
	])('closes the keyboard target and drops the lift when the stream %s', async (_name, end) => {
		vi.stubGlobal('innerHeight', 852);
		const viewport = Object.assign(new EventTarget(), { height: 852, offsetTop: 0 });
		vi.stubGlobal('visualViewport', viewport);
		const { canvas, socket } = render();
		await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
		const page = canvas.parentElement!;
		vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
			return this === page ? new DOMRect(0, 440, 393, 412) : new DOMRect(0, 0, 0, 0);
		});
		socket.receive({ type: 'text_fields', fields: [{ x: 10, y: 5, width: 40, height: 20, kind: 'password' }] });
		canvas.dispatchEvent(pointer('pointerdown', 20, 35, 'touch'));
		canvas.dispatchEvent(pointer('pointerup', 20, 35, 'touch'));
		viewport.height = 472;
		viewport.dispatchEvent(new Event('resize'));
		expect(host.querySelector('[data-pane-field]')).not.toBeNull();
		expect(page.style.getPropertyValue('--pane-lift')).toBe('26px');
		end(socket);
		flushSync();
		expect(host.querySelector('[data-pane-field]')).toBeNull();
		expect(page.style.getPropertyValue('--pane-lift')).toBe('0px');
	});
	it('closes the keyboard target when the page moves focus away or the person drags', async () => {
		const { canvas, socket } = render();
		await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
		socket.receive({ type: 'text_fields', fields: [{ x: 10, y: 5, width: 40, height: 20, kind: 'password' }] });
		canvas.dispatchEvent(pointer('pointerdown', 20, 35, 'touch'));
		canvas.dispatchEvent(pointer('pointerup', 20, 35, 'touch'));
		const input = host.querySelector<HTMLInputElement>('[data-pane-field]')!;
		expect([input.type, input.autocomplete]).toEqual(['text', 'off']);
		input.dispatchEvent(pointer('pointerdown', 20, 35, 'touch'));
		input.dispatchEvent(pointer('pointerup', 20, 35, 'touch'));
		expect(document.activeElement).toBe(input);
		expect(socket.sent.filter(message => message.type === 'input_mouse' && message.eventType === 'mousePressed')).toHaveLength(2);
		input.dispatchEvent(pointer('pointerdown', 20, 35, 'touch'));
		window.dispatchEvent(pointer('pointermove', 35, 50, 'touch'));
		window.dispatchEvent(pointer('pointerup', 35, 50, 'touch'));
		expect(host.querySelector('[data-pane-field]')).toBeNull();
		canvas.dispatchEvent(pointer('pointerdown', 20, 35, 'touch'));
		canvas.dispatchEvent(pointer('pointerup', 20, 35, 'touch'));
		socket.receive({ type: 'text_field_blurred' });
		expect(host.querySelector('[data-pane-field]')).toBeNull();
		canvas.dispatchEvent(pointer('pointerdown', 20, 35, 'touch'));
		canvas.dispatchEvent(pointer('pointermove', 35, 50, 'touch'));
		canvas.dispatchEvent(pointer('pointerup', 35, 50, 'touch'));
		expect(host.querySelector('[data-pane-field]')).toBeNull();
	});
	it('does not create a keyboard target on a mouse click', async () => {
		const { canvas, socket } = render();
		await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
		socket.receive({ type: 'text_fields', fields: [{ x: 10, y: 5, width: 40, height: 20, kind: 'password' }] });
		canvas.dispatchEvent(pointer('pointerdown', 20, 35));
		canvas.dispatchEvent(pointer('pointerup', 20, 35));
		expect(host.querySelector('[data-pane-field]')).toBeNull();
	});
});

describe('BrowserLeaf clipboard shortcuts', () => {
 it('keeps each pane failure until its own source clears, showing the newest', () => {
  const { socket } = render();
  socket.receive({ type: 'pane_error', source: 'fit', error: 'Fit failed' });
  socket.receive({ type: 'pane_error', source: 'clipboard', error: 'Copy failed' });
  socket.receive({ type: 'navigate_result', error: null });
  flushSync();
  expect(page().textContent).toContain('Copy failed');
  socket.receive({ type: 'pane_error', source: 'clipboard', error: null });
  flushSync();
  expect(page().textContent).toContain('Fit failed');
  socket.receive({ type: 'pane_error', source: 'clipboard', error: 'Copy failed again' });
  socket.receive({ type: 'pane_error', source: 'fit', error: null });
  flushSync();
  expect(page().textContent).toContain('Copy failed again');
  socket.receive({ type: 'pane_error', source: 'clipboard', error: null });
  flushSync();
  expect(page().textContent).not.toContain('Copy failed again');
 });
 it('offers undo when a cut fails', async () => {
  vi.stubGlobal('ClipboardItem', class { constructor(public data: Record<string, Promise<Blob>>) {} });
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { write: vi.fn(async (items: { data: Record<string, Promise<Blob>> }[]) => { await items[0].data['text/plain']; }), readText: vi.fn() } });
  const { canvas, socket } = render();
  canvas.dispatchEvent(new KeyboardEvent('keydown', { key: 'x', code: 'KeyX', ctrlKey: true, bubbles: true, cancelable: true }));
  socket.receive({ type: 'clipboard_selection', id: 1, error: 'Copy failed' });
  await vi.waitFor(() => expect(page().textContent).toContain('Undo'));
  const undo = [...page().querySelectorAll('button')].find(button => button.textContent?.trim() === 'Undo');
  undo?.click();
  expect(socket.sent).toContainEqual({ type: 'clipboard_undo' });
  socket.receive({ type: 'pane_error', source: 'clipboard', error: 'Paste failed' });
  flushSync();
  expect(page().textContent).not.toContain('Undo');
 });
 it('copies the selected page text to the host clipboard', async () => {
  let written: Promise<Blob> | undefined;
  const write = vi.fn(async (items: { data: Record<string, Promise<Blob>> }[]) => { written = items[0].data['text/plain']; await written; });
  vi.stubGlobal('ClipboardItem', class { constructor(public data: Record<string, Promise<Blob>>) {} });
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { write, readText: vi.fn() } });
  const { canvas, socket } = render();
  canvas.dispatchEvent(new KeyboardEvent('keydown', { key: 'c', code: 'KeyC', ctrlKey: true, bubbles: true, cancelable: true }));
  expect(socket.sent).toContainEqual({ type: 'clipboard_selection', id: 1, cut: false });
  socket.receive({ type: 'clipboard_selection', id: 1, text: 'page selection' });
  await vi.waitFor(() => expect(written).toBeDefined());
  expect(await (await written!).text()).toBe('page selection');
 });
 it('uses the host clipboard for paste and forwards select-all to the page', async () => {
  vi.stubGlobal('ClipboardItem', class { constructor(public data: Record<string, Promise<Blob>>) {} });
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { write: vi.fn(), readText: vi.fn().mockResolvedValue('host text') } });
  const { canvas, socket } = render();
  canvas.dispatchEvent(new KeyboardEvent('keydown', { key: 'v', code: 'KeyV', ctrlKey: true, bubbles: true, cancelable: true }));
  await vi.waitFor(() => expect(socket.sent).toContainEqual({ type: 'clipboard_paste', text: 'host text' }));
  canvas.dispatchEvent(new KeyboardEvent('keydown', { key: 'a', code: 'KeyA', ctrlKey: true, bubbles: true, cancelable: true }));
  expect(socket.sent).toContainEqual(expect.objectContaining({ type: 'input_keyboard', key: 'a', modifiers: 2 }));
 });
 it('leaves a pointer paste to the native paste and forwards its text without reading the clipboard', async () => {
  const readText = vi.fn();
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { write: vi.fn(), readText } });
  const { canvas, socket } = render();
  await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
  canvas.dispatchEvent(pointer('pointerdown', 20, 35, 'mouse'));
  canvas.dispatchEvent(pointer('pointerup', 20, 35, 'mouse'));
  const keys = host.querySelector<HTMLTextAreaElement>('textarea.pane-keys')!;
  expect(document.activeElement).toBe(keys);
  const shortcut = new KeyboardEvent('keydown', { key: 'v', code: 'KeyV', ctrlKey: true, bubbles: true, cancelable: true });
  keys.dispatchEvent(shortcut);
  expect(shortcut.defaultPrevented).toBe(false);
  const paste = Object.assign(new Event('paste', { bubbles: true, cancelable: true }), { clipboardData: { getData: (type: string) => type === 'text/plain' ? 'from a password manager' : '' } });
  keys.dispatchEvent(paste);
  expect(paste.defaultPrevented).toBe(true);
  expect(socket.sent).toContainEqual({ type: 'clipboard_paste', text: 'from a password manager' });
  expect(readText).not.toHaveBeenCalled();
  expect(keys.value).toBe('');
  const typed = new KeyboardEvent('keydown', { key: 'a', code: 'KeyA', bubbles: true, cancelable: true });
  keys.dispatchEvent(typed);
  expect(typed.defaultPrevented).toBe(true);
  expect(socket.sent).toContainEqual(expect.objectContaining({ type: 'input_keyboard', key: 'a' }));
 });
 it.each(['insertReplacementText', 'insertText', ''])('forwards text the system puts in the key box with no key press (%s), such as a filled-in code', async inputType => {
  const { canvas, socket } = render();
  await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
  canvas.dispatchEvent(pointer('pointerdown', 20, 35, 'mouse'));
  canvas.dispatchEvent(pointer('pointerup', 20, 35, 'mouse'));
  const keys = host.querySelector<HTMLTextAreaElement>('textarea.pane-keys')!;
  // The system's code suggestion writes into the focused box itself: no keydown reaches the pane.
  keys.value = '997176';
  keys.dispatchEvent(new InputEvent('input', { bubbles: true, inputType }));
  expect(socket.sent).toContainEqual({ type: 'clipboard_paste', text: '997176' });
  expect(keys.value).toBe('');
 });
 it('drops composition text without sending it: an input method is not part of this repair', async () => {
  const { canvas, socket } = render();
  await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
  canvas.dispatchEvent(pointer('pointerdown', 20, 35, 'mouse'));
  canvas.dispatchEvent(pointer('pointerup', 20, 35, 'mouse'));
  const keys = host.querySelector<HTMLTextAreaElement>('textarea.pane-keys')!;
  keys.value = 'x';
  keys.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertCompositionText', isComposing: true }));
  expect(socket.sent.filter(message => message.type === 'clipboard_paste')).toEqual([]);
  expect(keys.value).toBe('');
 });
 it.each(['touch', 'pen'])('keeps keyboard focus on the canvas after a %s press, so no on-screen keyboard opens', async pointerType => {
  const { canvas } = render();
  await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
  canvas.dispatchEvent(pointer('pointerdown', 90, 65, pointerType));
  canvas.dispatchEvent(pointer('pointerup', 90, 65, pointerType));
  expect(document.activeElement).toBe(canvas);
 });
 it.each([['touch', 'canvas'], ['pen', 'canvas'], ['mouse', 'typing field']])('with no page open, a %s press leaves the focus on the %s', (pointerType, focused) => {
  host = document.createElement('div');
  document.body.appendChild(host);
  component = mount(BrowserLeaf, { target: host, props: { threadId: 'thread' } });
  flushSync();
  const canvas = host.querySelector<HTMLCanvasElement>('canvas')!;
  canvas.dispatchEvent(pointer('pointerdown', 50, 50, pointerType));
  // A real browser focuses the pressed canvas by itself; this DOM doesn't.
  canvas.focus();
  expect(document.activeElement).toBe(focused === 'canvas' ? canvas : host.querySelector('.pane-keys'));
 });
});

describe('BrowserLeaf navigation metadata', () => {
	it.each([
		['its first frame', [{ type: 'frame', metadata: { deviceWidth: 100, deviceHeight: 50 }, data: '' }]],
		// A reconnected stream reports the page's metadata before its first frame.
		['page metadata', [
			{ type: 'browser_metadata', url: 'http://127.0.0.1:5173/probe.html', title: '' },
			{ type: 'frame', metadata: { deviceWidth: 100, deviceHeight: 50 }, data: '' },
		]],
	])('clears the empty-browser status on %s, with no status for a ready page', (_case, messages) => {
		host = document.createElement('div');
		document.body.appendChild(host);
		component = mount(BrowserLeaf, { target: host, props: { threadId: 'thread' } });
		flushSync();
		const socket = FakeSocket.instances[0];
		socket.open();
		socket.receive({ type: 'browser_state', state: 'no_browser_yet' });
		flushSync();
		expect(page().textContent).toContain('Type an address above');
		expect(toolbar().textContent).not.toContain('Type an address above');
		for (const message of messages) socket.receive(message);
		flushSync();
		expect(host.textContent).not.toContain('Type an address above');
		expect(host.querySelector('.page-status')).toBeNull();
		expect(host.textContent).not.toContain('Ready');
	});

	it('shows an address led by the backend-named registrable domain after navigation', () => {
		const { socket } = render();
		socket.receive({ type: 'navigate_result', error: null, url: 'https://accounts.example.co.uk/a/long/page', domain: 'example.co.uk', title: 'Example page' });
		flushSync();
		expect(host.querySelector<HTMLInputElement>('[aria-label="Browser address"]')?.value).toBe('example.co.uk · accounts · …page');
	});

	it('leads a lookalike address with the site that serves it', () => {
		const { socket } = render();
		socket.receive({ type: 'browser_metadata', url: 'https://paypal.com.evil.com.br/login', domain: 'evil.com.br', title: 'Log in' });
		flushSync();
		expect(host.querySelector<HTMLInputElement>('[aria-label="Browser address"]')?.value).toBe('evil.com.br · paypal.com · …login');
	});

	it('updates the address and tab when an agent-side navigation reaches the stream', () => {
		openBrowserPane('thread');
		const { socket } = render();
		socket.receive({ type: 'browser_metadata', url: 'https://www.example.test/agent/open', domain: 'example.test', title: 'Agent opened this' });
		flushSync();
		expect(host.querySelector<HTMLInputElement>('[aria-label="Browser address"]')?.value).toBe('example.test · www · …open');
		expect(get(threadWorkspaces).thread.tabs.find((tab) => tab.kind === 'browser')?.title).toBe('Agent opened this');
		expect(FakeSocket.instances).toEqual([socket]);
		expect(socket.readyState).not.toBe(FakeSocket.CLOSED);
	});

	it('keeps its stream connected when page metadata relabels the browser tab', () => {
		openBrowserPane('thread');
		host = document.createElement('div');
		document.body.appendChild(host);
		component = mount(ArtifactLeaf, { target: host, props: { threadId: 'thread', mode: 'expanded' } });
		flushSync();
		const socket = FakeSocket.instances[0];
		socket.open();
		socket.receive({ type: 'browser_metadata', url: 'https://www.example.test/agent/open', title: 'Agent opened this' });
		flushSync();
		expect(get(threadWorkspaces).thread.tabs.find((tab) => tab.kind === 'browser')?.title).toBe('Agent opened this');
		expect(FakeSocket.instances).toEqual([socket]);
		expect(socket.readyState).not.toBe(FakeSocket.CLOSED);
	});

	it('submits exactly the URL typed after an agent navigation', () => {
		const { socket } = render();
		socket.receive({ type: 'browser_metadata', url: 'https://www.example.test/agent/open', title: 'Agent opened this' });
		const input = host.querySelector<HTMLInputElement>('[aria-label="Browser address"]')!;
		input.dispatchEvent(new FocusEvent('focus'));
		input.value = 'https://next.example.test/person/page';
		input.dispatchEvent(new Event('input', { bubbles: true }));
		host.querySelector('form')!.dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
		expect(socket.sent.at(-1)).toEqual({ type: 'navigate', url: 'https://next.example.test/person/page' });
	});

	it('replaces the full address when a selection made on focus is typed over before the next render', () => {
		const { socket } = render();
		socket.receive({ type: 'browser_metadata', url: 'https://www.example.test/agent/open', title: 'Agent opened this' });
		flushSync();
		const input = host.querySelector<HTMLInputElement>('[aria-label="Browser address"]')!;
		input.dispatchEvent(new FocusEvent('focus'));
		input.select();
		flushSync();
		input.setRangeText('https://next.example.test/person/page', input.selectionStart!, input.selectionEnd!, 'end');
		input.dispatchEvent(new Event('input', { bubbles: true }));
		host.querySelector('form')!.dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
		expect(socket.sent.at(-1)).toEqual({ type: 'navigate', url: 'https://next.example.test/person/page' });
	});
});

describe('BrowserLeaf opening lifecycle', () => {
	it('sends appearance after the first layout when the socket opens before it', () => {
		let afterLayout: FrameRequestCallback | undefined;
		vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => {
			afterLayout = callback;
			return 1;
		});
		vi.spyOn(HTMLCanvasElement.prototype, 'getBoundingClientRect')
			.mockReturnValueOnce(new DOMRect(0, 0, 0, 0))
			.mockReturnValue(new DOMRect(0, 0, 100, 100));
		host = document.createElement('div');
		document.body.appendChild(host);
		component = mount(BrowserLeaf, { target: host, props: { threadId: 'thread' } });
		flushSync();
		const socket = FakeSocket.instances[0];
		socket.open();
		expect(socket.sent.filter(message => message.type === 'appearance')).toEqual([]);
		afterLayout?.(0);
		expect(socket.sent).toContainEqual({ type: 'appearance', width: 100, height: 100, scale: 1, scheme: 'dark' });
	});

	async function expectOpen(url: string) {
		await vi.waitFor(() => expect(fetch).toHaveBeenCalledWith(`/api/browser/thread/open?url=${encodeURIComponent(url)}`, { method: 'POST' }));
	}

	function submit(url: string) {
		const input = host.querySelector<HTMLInputElement>('[aria-label="Browser address"]')!;
		input.dispatchEvent(new FocusEvent('focus'));
		input.value = url;
		input.dispatchEvent(new Event('input', { bubbles: true }));
		host.querySelector('form')!.dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
	}

	it('opens over HTTP when the address is submitted while the stream socket is connecting', async () => {
		host = document.createElement('div');
		document.body.appendChild(host);
		component = mount(BrowserLeaf, { target: host, props: { threadId: 'thread' } });
		flushSync();
		submit('https://example.test/connecting');
		await expectOpen('https://example.test/connecting');
	});

	it('opens over HTTP after the stream reports no browser yet', async () => {
		const { socket } = render();
		socket.receive({ type: 'browser_state', state: 'no_browser_yet' });
		submit('https://example.test/no-browser');
		await expectOpen('https://example.test/no-browser');
	});
});

describe('BrowserLeaf agent presence', () => {
	const ring = () => host.querySelector('.browser-page')!.classList.contains('agent-present');
	const seam = () => host.querySelector('.agent-seam')!.classList.contains('present');
	const marker = () => host.querySelector<HTMLElement>('.agent-field-marker');

	beforeEach(() => {
		threads.set([{ id: 'thread', title: 'Drawings & Archivists' } as Thread]);
	});

	afterEach(() => threads.set([]));

	it('shows the ring and seam avatar only while the agent acts, never on a password page', () => {
		const { socket } = render();
		flushSync();
		expect([ring(), seam()]).toEqual([false, false]);
		socket.receive({ type: 'browser_agent', age_ms: 0, field: null, label: null });
		flushSync();
		expect([ring(), seam()]).toEqual([true, true]);
		expect(host.querySelector('.agent-seam button')!.getAttribute('aria-label')).toBe('Drawings & Archivists');

		socket.receive({ type: 'browser_password_page', visible: true });
		flushSync();
		expect([ring(), seam()]).toEqual([false, false]);
		expect(host.querySelector('[aria-live="polite"]')!.textContent).toBe('');

		socket.receive({ type: 'browser_password_page', visible: false });
		flushSync();
		expect([ring(), seam()]).toEqual([true, true]);
		expect(host.querySelector('[aria-live="polite"]')!.textContent).toBe('The password step is over');
		// The announcement is for assistive technology only; the toolbar shows no status for it.
		expect(host.querySelector('.status')).toBeNull();
	});

	it('shows no presence for an agent that acted longer ago than the presence window', () => {
		const { socket } = render();
		socket.receive({ type: 'browser_agent', age_ms: 60_000, field: null, label: null });
		flushSync();
		expect([ring(), seam()]).toEqual([false, false]);
	});

	it('marks the written field at the end of its label line, named for its agent, until the agent moves on', async () => {
		const { socket } = render();
		await vi.waitFor(() => expect(drawing.length).toBeGreaterThan(0));
		socket.receive({ type: 'browser_agent', age_ms: 0, field: { x: 10, y: 20, width: 60, height: 10 }, label: { x: 10, y: 5, width: 30, height: 10 } });
		flushSync();
		// The page is drawn at scale 1 from y 25 in the 100 x 100 canvas.
		expect(marker()!.classList.contains('shown')).toBe(true);
		expect(marker()!.classList.contains('above')).toBe(false);
		expect([marker()!.style.left, marker()!.style.top]).toEqual(['46px', '35px']);
		expect(marker()!.getAttribute('aria-label')).toBe('Drawings & Archivists is filling this field');
		expect(marker()!.getAttribute('title')).toBe('Drawings & Archivists is filling this field');
		expect(marker()!.textContent!.trim()).toBe('D');

		socket.receive({ type: 'browser_agent', age_ms: 0, field: null, label: null });
		flushSync();
		expect(marker()!.classList.contains('shown')).toBe(false);
		expect(ring()).toBe(true);
	});

	it('puts the marker just above an unlabelled field, off its border, and hides it when the person scrolls', async () => {
		const { canvas, socket } = render();
		await vi.waitFor(() => expect(drawing.length).toBeGreaterThan(0));
		socket.receive({ type: 'browser_agent', age_ms: 0, field: { x: 10, y: 20, width: 60, height: 10 }, label: null });
		flushSync();
		expect(marker()!.classList.contains('above')).toBe(true);
		expect([marker()!.style.left, marker()!.style.top]).toEqual(['70px', '41px']);
		await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
		canvas.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, clientX: 50, clientY: 50, deltaY: 40 }));
		flushSync();
		expect(marker()!.classList.contains('shown')).toBe(false);
	});
});

const page = () => host.querySelector<HTMLElement>('.browser-page')!;
const toolbar = () => host.querySelector<HTMLElement>('form.toolbar')!;

describe('BrowserLeaf toolbar', () => {
	it('has no Go button and no standing status beside the address field', () => {
		render();
		flushSync();
		expect([...host.querySelectorAll('button')].map((button) => button.textContent?.trim() || button.getAttribute('aria-label')))
			.not.toContain('Go');
		expect(host.textContent).not.toContain('Shared with the agent');
		expect(host.textContent).not.toContain('Reconnect');
	});

	it('offers Reconnect only once the stream has ended', () => {
		const { socket } = render();
		socket.drop();
		flushSync();
		expect(page().textContent).toContain('Browser stream ended');
		expect(toolbar().textContent).not.toContain('Browser stream ended');
		const reconnect = [...page().querySelectorAll('button')].filter((button) => button.textContent?.trim() === 'Reconnect');
		expect(reconnect).toHaveLength(1);
		expect(toolbar().querySelector('button[type=button]:not([aria-label])')).toBeNull();
	});

	it('shows one notice on a password page: the stream status and its action replace the password notice', async () => {
		const notice = () => host.querySelector('.password-notice');
		const { socket } = render();
		socket.receive({ type: 'browser_password_page', visible: true });
		flushSync();
		expect(notice()!.textContent).toContain('Enter your password to continue');
		expect(page().querySelector('.page-status')).toBeNull();
		socket.receive({ type: 'pane_error', source: 'clipboard', error: 'Paste failed' });
		flushSync();
		// The notice fades out, so it leaves the page once its transition ends.
		await vi.waitFor(() => expect(notice()).toBeNull());
		expect(page().textContent).toContain('Paste failed');
		socket.receive({ type: 'pane_error', source: 'clipboard', error: null });
		flushSync();
		expect(notice()).not.toBeNull();
		// A phone that leaves the app (to copy a password, say) can end the stream: Reconnect must stay in view (#3579).
		socket.drop();
		flushSync();
		// The notice fades out, so it leaves the page once its transition ends.
		await vi.waitFor(() => expect(notice()).toBeNull());
		expect(page().querySelectorAll('.page-status')).toHaveLength(1);
		expect(page().textContent).toContain('Browser stream ended');
		expect([...page().querySelectorAll('button')].map((button) => button.textContent?.trim())).toContain('Reconnect');
	});

	it('shows opening, errors and an unavailable stream in the page area with Retry', () => {
		const { socket } = render();
		socket.receive({ type: 'navigate_result', error: 'blocked' });
		flushSync();
		expect(page().textContent).toContain('Browser could not open this URL: blocked');
		expect(toolbar().textContent).not.toContain('Browser could not open');
		expect(page().textContent).not.toContain('Reconnect');
		expect(page().textContent).toContain('Retry');
		socket.receive({ type: 'browser_state', state: 'error', reason: 'gone' });
		flushSync();
		expect(page().textContent).toContain('Browser stream unavailable: gone');
		expect(toolbar().textContent).not.toContain('Browser stream unavailable');
		// A failed stream leaves its last frame dimmed, so its status stays on the over-page pill.
		expect(page().querySelector('.page-status.over-page')).not.toBeNull();
	});
});

describe('BrowserLeaf keyboard relay', () => {
	it('preserves the modifier bits required by page shortcuts', () => {
		const { canvas, socket } = render();
		canvas.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, cancelable: true, key: 'Meta', code: 'MetaLeft', metaKey: true }));
		canvas.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, cancelable: true, key: 'a', code: 'KeyA', metaKey: true }));
		expect(socket.sent.filter(message => message.type === 'input_keyboard')).toEqual([
			{ type: 'input_keyboard', eventType: 'keyDown', key: 'Meta', code: 'MetaLeft', keyCode: 0, text: '', modifiers: 4, id: expect.any(Number) },
			{ type: 'input_keyboard', eventType: 'keyDown', key: 'a', code: 'KeyA', keyCode: 0, text: '', modifiers: 4, id: expect.any(Number) },
		]);
	});
});

describe('BrowserLeaf reconnect', () => {
	it('reconnects an ended stream when the agent opens its browser again', () => {
		const { socket } = render();
		socket.drop();
		emit('browser_opened', { thread_id: 'thread' });
		expect(FakeSocket.instances).toHaveLength(2);
		emit('browser_opened', { thread_id: 'thread' });
		expect(FakeSocket.instances).toHaveLength(2);
	});

	// A phone that leaves the app to copy a password can lose the stream while away (#3578).
	let visibility: DocumentVisibilityState = 'visible';
	const status = () => host.querySelector('.page-status')?.textContent?.trim() ?? '';
	const buttons = () => [...host.querySelectorAll('.page-status button')].map((button) => button.textContent?.trim());
	function setVisible(visible: boolean) {
		visibility = visible ? 'visible' : 'hidden';
		document.dispatchEvent(new Event('visibilitychange'));
		flushSync();
	}
	function confirmPage(socket: FakeSocket) {
		socket.open();
		socket.receive({ type: 'frame', metadata: { deviceWidth: 100, deviceHeight: 50 }, data: '' });
		flushSync();
	}
	beforeEach(() => {
		visibility = 'visible';
		Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility });
	});
	afterEach(() => { delete (document as { visibilityState?: unknown }).visibilityState; });

	function submit(url: string) {
		const input = host.querySelector<HTMLInputElement>('[aria-label="Browser address"]')!;
		input.value = url;
		input.dispatchEvent(new Event('input', { bubbles: true }));
		host.querySelector('form')!.dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
	}

	it('runs the Reconnect action once when the person comes back to an ended stream, and shows what it shows', () => {
		const { socket } = render();
		setVisible(false);
		socket.drop();
		flushSync();
		expect(buttons()).toEqual(['Reconnect']);
		setVisible(true);
		expect(FakeSocket.instances).toHaveLength(2);
		// The same pane the Reconnect action leaves: no line of its own while the new stream starts.
		expect(status()).toBe('');
		confirmPage(FakeSocket.instances[1]);
		expect(status()).toBe('');
		expect(host.querySelector('.browser-page.ended')).toBeNull();
		setVisible(false);
		setVisible(true);
		expect(FakeSocket.instances).toHaveLength(2);
	});

	it('follows the person\'s own navigation when they submit an address while the return reconnect is starting', async () => {
		const { socket } = render();
		setVisible(false);
		socket.drop();
		setVisible(true);
		submit('https://example.test/next');
		await vi.waitFor(() => expect(FakeSocket.instances).toHaveLength(3));
		// The pane closed the return's connection when it replaced it; that close, reported afterwards, says nothing.
		expect(FakeSocket.instances[1].readyState).toBe(FakeSocket.CLOSED);
		await Promise.resolve();
		flushSync();
		expect(status()).toContain('Opening');
		confirmPage(FakeSocket.instances[2]);
		expect(status()).toBe('');
		expect(buttons()).toEqual([]);
	});

	it('offers Reconnect again when the Reconnect action\'s own connection closes before the server answers', () => {
		const { socket } = render();
		socket.drop();
		flushSync();
		(host.querySelector('.page-status button') as HTMLButtonElement).click();
		flushSync();
		expect(FakeSocket.instances).toHaveLength(2);
		FakeSocket.instances[1].drop();
		flushSync();
		expect(status()).toContain('Browser stream ended');
		expect(buttons()).toEqual(['Reconnect']);
	});

	it('reconnects once when the end of the stream reaches the pane just after the return, and never again for that return', () => {
		const { socket } = render();
		setVisible(false);
		setVisible(true);
		socket.drop();
		flushSync();
		expect(FakeSocket.instances).toHaveLength(2);
		expect(buttons()).toEqual([]);
		// The return is spent: a later drop of the reconnected stream is left to the Reconnect action.
		confirmPage(FakeSocket.instances[1]);
		FakeSocket.instances[1].drop();
		flushSync();
		expect(FakeSocket.instances).toHaveLength(2);
		expect(buttons()).toEqual(['Reconnect']);
	});

	it('does not try again by itself when the reconnect after a late drop closes before the server answers', () => {
		const { socket } = render();
		setVisible(false);
		setVisible(true);
		socket.drop();
		FakeSocket.instances[1].drop();
		flushSync();
		expect(FakeSocket.instances).toHaveLength(2);
		expect(buttons()).toEqual(['Reconnect']);
	});

	it('leaves a later drop to the Reconnect action once the returned stream has been heard from', () => {
		const { socket } = render();
		setVisible(false);
		setVisible(true);
		socket.receive({ type: 'frame', metadata: { deviceWidth: 100, deviceHeight: 50 }, data: '' });
		socket.drop();
		flushSync();
		expect(FakeSocket.instances).toHaveLength(1);
		expect(buttons()).toEqual(['Reconnect']);
	});

	it('shows the Reconnect line when the return reconnect fails, and does not try again by itself', () => {
		const { socket } = render();
		setVisible(false);
		socket.drop();
		setVisible(true);
		FakeSocket.instances[1].drop();
		flushSync();
		expect(status()).toContain('Browser stream ended');
		expect(buttons()).toEqual(['Reconnect']);
		expect(FakeSocket.instances).toHaveLength(2);
	});

	it('opens no connection after the pane is closed while a return waits for the stream to end', async () => {
		const { socket } = render();
		setVisible(false);
		setVisible(true);
		unmount(component!);
		component = null;
		// The pane's own close of its connection is reported afterwards.
		expect(socket.readyState).toBe(FakeSocket.CLOSED);
		await Promise.resolve();
		expect(FakeSocket.instances).toHaveLength(1);
	});

	it('does not reconnect while the person is away, or for a stream that failed rather than ended', () => {
		const { socket } = render();
		setVisible(false);
		socket.receive({ type: 'browser_state', state: 'error', reason: 'gone' });
		socket.drop();
		flushSync();
		expect(FakeSocket.instances).toHaveLength(1);
		setVisible(true);
		expect(FakeSocket.instances).toHaveLength(1);
		expect(buttons()).toEqual(['Retry']);
	});

	it('stops offering Reconnect, and reconnecting on return, once the person opens an address after the stream ended', async () => {
		const { socket } = render();
		setVisible(false);
		socket.drop();
		flushSync();
		expect(buttons()).toEqual(['Reconnect']);
		vi.mocked(fetch).mockResolvedValueOnce(new Response('{"detail": "Browser URL must be http or https"}', { status: 422 }));
		submit('https://example.test/next');
		flushSync();
		expect(buttons()).toEqual([]);
		await vi.waitFor(() => expect(status()).toContain('Browser could not open this URL: Browser URL must be http or https'));
		expect(buttons()).toEqual(['Retry']);
		expect(host.querySelector('.browser-page.ended')).not.toBeNull();
		setVisible(true);
		expect(FakeSocket.instances).toHaveLength(1);
	});

	it('shows the server\'s reference beside a failure of its own, until the status says something else', async () => {
		const { socket } = render();
		socket.drop();
		vi.mocked(fetch).mockResolvedValueOnce(new Response('{"detail": "Something went wrong in CORSIA. Try again.", "reference": "K7Q2ZD"}', { status: 500 }));
		submit('https://example.test/next');
		await vi.waitFor(() => expect(status()).toContain('Browser could not open this URL: Something went wrong in CORSIA. Try again.'));
		expect(host.querySelector('.page-status .reference')?.textContent).toBe('Reference: K7Q2ZD');
		vi.mocked(fetch).mockResolvedValueOnce(new Response('{"detail": "Browser URL must be http or https"}', { status: 422 }));
		submit('ftp://example.test');
		flushSync();
		expect(status()).toBe('Opening');
		await vi.waitFor(() => expect(status()).toContain('Browser URL must be http or https'));
		expect(host.querySelector('.page-status .reference')).toBeNull();
	});
});

describe('BrowserLeaf letterbox input', () => {
	it('ignores mouse and touch presses outside the drawn page', () => {
		const { canvas, socket } = render();
		const before = socket.sent.length;
		canvas.dispatchEvent(pointer('pointerdown', 50, 10));
		canvas.dispatchEvent(pointer('pointerdown', 50, 10, 'touch'));
		expect(socket.sent.slice(before)).toEqual([]);
	});

	it('releases an inside press at the clamped page edge', async () => {
		const { canvas, socket } = render();
		await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
		canvas.dispatchEvent(pointer('pointerdown', 50, 50));
		canvas.dispatchEvent(pointer('pointerup', 50, 110));
		expect(socket.sent.filter(message => message.type === 'input_mouse')).toEqual([
			{ type: 'input_mouse', eventType: 'mouseMoved', x: 50, y: 25, button: 'none', clickCount: 0 },
			{ type: 'input_mouse', eventType: 'mousePressed', x: 50, y: 25, button: 'left', clickCount: 1, id: expect.any(Number) },
			{ type: 'input_mouse', eventType: 'mouseReleased', x: 50, y: 50, button: 'left', clickCount: 1 },
		]);
	});

	it('forwards wheel axes in pixels without turning vertical input horizontal', async () => {
		const { canvas, socket } = render();
		await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
		canvas.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, clientX: 50, clientY: 50, deltaX: 3, deltaY: 90, deltaMode: 0 }));
		await vi.waitFor(() => expect(socket.sent.at(-1)).toEqual({ type: 'input_mouse', eventType: 'mouseWheel', x: 50, y: 25, deltaX: 3, deltaY: 90, id: expect.any(Number) }));
	});

	it('converts a line wheel to pixels, as CDP expects', async () => {
		const { canvas, socket } = render();
		await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
		canvas.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, clientX: 50, clientY: 50, deltaX: 0, deltaY: 3, deltaMode: 1 }));
		await vi.waitFor(() => expect(socket.sent.at(-1)).toEqual({ type: 'input_mouse', eventType: 'mouseWheel', x: 50, y: 25, deltaX: 0, deltaY: 120, id: expect.any(Number) }));
	});
});

describe('BrowserLeaf file dialog: whose press it follows', () => {
	const DIALOG = { type: 'file_chooser', id: 'c1', multiple: false, domain: 'example.org', accept: '', field: { x: 10, y: 10, width: 40, height: 10 } };
	const offered = () => host.querySelector('input[type=file]') !== null;
	let clock = 0;

	beforeEach(() => {
		// Each press and each agent action reads its own later time, so their order never ties.
		clock = 0;
		vi.spyOn(performance, 'now').mockImplementation(() => ++clock);
	});

	it('offers the dialog after the person presses on the page', async () => {
		const { canvas, socket } = render();
		await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
		canvas.dispatchEvent(pointer('pointerdown', 50, 50));
		socket.receive(DIALOG);
		flushSync();
		expect(offered()).toBe(true);
	});

	it('offers the dialog after the person presses a key in the pane', () => {
		const { socket } = render();
		host.querySelector<HTMLTextAreaElement>('textarea.pane-keys')!.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, cancelable: true, key: 'Enter', code: 'Enter' }));
		socket.receive(DIALOG);
		flushSync();
		expect(offered()).toBe(true);
	});

	it('leaves alone a dialog the agent opened after the person last pressed', async () => {
		const { canvas, socket } = render();
		await vi.waitFor(() => expect(drawing).toContain('draw 0,25,100,50'));
		canvas.dispatchEvent(pointer('pointerdown', 50, 50));
		socket.receive({ type: 'browser_agent', age_ms: 0, field: null, label: null });
		socket.receive(DIALOG);
		flushSync();
		expect(offered()).toBe(false);
	});

	it('leaves alone a dialog with no press of the person\'s before it', () => {
		const { socket } = render();
		socket.receive(DIALOG);
		flushSync();
		expect(offered()).toBe(false);
	});
});
