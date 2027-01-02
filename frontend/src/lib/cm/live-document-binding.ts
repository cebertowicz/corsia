import type { Extension } from '@codemirror/state';
import { keymap, ViewPlugin, type EditorView, type ViewUpdate } from '@codemirror/view';
import { yCollab, ySyncAnnotation, YSyncConfig, ySyncFacet, yUndoManagerKeymap } from 'y-codemirror.next';
import * as Y from 'yjs';
import { shownChanges, storedChanges, toShown, toStored } from './stored-text';

/** y-codemirror.next's own sync, with every position translated between the shared text and the editor. */
class StoredTextSync extends YSyncConfig {
	view: EditorView | null = null;
	override toYPos(pos: number, assoc = 0) { return super.toYPos(this.view ? toStored(this.view.state, pos) : pos, assoc); }
	override fromYPos(rpos: Parameters<YSyncConfig['fromYPos']>[0]) {
		const found = super.fromYPos(rpos);
		return this.view ? { ...found, pos: toShown(this.view.state, found.pos) } : found;
	}
}

/** Keeps a shared text and an editor on it holding the same words, whoever changed them last. */
const sync = (text: Y.Text, conf: StoredTextSync) => ViewPlugin.define((view) => {
	conf.view = view;
	const observer = (event: Y.YTextEvent, tr: Y.Transaction) => {
		if (tr.origin === conf) return;
		const translated = shownChanges(view.state, event.delta, () => text.toString());
		let at = 0;
		// The shared text's own change, unless its line breaks say the editor should see something else.
		const changes = translated ?? { changes: event.delta.flatMap((part) => {
			const from = at;
			at += part.retain ?? part.delete ?? 0;
			return part.retain ? [] : [{ from, to: at, insert: (part.insert as string | undefined) ?? '' }];
		}) };
		view.dispatch({ annotations: ySyncAnnotation.of(conf), ...changes });
	};
	text.observe(observer);
	return {
		update(update: ViewUpdate) {
			if (!update.docChanged || update.transactions[0]?.annotation(ySyncAnnotation) === conf) return;
			text.doc!.transact(() => {
				let adj = 0;
				storedChanges(update).iterChanges((from, to, _fromB, _toB, inserted) => {
					const insert = inserted.sliceString(0, inserted.length, '\n');
					if (from !== to) text.delete(from + adj, to - from);
					if (insert) text.insert(from + adj, insert);
					adj += insert.length - (to - from);
				});
			}, conf);
		},
		destroy() { text.unobserve(observer); },
	};
});

/** Bind sync and local undo; presence-marks remains the only caret renderer. */
export function liveDocumentBinding(text: Y.Text) {
	const undo = new Y.UndoManager(text);
	const conf = new StoredTextSync(text, null);
	// yCollab returns its sync pair first, then undo, which it does not export on its own.
	const undoParts = (yCollab(text, null, { undoManager: undo }) as Extension[]).slice(2);
	return {
		extensions: [ySyncFacet.of(conf), sync(text, conf), undoParts, keymap.of(yUndoManagerKeymap.map((binding) => ({
			...binding,
			// Yjs commands bypass CodeMirror's change commands, so they must honor its input policy here.
			run: (view: EditorView) => view.state.readOnly || binding.run!(view),
		})))],
		destroy: () => undo.destroy(),
	};
}
