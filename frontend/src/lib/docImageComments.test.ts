import { describe, expect, it } from 'vitest';
import type { DocComment } from '$lib/stores/docComments';
import cases from '../../../backend/tests/fixtures/diagram-fences.json';
import { ChangeSet } from '@codemirror/state';
import { changedLabel, commentsAtImage, diagramAtAnchor, groupRows, imageGroupKey, isDiagramPin, remapOccurrence, sharedImage } from './docImageComments';

const BOX = { x: 0.1, y: 0.2, w: 0.3, h: 0.1 };
function comment(id: string, extra: Partial<DocComment> = {}): DocComment {
	return { id, anchor: '![Mock](a.png)', author: 'you', authorKind: 'user', text: id, at: 'now', resolved: false, replies: [], ...extra };
}
const onImage = (id: string, number: number, from = 10, to = 24, extra: Partial<DocComment> = {}) =>
	comment(id, { region: BOX, regionNumber: number, imageSrc: '/ws/a.png', from, to, ...extra });

describe('comments on images inside a document', () => {
	it('finds the region comments on one image, not on another showing the same file, nor text comments', () => {
		const comments = [onImage('one', 1), onImage('two', 2), onImage('later', 3, 40, 54), comment('text', { from: 10, to: 24 }), onImage('gone', 4, 10, 24, { orphaned: true })];
		expect(commentsAtImage(comments, { from: 10, to: 24 }).map((c) => c.id)).toEqual(['one', 'two']);
		expect(commentsAtImage(comments, { from: 40, to: 54 }).map((c) => c.id)).toEqual(['later']);
	});

	it('names the image a marker opens only when all its comments are region comments on that one image', () => {
		const comments = [onImage('one', 1), onImage('two', 2), onImage('later', 3, 40, 54), comment('text', { from: 10, to: 24 })];
		expect(sharedImage(comments, ['one', 'two'])).toEqual({ from: 10, to: 24 });
		expect(sharedImage(comments, ['one', 'later'])).toBeNull();
		expect(sharedImage(comments, ['one', 'text'])).toBeNull();
		expect(sharedImage(comments, ['missing'])).toBeNull();
	});

	it('groups each image\'s comments by its file and place, and a detached one by its file alone', () => {
		expect(imageGroupKey(onImage('one', 1))).toBe('/ws/a.png\u000010');
		expect(imageGroupKey(onImage('gone', 2, 10, 24, { orphaned: true }))).toBe('/ws/a.png\u0000detached');
		expect(imageGroupKey(comment('text'))).toBeNull();
		expect(imageGroupKey(comment('artifact', { region: BOX, regionNumber: 1 }))).toBeNull();
	});

	it('lists one image\'s comments together at the first one\'s place, in their number order', () => {
		const rows = groupRows(
			[comment('before'), onImage('b', 2), comment('between'), onImage('a', 1), onImage('c', 1, 40, 54)],
			imageGroupKey,
		);
		expect(rows.map((row) => row.comments.map((c) => c.id))).toEqual([['before'], ['a', 'b'], ['between'], ['c']]);
		expect(rows.map((row) => row.key)).toEqual([null, '/ws/a.png\u000010', null, '/ws/a.png\u000040']);
	});

	it('follows its markdown through an edit, and stays the same object when the edit is elsewhere', () => {
		const image = { from: 10, to: 24, src: 's' };
		expect(remapOccurrence(image, (pos) => pos + 5)).toEqual({ from: 15, to: 29, src: 's' });
		expect(remapOccurrence(image, (pos) => pos)).toBe(image);
	});

	describe('through an edit of the document text', () => {
		const text = 'x'.repeat(10) + '![Mock](a.png)' + 'y'.repeat(6);
		const image = { from: 10, to: 24, src: 's' };
		const through = (from: number, insert: string, to = from) => {
			const changes = ChangeSet.of({ from, to, insert }, text.length);
			return remapOccurrence(image, (pos, assoc) => changes.mapPos(pos, assoc));
		};

		it('moves past text inserted exactly where the image starts, because that text is above it, not part of it', () => {
			expect(through(10, 'new line\n\n')).toEqual({ from: 20, to: 34, src: 's' });
		});

		it('moves past text that replaces what stood right above the image', () => {
			expect(through(4, 'a longer heading\n\n', 10)).toEqual({ from: 22, to: 36, src: 's' });
		});

		it('leaves text inserted exactly where the image ends below it', () => {
			expect(through(24, '\n\nnew text')).toBe(image);
		});

		it('still stretches over text inserted inside the markdown', () => {
			expect(through(15, 'ZZ')).toEqual({ from: 10, to: 26, src: 's' });
		});

		it('collapses an image whose markdown is deleted, so nothing is posted on it', () => {
			const gone = through(8, '', 26);
			expect(gone.from).toBe(gone.to);
		});

		it('collapses, never reverses, when an edit replaces text from above the image into its markdown with new text', () => {
			expect(through(8, 'abc', 26)).toEqual({ from: 8, to: 8, src: 's' });
		});
	});
});

describe('shared diagram fixtures', () => {
	it.each(cases)('$name', ({ markdown, anchor, block }) => {
		expect(diagramAtAnchor(markdown, anchor)?.source ?? null).toBe(block?.source ?? null);
	});
});

describe('the drawer row of a diagram', () => {
	const doc = '# Plan\n\nintro\n\n## Flow\n\n```mermaid\ngraph TD\n  A-->B\n```\n';
	const at = (text: string) => text.indexOf('```mermaid');

	it('is captioned with the nearest heading above the diagram, and carries its source', () => {
		expect(diagramAtAnchor(doc, at(doc))).toEqual({ source: 'graph TD\n  A-->B', caption: 'Diagram in \u201cFlow\u201d' });
	});

	it('is captioned just Diagram when no heading is above it, and ignores a heading inside a code fence', () => {
		const bare = 'text\n\n```mermaid\ngraph TD\n```\n';
		expect(diagramAtAnchor(bare, at(bare))?.caption).toBe('Diagram');
		const fenced = '```md\n# Not a heading\n```\n\n```mermaid\ngraph TD\n```\n';
		expect(diagramAtAnchor(fenced, at(fenced))?.caption).toBe('Diagram');
	});

	it('is found at the place a Windows file holds it, with the source and caption its LF twin gives', () => {
		const windows = doc.replace(/\n/g, '\r\n');
		expect(diagramAtAnchor(windows, at(windows))).toEqual(diagramAtAnchor(doc, at(doc)));
		expect(diagramAtAnchor(windows, at(doc))).toBeNull();
	});

	it('is nothing when no diagram opens at that offset', () => {
		expect(diagramAtAnchor(doc, 0)).toBeNull();
	});

	it('keeps the pin kind when the diagram fence is deleted', () => {
		const pin = comment('pin', { region: BOX, from: 0, to: 10, orphaned: true });
		expect(isDiagramPin(pin)).toBe(true);
		expect(isDiagramPin(onImage('image', 1))).toBe(false);
	});

	it('words the changed state by kind: a diagram changed, or an image changed', () => {
		expect(changedLabel(true)).toBe('Diagram changed since this comment');
		expect(changedLabel(false)).toBe('Image changed since this comment');
	});
});
