import type { EditorState } from '@codemirror/state';
import type { SyntaxNodeRef } from '@lezer/common';
import { showAutolinkMarks } from './markdown-link';

/**
 * The part of an inline `node` that is syntax and is not drawn, or null. The preview hides these, and a delete beside a link
 * counts what is left without them, so both give the same answer about what is on screen.
 */
export function hiddenSyntax(state: EditorState, node: SyntaxNodeRef): { from: number; to: number } | null {
	const { name, from, to } = node;
	switch (name) {
		case 'EmphasisMark':
		case 'StrikethroughMark':
		case 'CodeMark':
		case 'CodeInfo': // a fence's language name ("ts") is syntax too
			return { from, to };
		case 'Escape':
			// A backslash escape shows the character it escapes, not the backslash, like every other mark here.
			return { from, to: from + 1 };
		case 'LinkMark':
			return node.node.parent?.name === 'Autolink' && state.facet(showAutolinkMarks) ? null : { from, to };
		case 'URL': {
			// Only a link's or image's target is syntax; a bare address or `<...>` autolink is the text itself.
			const parent = node.node.parent?.name;
			return parent === 'Link' || parent === 'Image' ? { from, to } : null;
		}
		default:
			return null;
	}
}
