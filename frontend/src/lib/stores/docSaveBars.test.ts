import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { comesOnScreen, documentsOnScreen, LEAVING_MS, showsSaveBar } from './docSaveBars';

let see: (node: Element, isIntersecting: boolean) => void;
beforeEach(() => {
	vi.useFakeTimers();
	const seers = new Map<Element, (isIntersecting: boolean) => void>();
	vi.stubGlobal('IntersectionObserver', class {
		constructor(private callback: (entries: { isIntersecting: boolean }[]) => void) {}
		observe(node: Element) { seers.set(node, (isIntersecting) => this.callback([{ isIntersecting }])); }
		disconnect() {}
	});
	see = (node, isIntersecting) => seers.get(node)!(isIntersecting);
});
afterEach(() => {
	vi.runAllTimers();
	vi.useRealTimers();
	vi.unstubAllGlobals();
});

const editor = () => document.createElement('div');
const onScreen = () => [...get(documentsOnScreen)];
const moment = () => vi.advanceTimersByTime(LEAVING_MS);

describe('the documents on screen', () => {
	it('counts an editor only while it is seen, not while it is only mounted', () => {
		const node = editor();
		const action = showsSaveBar(node, 'one');
		expect(onScreen()).toEqual([]);
		see(node, true);
		expect(onScreen()).toEqual(['one']);
		see(node, false);
		vi.advanceTimersByTime(LEAVING_MS - 1);
		expect(onScreen()).toEqual(['one']);
		vi.advanceTimersByTime(1);
		expect(onScreen()).toEqual([]);
		see(node, true);
		action.destroy();
		moment();
		expect(onScreen()).toEqual([]);
	});

	it('counts a document Open is bringing from the press, and lets it go if its editor never comes', () => {
		comesOnScreen('one');
		expect(onScreen()).toEqual(['one']);
		vi.advanceTimersByTime(LEAVING_MS - 1);
		const node = editor();
		const action = showsSaveBar(node, 'one');
		see(node, true);
		moment();
		expect(onScreen()).toEqual(['one']);
		action.destroy();
		moment();
		comesOnScreen('one');
		moment();
		expect(onScreen()).toEqual([]);
	});

	it('never counts it as gone while the person goes from one view of it to another', () => {
		const [chat, activity] = [editor(), editor()];
		const seen: string[][] = [];
		const stop = documentsOnScreen.subscribe((keys) => seen.push([...keys]));
		const first = showsSaveBar(chat, 'one');
		see(chat, true);
		first.destroy();
		vi.advanceTimersByTime(LEAVING_MS - 1);
		const second = showsSaveBar(activity, 'one');
		see(activity, true);
		moment();
		expect(seen).toEqual([[], ['one']]);
		second.destroy();
		stop();
	});

	it('follows an editor that turns to another document', () => {
		const node = editor();
		const action = showsSaveBar(node, 'one');
		see(node, true);
		action.update('two');
		expect(onScreen()).toContain('two');
		moment();
		expect(onScreen()).toEqual(['two']);
		action.update('');
		moment();
		expect(onScreen()).toEqual([]);
		action.destroy();
	});

	it('counts a document while any of its editors is seen', () => {
		const [first, second] = [editor(), editor()];
		const actions = [first, second].map((node) => showsSaveBar(node, 'one'));
		see(first, true);
		see(second, true);
		actions[0].destroy();
		moment();
		expect(onScreen()).toEqual(['one']);
		actions[1].destroy();
		moment();
		expect(onScreen()).toEqual([]);
	});
});
