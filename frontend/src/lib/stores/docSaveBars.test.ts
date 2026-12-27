import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { documentsOnScreen, showsSaveBar } from './docSaveBars';

let see: (node: Element, isIntersecting: boolean) => void;
beforeEach(() => {
	const seers = new Map<Element, (isIntersecting: boolean) => void>();
	vi.stubGlobal('IntersectionObserver', class {
		constructor(private callback: (entries: { isIntersecting: boolean }[]) => void) {}
		observe(node: Element) { seers.set(node, (isIntersecting) => this.callback([{ isIntersecting }])); }
		disconnect() {}
	});
	see = (node, isIntersecting) => seers.get(node)!(isIntersecting);
});
afterEach(() => vi.unstubAllGlobals());

const editor = () => document.createElement('div');
const onScreen = () => [...get(documentsOnScreen)];

describe('the documents on screen', () => {
	it('counts an editor only while it is seen, not while it is only mounted', () => {
		const node = editor();
		const action = showsSaveBar(node, 'one');
		expect(onScreen()).toEqual([]);
		see(node, true);
		expect(onScreen()).toEqual(['one']);
		see(node, false);
		expect(onScreen()).toEqual([]);
		see(node, true);
		action.destroy();
		expect(onScreen()).toEqual([]);
	});

	it('follows an editor that turns to another document', () => {
		const node = editor();
		const action = showsSaveBar(node, 'one');
		see(node, true);
		action.update('two');
		expect(onScreen()).toEqual(['two']);
		action.update('');
		expect(onScreen()).toEqual([]);
		action.destroy();
	});

	it('counts a document while any of its editors is seen', () => {
		const [first, second] = [editor(), editor()];
		const actions = [first, second].map((node) => showsSaveBar(node, 'one'));
		see(first, true);
		see(second, true);
		actions[0].destroy();
		expect(onScreen()).toEqual(['one']);
		actions[1].destroy();
		expect(onScreen()).toEqual([]);
	});
});
