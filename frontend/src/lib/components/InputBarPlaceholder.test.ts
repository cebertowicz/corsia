import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('$lib/ws', () => ({ sendMessage: vi.fn(() => 'input-1'), stopTurn: vi.fn(), on: vi.fn(() => () => {}) }));

import InputBar from './InputBar.svelte';
import { composerThreadDrafts } from './composerDrafts';
import { activeThreadId } from '$lib/stores/threads';

/**
 * The placeholder shows while the box holds nothing (`:empty`) or is marked as holding only the line break a browser
 * leaves, as a <br> or as a newline, when everything typed is deleted (#4890).
 */
let host: HTMLElement;
let component: Record<string, any>;
let box: HTMLElement;

const text = (value: string) => document.createTextNode(value);
const br = () => document.createElement('br');
/** The box's mark, read once the browser has reported the change. */
const marked = async () => {
	await new Promise((done) => setTimeout(done));
	return box.hasAttribute('data-leftover-break');
};
/** What the browser does on an edit: changes what the box holds, then says so. */
const edit = (...nodes: Node[]) => {
	box.replaceChildren(...nodes);
	box.dispatchEvent(new InputEvent('input', { bubbles: true }));
	flushSync();
};

beforeEach(() => {
	composerThreadDrafts.clear();
	activeThreadId.set('thread-1');
	vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ preview: null }) })));
	host = document.createElement('div');
	document.body.appendChild(host);
	component = mount(InputBar, { target: host, props: { onSend: vi.fn() } });
	flushSync();
	box = host.querySelector<HTMLElement>('[data-message-composer]')!;
});

afterEach(() => {
	unmount(component);
	host.remove();
	vi.unstubAllGlobals();
	composerThreadDrafts.clear();
	activeThreadId.set(null);
});

describe('the message box after everything in it is deleted', () => {
	it.each([
		['the <br> left by deleting the last character', () => [br()]],
		['the newline left by deleting a line break', () => [text('\n')]],
		['a <br> beside the empty text a paste leaves', () => [text(''), br(), text('')]],
	])('is marked, and keeps what the browser needs for undo: %s', async (_left, nodes) => {
		edit(text('Hey'));
		expect(await marked()).toBe(false);

		const left = nodes();
		edit(...left);

		expect(await marked()).toBe(true);
		expect([...box.childNodes]).toEqual(left);
		expect(component.hasUnsentDraft()).toBe(false);
	});

	it.each([
		['a line break typed in an empty box', () => [text('\n\n')]],
		['the same line break as elements', () => [br(), br()]],
		['text that ends in a line break', () => [text('a\n')]],
		['text beside a <br>', () => [text('a'), br()]],
		['a space', () => [text(' ')]],
	])('is not marked while it holds something typed: %s', async (_typed, nodes) => {
		edit(...nodes());

		expect(await marked()).toBe(false);
	});

	it('loses the mark while an input method is still composing over the line break', async () => {
		const left = text('\n');
		edit(left);
		expect(await marked()).toBe(true);

		box.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
		left.data = 'に\n';

		expect(await marked()).toBe(false);
	});

	it('loses the mark when the app puts text in the box', async () => {
		edit(br());
		expect(await marked()).toBe(true);

		await component.setText('A suggestion');

		expect(await marked()).toBe(false);
	});
});
