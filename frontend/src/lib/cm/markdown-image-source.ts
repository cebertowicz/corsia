// Where an image in a document's markdown points, read from the syntax tree rather than drawn.
import type { Text } from '@codemirror/state';
import type { SyntaxNode } from '@lezer/common';

export interface ImageSource {
	alt: string;
	/** The workspace file the image points at, or null when it is not one (a web or `data:` URL, an unresolved path). */
	path: string | null;
}

function hasScheme(url: string): boolean {
	return url.startsWith('//') || /^[a-z][a-z\d+.-]*:/i.test(url);
}

/** An absolute path as written, or a relative one joined to the document's directory with `.` and `..` folded. */
export function resolveImagePath(docPath: string | null, url: string): string | null {
	let target = url.trim().replace(/^<(.*)>$/, '$1');
	try {
		target = decodeURIComponent(target);
	} catch {
		return null;
	}
	if (!target || hasScheme(target)) return null;
	if (!target.startsWith('/') && !docPath?.startsWith('/')) return null;
	const parts = target.startsWith('/') ? [] : docPath!.split('/').filter(Boolean).slice(0, -1);
	for (const part of target.split('/')) {
		if (!part || part === '.') continue;
		if (part === '..') parts.pop();
		else parts.push(part);
	}
	return `/${parts.join('/')}`;
}

/** The alt text and target of a lezer `Image` node; the path is null for anything that is not a workspace file. */
export function imageSource(node: SyntaxNode, doc: Text, docPath: string | null): ImageSource {
	const marks = node.getChildren('LinkMark');
	const url = node.getChild('URL');
	const alt = marks.length > 1 ? doc.sliceString(marks[0].to, marks[1].from) : '';
	return { alt, path: url ? resolveImagePath(docPath, doc.sliceString(url.from, url.to)) : null };
}
