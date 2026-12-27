import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('$lib/ws', () => ({ sendMessage: vi.fn(() => 'input-1'), stopTurn: vi.fn(), on: vi.fn(() => () => {}) }));

import InputBar from './InputBar.svelte';
import { composerThreadDrafts } from './composerDrafts';
import { activeThreadId } from '$lib/stores/threads';

/**
 * The placeholder shows only while the box holds nothing at all (`:empty`). Deleting everything typed makes the browser
 * leave one line break behind, as a <br> or as a newline (#4890).
 */
let host: HTMLElement;
let component: Record<string, any>;
let box: HTMLElement;

const text = (value: string) => document.createTextNode(value);
const br = () => document.createElement('br');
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
	])('is empty again: %s', (_left, nodes) => {
		edit(text('Hey'));
		expect(box.matches(':empty')).toBe(false);

		edit(...nodes());

		expect(box.matches(':empty')).toBe(true);
		expect(component.getInputText()).toBe('');
	});

	it.each([
		['a line break typed in an empty box', () => [text('\n\n')]],
		['the same line break as elements', () => [br(), br()]],
		['text that ends in a line break', () => [text('a\n')]],
		['text beside a <br>', () => [text('a'), br()]],
		['a space', () => [text(' ')]],
	])('keeps what was typed: %s', (_typed, nodes) => {
		const typed = nodes();
		edit(...typed);

		expect([...box.childNodes]).toEqual(typed);
	});

	it('waits for an input method to finish before it clears anything', () => {
		box.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
		edit(br());
		expect(box.childNodes).toHaveLength(1);

		box.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true }));
		expect(box.matches(':empty')).toBe(true);
	});
});
