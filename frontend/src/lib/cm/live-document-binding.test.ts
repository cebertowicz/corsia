// What the live document binding takes from the y-codemirror.next package it is installed against.
import { describe, expect, it } from 'vitest';
import * as Y from 'yjs';
import { EditorView } from '@codemirror/view';
import { EditorState, type Extension } from '@codemirror/state';
import { yCollab, ySyncFacet, yUndoManagerKeymap } from 'y-codemirror.next';
import { liveDocumentBinding } from './live-document-binding';

/**
 * `liveDocumentBinding` takes the undo half of `yCollab` by position (`slice(2)`), because the package does not
 * export it on its own. These two tests fail if the installed package hands back its parts in another order or in
 * another number, which is the only way that line can go wrong unnoticed.
 */
describe('what y-codemirror.next hands back for a text with an undo manager', () => {
	it('gives its sync pair first and the three undo parts after it', () => {
		const text = new Y.Doc().getText('t');
		// The package types its answer as one extension or a list of them; what it hands back is always the list.
		const parts = yCollab(text, null, { undoManager: new Y.UndoManager(text) }) as readonly Extension[];
		// The sync pair first, then the undo half: a facet provision and two plugins, and the sync facet only once.
		expect(parts).toHaveLength(5);
		const syncFacets = parts.filter((part) => 'facet' in part && part.facet === ySyncFacet);
		expect(syncFacets).toHaveLength(1);
		expect(parts.map((part) => ('facet' in part ? 'provision' : 'plugin'))).toEqual(['provision', 'plugin', 'provision', 'plugin', 'plugin']);
		// The binding installs the undo parts, the sync pair and the undo keymap, and nothing else.
		expect(liveDocumentBinding(text).extensions).toHaveLength(4);
	});
	it('leaves undo working through the parts it takes by position', () => {
		const text = new Y.Doc().getText('t');
		text.insert(0, 'one\r\ntwo\r\n');
		const binding = liveDocumentBinding(text);
		const view = new EditorView({ state: EditorState.create({ doc: 'one\r\ntwo\r\n', extensions: binding.extensions }) });
		view.dispatch({ changes: { from: 0, insert: 'X' }, selection: { anchor: 1 }, userEvent: 'input.type' });
		expect(text.toString()).toBe('Xone\r\ntwo\r\n');
		const undoKey = yUndoManagerKeymap.find((key) => key.key === 'Mod-z');
		expect(undoKey).toBeDefined();
		undoKey!.run!(view);
		expect(text.toString()).toBe('one\r\ntwo\r\n');
		binding.destroy(); view.destroy();
	});
});
