import { hasUnread, rangeFor, type DocComment } from '$lib/stores/docComments';
import { anchoredQuote } from '$lib/stores/docCommentProjection';
import { refusalKind, type SuggestionRefusal } from '$lib/stores/suggestionRefusals';
import type { CommentRange, InlineSuggestion, ScrollOrigin } from '$lib/cm/comment-marks';
import { agentColor } from '$lib/docPresence';

export type CanvasScrollTarget = { from: number; to: number; focus?: boolean; origin: ScrollOrigin; commentId?: string };

/**
 * Where a comment sits in the text on screen. An orphaned card has no place to mark, jump to or sort by.
 * A refused card can still have its quote on a stale screen, which is why this is not `rangeFor` alone.
 */
export function canvasCommentRange(comment: DocComment, text: string): { from: number; to: number } | null {
	if (comment.orphaned || unplaced(comment)) return null;
	if (acceptedDeletion(comment, text)) return { from: comment.from!, to: comment.from! };
	// A suggestion edited inside keeps its place: its range, not its quote, says where it is.
	if (comment.textChanged && comment.from != null && comment.to != null && comment.to > comment.from && comment.to <= text.length) return { from: comment.from, to: comment.to };
	return rangeFor(comment, text);
}

/** A live row never drawn yet (4.2): its offsets are the server's, so it has no highlight or jump. */
export function unplaced(comment: DocComment): boolean {
	return (comment.placement === 'placing' || comment.placement === 'not_placed') && !comment.drawn;
}

/** Whether a just-posted comment may still get its first drawn mark: it exists, is not orphaned or refused placement, and is not drawn yet. */
export const awaitsFirstMark = (comment: DocComment | undefined, drawn: boolean) =>
	!!comment && !comment.orphaned && comment.placement !== 'not_placed' && !drawn;

/** Build the editor's immutable target from the canonical comment range. */
export function canvasCommentScrollTarget(comments: DocComment[], text: string, id: string, focus: boolean, origin: ScrollOrigin): CanvasScrollTarget | null {
	const comment = comments.find((item) => item.id === id);
	const range = comment ? canvasCommentRange(comment, text) : null;
	return range ? { ...range, commentId: id, focus, origin } : null;
}

/** Preserve an explicit target; image-region focus belongs to the image viewer, while text focus navigates the document. */
export function canvasFocusedCommentScrollTarget(current: CanvasScrollTarget | null, comments: DocComment[], text: string, id: string, focus: boolean): CanvasScrollTarget | null {
	if (current?.commentId === id) return current;
	if (comments.find((comment) => comment.id === id)?.region) return null;
	return canvasCommentScrollTarget(comments, text, id, focus, 'navigation');
}

/** What a suggestion's state is read from, on a canvas comment or a card's thread data. */
type SuggestionState = { replacement?: string | null; decision?: string | null; resolved?: boolean; review?: boolean };

/** A suggestion still waiting to be accepted or rejected. A decided one can stay unresolved, so `!resolved` alone never means this. */
export const pendingSuggestion = (comment: SuggestionState) =>
	comment.replacement != null && !comment.decision && !comment.resolved && !comment.review;

/** A suggestion that was accepted or rejected but stays an open conversation: it has replies, and nobody has resolved it. */
export const decidedOpen = (comment: SuggestionState) =>
	comment.replacement != null && !!comment.decision && !comment.resolved && !comment.review;

/** A suggestion is drawn inline only while it is pending and its text still holds. */
const openSuggestion = (comment: DocComment) => pendingSuggestion(comment) && !comment.orphaned && !comment.textChanged;

/**
 * Where accepting an insertion puts it: right after its quote, past the older insertions after the same quote that are already in the
 * text there. The server's rule (`comment_actions.insertion_position`), so the mark sits where the text will land.
 */
function insertionPoint(comment: DocComment, comments: DocComment[], text: string, quoteEnd: number): number {
	const age = (item: DocComment) => `${item.createdAt ?? ''} ${item.id}`;
	const older = comments.filter((item) => item.insertAfter && item.decision === 'accepted' && item.anchor === comment.anchor && age(item) < age(comment));
	let point = quoteEnd;
	for (const item of older.sort((a, b) => age(a) < age(b) ? -1 : 1)) {
		if (item.from === point && text.startsWith(item.replacement!, point)) point += item.replacement!.length;
	}
	return point;
}

/** The agent's presence colour: the thread that wrote the suggestion, the same source as its caret. */
const suggestionColor = (comment: DocComment) => agentColor(comment.authorThreadId || comment.author);

/**
 * The highlight ranges for the editor. An open suggestion rides on its range (`suggestion`), drawn in place of
 * the anchor highlight. Of suggestions that overlap, the earliest in document order is inline and the rest are
 * card-only. `accepting` is the id whose Accept is in flight. A comment on part of an image carries its pin, in `colorOf`'s colour.
 */
export function canvasCommentHighlights(comments: DocComment[], text: string, focusedId: string | null, onMarkerFocus: CommentRange['onMarkerFocus'], accepting: string | null = null, colorOf?: (comment: DocComment) => string): CommentRange[] {
	let inlineEnd = -1;
	return comments.filter((comment) => !comment.resolved || (comment.id === focusedId && !comment.decision)).flatMap((comment): CommentRange[] => {
		const anchorRange = canvasCommentRange(comment, text);
		const unread = comment.newReplyIds?.length ? 'reply' : comment.newComment ? 'comment' : undefined;
		// A comment whose original text is gone keeps a point at the line its text last was, where its margin card sits.
		if (!anchorRange && (comment.detached || decidedOpen(comment)) && !comment.resolved && comment.regionNumber == null && comment.from != null) {
			const at = Math.min(Math.max(comment.from, 0), text.length);
			return [{ from: at, to: at, id: comment.id, focused: comment.id === focusedId, onMarkerFocus, point: true, ...(unread ? { unread } : {}) }];
		}
		if (!anchorRange) return [];
		const added = comment.insertAfter && openSuggestion(comment) ? insertionPoint(comment, comments, text, anchorRange.to) : null;
		const range = added == null ? anchorRange : { from: added, to: added };
		let suggestion: InlineSuggestion | undefined;
		if (openSuggestion(comment)) {
			const inline = range.from >= inlineEnd;
			if (inline) inlineEnd = range.to;
			suggestion = { quote: comment.insertAfter ? '' : comment.anchor, insert: comment.replacement!, color: suggestionColor(comment), inline, busy: comment.id === accepting };
		}
		const pin = comment.region && comment.regionNumber != null && colorOf ? { region: comment.region, number: comment.regionNumber, color: colorOf(comment) } : undefined;
		return [{ ...range, id: comment.id, focused: comment.id === focusedId, onMarkerFocus, suggestion, region: !!comment.region, ...(pin ? { pin } : {}), ...(range.from === range.to && !suggestion ? { point: true } : {}), ...(unread ? { unread } : {}) }];
	});
}

/** The document header's comment count: open threads, and resolved ones with unread replies. */
export function commentSurfaceStatus(comments: DocComment[]) {
	return { commentCount: comments.filter((comment) => !comment.resolved || hasUnread(comment)).length };
}

/**
 * A live-tracked comment keeps its two ends where the text moves them: an edit inside its range keeps the thread on the words now inside
 * (the server does the same, so a reload agrees), and text typed just outside is not part of it. An open suggestion is left out: its quote is
 * the text it replaces, so rewriting it would change what it proposes. A decided suggestion behaves as it always has.
 */
function followsText(comment: DocComment, text: string): comment is DocComment & { from: number; to: number } {
	return !!comment.drawn && !comment.review && comment.replacement == null && comment.from != null && comment.to != null && comment.to > comment.from && comment.to <= text.length;
}

/**
 * An accepted suggestion sits on the text it put in the document, not on the quote it replaced, so it is placed,
 * marked and jumped to like any comment. Its range is its replacement alone (`anchoredQuote`), where the server's
 * offsets put it; for an insertion that is the inserted text, after the quote. `anchor` stays the quote, which the
 * card's diff shows. A suggestion whose Accept is in flight reads as accepted once the document holds its
 * replacement, ahead of the server's answer: its offsets are still the quote's, so an insertion's text starts where the quote ends.
 */
function onAppliedText(comment: DocComment, text: string, accepting: string | null): DocComment {
	if (comment.replacement == null || comment.review || comment.from == null) return comment;
	const replacement = comment.replacement;
	if (comment.decision === 'accepted') return { ...comment, to: comment.from + replacement.length };
	const from = comment.insertAfter ? comment.from + comment.anchor.length : comment.from;
	// The replacement standing at `from` is not enough for a non-insertion: a deletion (empty) and a replacement that begins with its own quote both
	// match before the edit lands, so the quote must also be gone from there.
	const edited = comment.insertAfter || !text.startsWith(comment.anchor, from);
	return comment.id === accepting && !comment.decision && edited && text.startsWith(replacement, from)
		? { ...comment, from, to: from + replacement.length, decision: 'accepted' } : comment;
}

/** An accepted suggestion that deleted its text has none left by design: it sits at the point where the text was. */
function acceptedDeletion(comment: DocComment, text: string): boolean {
	return comment.decision === 'accepted' && comment.replacement === '' && !comment.review && comment.from != null && comment.from <= text.length;
}

/**
 * The one displayed status every consumer reads: marker, count, card, margin and drawer.
 * When the text on screen is the text the server's live snapshot saw (`statusText`), the server's
 * `orphaned` and `textChanged` decide; for unsaved edits the same rule runs locally:
 * - textChanged: an open suggestion whose range still holds text, but not the text it replaces
 *   (someone edited inside it). It stays at its line, its card says so, and Accept is off.
 * - orphaned: a suggestion whose Accept the server refused (`refused`, from `suggestionRefusals`)
 *   shows as orphaned until its refusal is cleared, even where the screen still shows its quote. A live row
 *   not yet placed (4.2) is never orphaned. A decided suggestion is never lost: its text changed because
 *   of the decision.
 * - detached: orphaned, and the original text is gone: the range collapsed (everything in it was
 *   deleted), or the quote is nowhere in the document.
 */
function commentStatus(comment: DocComment, text: string, refused: Record<string, SuggestionRefusal>): Pick<DocComment, 'orphaned' | 'textChanged' | 'detached' | 'refusalKind'> {
	const snapshotMatches = comment.statusText === text;
	const kind = refused[comment.id] ? refusalKind(refused[comment.id]) : undefined;
	const changed = kind !== 'no_such_file' && (snapshotMatches ? !!comment.textChanged : comment.replacement != null && !comment.decision && !comment.review
		&& (!!comment.drawn || !!comment.textChanged) && comment.from != null && comment.to != null
		&& comment.to > comment.from && comment.to <= text.length && text.slice(comment.from, comment.to) !== comment.anchor);
	const orphaned = comment.decision ? false : !comment.review && !unplaced(comment) && !changed
		&& (kind !== undefined || (snapshotMatches ? !!comment.orphaned : rangeFor(comment, text) === null && !acceptedDeletion(comment, text)));
	const collapsed = !!comment.drawn && comment.from != null && comment.from === comment.to;
	const quote = anchoredQuote(comment);
	return { orphaned, textChanged: changed, detached: orphaned && (collapsed || !quote || !text.includes(quote)), refusalKind: kind };
}

/**
 * Use canonical resolved anchors, including resolved threads whose text survives, each with its
 * displayed status (`commentStatus`, the only place a listed comment's `orphaned` is set).
 * Orphaned cards sort after located ones. Comments on one image read in their tags' number order (FR13.6).
 */
export function commentsInDocumentOrder(comments: DocComment[], text: string, refused: Record<string, SuggestionRefusal> = {}, accepting: string | null = null): DocComment[] {
	const at = (comment: DocComment) => (unplaced(comment) ? comment.from : canvasCommentRange(comment, text)?.from) ?? Infinity;
	const sameImage = (a: DocComment, b: DocComment) => (a.regionNumber != null && b.regionNumber != null && a.imageSrc === b.imageSrc ? a.regionNumber - b.regionNumber : 0);
	return comments.map((listed) => {
		const comment = followsText(listed, text) ? { ...listed, anchor: text.slice(listed.from, listed.to) } : onAppliedText(listed, text, accepting);
		return { ...comment, ...commentStatus(comment, text, refused) };
	}).sort((a, b) => at(a) - at(b) || sameImage(a, b) || (a.createdAt ?? '').localeCompare(b.createdAt ?? '') || a.id.localeCompare(b.id));
}
