import { expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import { EditorView } from '@codemirror/view';
vi.mock('$lib/api/docs', () => ({ fetchComments: vi.fn(), postComment: vi.fn(), patchComment: vi.fn(), persistPositions: vi.fn() }));
import MarkdownEditor from './MarkdownEditor.svelte';

function opened(initial: string, late: boolean) {
	Range.prototype.getClientRects ??= () => [] as unknown as DOMRectList;
	const text = writable(late ? '' : initial);
	const live = fromStore(text);
	const host = document.createElement('div'); document.body.appendChild(host);
	const component = mount(MarkdownEditor, { target: host, props: Object.defineProperties({}, Object.getOwnPropertyDescriptors({
		get value() { return live.current; }, set value(next: string) { text.set(next); },
	})) as { value: string } });
	flushSync();
	if (late) { text.set(initial); flushSync(); }
	const seen = { shown: EditorView.findFromDOM(host.querySelector<HTMLElement>('.cm-editor')!)!.state.doc.toString(), saved: live.current };
	unmount(component); host.remove();
	return seen;
}

it.each([['present at mount', false], ['arrives after mount', true]])('CRLF text, %s, nobody typing', (_name, late) => {
	const seen = opened('one\r\ntwo\r\nthree\r\n', late as boolean);
	console.log(_name, JSON.stringify(seen));
	expect(seen.saved).toBe('one\r\ntwo\r\nthree\r\n');
});
