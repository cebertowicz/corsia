import { describe, expect, it } from 'vitest';
import type { DocComment } from '$lib/stores/docComments';
import { canvasCommentHighlights, commentsInDocumentOrder } from './docCanvasComments';

const suggestion = (from: number, anchor: string, replacement: string, overrides: Partial<DocComment> = {}): DocComment => ({
	id: 's1', anchor, from, to: from + anchor.length, orphaned: false, author: 'Reviewer', authorKind: 'agent', authorThreadId: 'thread',
	body: 'Change it.', resolved: false, createdAt: '2026-10-27T10:00:00Z', replies: [], replacement, ...overrides,
} as DocComment);
const drawn = (row: DocComment, text: string, kept?: Record<string, unknown>) =>
	canvasCommentHighlights(commentsInDocumentOrder([row], text), text, null, undefined, null, undefined, kept)
		.map((range) => ({ marked: text.slice(range.from, range.to), preview: range.suggestion?.insert }));

describe('a refused accept whose text stayed in the document', () => {
	const insertion = suggestion(0, 'The list starts here.', '\nAn entry arrives.', { insertAfter: true });
	const replacement = suggestion(0, 'The old gate', 'The old gate and the new lock');

	it('marks an insertion on the text that stayed, with no preview beside it', () => {
		expect(drawn(insertion, 'The list starts here.\nAn entry arrives.\n\nEnd.', { s1: {} })).toEqual([{ marked: '\nAn entry arrives.', preview: undefined }]);
	});

	it('marks a replacement that holds its own quote on the text that stayed, with no preview beside it', () => {
		expect(drawn(replacement, 'The old gate and the new lock stays shut.', { s1: {} })).toEqual([{ marked: 'The old gate and the new lock', preview: undefined }]);
	});

	it('previews the change again once those words are gone', () => {
		expect(drawn(insertion, 'The list starts here.\n\nEnd.', { s1: {} })).toEqual([{ marked: '', preview: '\nAn entry arrives.' }]);
		expect(drawn(replacement, 'The old gate stays shut.', { s1: {} })).toEqual([{ marked: 'The old gate', preview: 'The old gate and the new lock' }]);
	});

	it('previews a deletion, which leaves no words to mark', () => {
		expect(drawn(suggestion(0, 'The old gate', ''), 'The old gate stays shut.', { s1: {} })).toEqual([{ marked: 'The old gate', preview: '' }]);
	});

	it('changes nothing for a suggestion no accept was refused on, even where the same words already follow it', () => {
		expect(drawn(insertion, 'The list starts here.\nAn entry arrives.\n\nEnd.', { other: {} })).toEqual([{ marked: '', preview: '\nAn entry arrives.' }]);
	});
});
