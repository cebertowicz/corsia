import { expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import * as Y from 'yjs';
import { EditorView } from '@codemirror/view';
vi.mock('$lib/api/docs', () => ({ fetchComments: vi.fn(), postComment: vi.fn(), patchComment: vi.fn(), persistPositions: vi.fn() }));
import MarkdownEditor from './MarkdownEditor.svelte';

it('typing at the start of the third line of a live CRLF document lands there', () => {
	Range.prototype.getClientRects ??= () => [] as unknown as DOMRectList;
	const text = new Y.Doc().getText('t');
	text.insert(0, 'one\r\ntwo\r\nthree\r\n');
	const host = document.createElement('div'); document.body.appendChild(host);
	const component = mount(MarkdownEditor, { target: host, props: { value: '', liveText: text, typingAllowed: true } });
	flushSync();
	const view = EditorView.findFromDOM(host.querySelector<HTMLElement>('.cm-editor')!)!;
	console.log('opened', JSON.stringify(text.toString()));
	const at = view.state.doc.line(3).from;
	view.dispatch({ changes: { from: at, insert: 'X' }, userEvent: 'input.type' });
	flushSync();
	console.log('typed', JSON.stringify({ shown: view.state.doc.toString(), stored: text.toString() }));
	const stored = text.toString();
	unmount(component); host.remove();
	expect(stored).toBe('one\r\ntwo\r\nXthree\r\n');
});
