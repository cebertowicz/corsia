// A file's line breaks stay as the file stores them while the editor shows every one as `\n`. This field remembers how
// each break is stored, and the functions here translate a position between the two texts where they meet.
import { invertedEffects } from '@codemirror/commands';
import { ChangeSet, MapMode, StateEffect, StateField, Text, type ChangeDesc, type EditorState, type Extension } from '@codemirror/state';
import type { ViewUpdate } from '@codemirror/view';

/** A line break stored as something other than `\n`: its place in the editor, and how many more characters than the editor the stored text has before it. */
interface Ending { at: number; text: string; extra: number }
type Endings = readonly Ending[];
const NONE: Endings = [];

/** Numbers each ending with how much longer the stored text is before it than the editor's is. */
function numbered(found: { at: number; text: string }[]): Endings {
	let before = 0;
	const endings = found.map(({ at, text }) => {
		const ending = { at, text, extra: before };
		before += text.length - 1;
		return ending;
	});
	return found.length ? endings : NONE;
}

/** The stored text as the editor shows it, and the endings that are not `\n`. */
export function parseStored(raw: string): { text: string; endings: Endings } {
	if (!raw.includes('\r')) return { text: raw, endings: NONE };
	const found: { at: number; text: string }[] = [];
	// Every replacement gives up a character, so an ending's editor place is its stored place less what the ones above gave up.
	let givenUp = 0;
	const text = raw.replace(/\r\n?/g, (ending, at: number) => {
		found.push({ at: at - givenUp, text: ending });
		givenUp += ending.length - 1;
		return '\n';
	});
	return { text, endings: numbered(found) };
}

/** The same endings after an edit, leaving out any the edit removed. */
const moved = (endings: Endings, changes: ChangeDesc): { at: number; text: string }[] => endings.flatMap(({ at, text }) => {
	const to = changes.mapPos(at, 1, MapMode.TrackAfter);
	return to === null ? [] : [{ at: to, text }];
});
/** Endings that read back as the lines `doc` shows: a lone `\r` an edit left right before a `\n` would join it into one break, so it is stored as `\r\n`. */
function apart(endings: Endings, doc: Text): Endings {
	const joins = ({ at, text }: Ending, n: number) => text === '\r' && endings[n + 1]?.at !== at + 1 && doc.sliceString(at + 1, at + 2) === '\n';
	return endings.some(joins) ? numbered(endings.map((ending, n) => joins(ending, n) ? { at: ending.at, text: '\r\n' } : ending)) : endings;
}
const setEndings = StateEffect.define<Endings>({ map: (endings, changes) => numbered(moved(endings, changes)) });

const endingsField = StateField.define<Endings>({
	create: () => NONE,
	update(value, tr) {
		const set = tr.effects.findLast((effect) => effect.is(setEndings));
		if (set) return apart(set.value as Endings, tr.newDoc);
		if (!tr.docChanged || !value.length) return value;
		const next = moved(value, tr.changes);
		const { doc } = tr.startState;
		tr.changes.iterChanges((fromA, _toA, fromB, _toB, inserted) => {
			if (inserted.lines === 1) return;
			// A new line ends as the line it was made in does; on the last line, as the one above.
			const line = doc.lineAt(fromA);
			const like = line.number < doc.lines ? line.to : line.from - 1;
			const text = endingAt(value, like);
			if (text === '\n') return;
			let at = fromB;
			for (let n = 1; n < inserted.lines; n++) {
				at += inserted.line(n).length;
				next.push({ at, text });
				at += 1;
			}
		});
		return apart(numbered(next.sort((a, b) => a.at - b.at)), tr.newDoc);
	},
});

/** Index of the first ending at or after an editor position. */
function after(endings: Endings, pos: number): number {
	let low = 0, high = endings.length;
	while (low < high) {
		const mid = (low + high) >> 1;
		if (endings[mid].at < pos) low = mid + 1;
		else high = mid;
	}
	return low;
}

/** How the line break at an editor position is stored. */
function endingAt(endings: Endings, pos: number): string {
	const ending = endings[after(endings, pos)];
	return ending?.at === pos ? ending.text : '\n';
}

/** The endings this editor state holds. */
const of = (state: EditorState): Endings => state.field(endingsField, false) ?? NONE;
/** How much longer the stored text is before ending `index` than the editor's is. */
const extraBefore = (endings: Endings, index: number) => index ? endings[index - 1].extra + endings[index - 1].text.length - 1 : 0;
/** An editor position as the place the stored text holds it. */
const stored = (endings: Endings, pos: number) => pos + extraBefore(endings, after(endings, pos));

/** A stored position as the place the editor shows it. */
function shown(endings: Endings, pos: number): number {
	let low = 0, high = endings.length;
	while (low < high) {
		const mid = (low + high) >> 1;
		if (endings[mid].at + endings[mid].extra < pos) low = mid + 1;
		else high = mid;
	}
	// Between the `\r` and the `\n` of one ending is the end of its line.
	return low ? Math.max(endings[low - 1].at, pos - extraBefore(endings, low)) : pos;
}
/** Whether a stored position falls between the two characters of one ending. */
const insideEnding = (endings: Endings, pos: number) => stored(endings, shown(endings, pos)) !== pos;

/** An editor position as the place the file holds it. */
export const toStored = (state: EditorState, pos: number) => stored(of(state), pos);
/** A held position as the place the editor shows it. */
export const toShown = (state: EditorState, pos: number) => shown(of(state), pos);
/** A range of held positions as the range the editor shows. */
export const spanToShown = <T extends { from: number; to: number }>(state: EditorState, span: T): T => of(state).length
	? { ...span, from: toShown(state, span.from), to: toShown(state, span.to) }
	: span;

/** The stored text of a stretch of the editor. */
export function storedText(state: EditorState, from = 0, to = state.doc.length): string {
	const endings = of(state);
	let out = '', at = from;
	for (let n = after(endings, from); n < endings.length && endings[n].at < to; n++) {
		out += state.sliceDoc(at, endings[n].at) + endings[n].text;
		at = endings[n].at + 1;
	}
	return out + state.sliceDoc(at, to);
}

/** An edit of the editor as the same edit of the stored text, with every line ending that is now stored differently, in the edited text or not. */
export function storedChanges(update: Pick<ViewUpdate, 'startState' | 'state' | 'changes'>): ChangeSet {
	const { startState, state, changes } = update;
	const old = of(startState), next = of(state);
	if ((!old.length && !next.length) || (changes.empty && old === next)) return changes;
	const specs: { from: number; to: number; insert: Text }[] = [];
	changes.iterChanges((fromA, toA, fromB, toB) => specs.push({
		from: toStored(startState, fromA),
		to: toStored(startState, toA),
		insert: Text.of(storedText(state, fromB, toB).split('\n')),
	}));
	const place = (endings: Endings, n: number) => n < endings.length ? endings[n].at : Infinity;
	changes.iterGaps((fromA, fromB, length) => {
		const by = fromB - fromA;
		let a = after(old, fromA), b = after(next, fromB);
		for (let at; (at = Math.min(place(old, a), place(next, b) - by)) < fromA + length;) {
			const was = place(old, a) === at ? old[a++].text : '\n';
			const now = place(next, b) - by === at ? next[b++].text : '\n';
			const from = stored(old, at);
			if (was !== now) specs.push({ from, to: from + was.length, insert: Text.of(now.split('\n')) });
		}
	});
	// The sort is stable, so words typed right before an ending stay before it.
	return ChangeSet.of(specs.sort((a, b) => a.from - b.from), toStored(startState, startState.doc.length));
}

/** The effect that goes with a change to `parsed.text`, when the whole stored text is replaced from outside. */
export const endingsEffect = (parsed: { endings: Endings }) => setEndings.of(parsed.endings);

/**
 * A change to the stored text made elsewhere, as a change to the editor; null when neither text holds a `\r`. A change
 * that cuts a line ending in two is widened to the whole ending.
 */
export function shownChanges(state: EditorState, delta: { insert?: unknown; delete?: number; retain?: number }[], now: () => string) {
	const old = of(state);
	if (!old.length && !delta.some((part) => typeof part.insert === 'string' && part.insert.includes('\r'))) return null;
	const parsed = parseStored(now());
	// Walk the delta once to collect its changed spans in each text's own counting, then widen and merge them.
	const spans: { a: number; b: number; c: number; d: number }[] = [];
	let was = 0, is = 0;
	for (const part of delta) {
		if (part.retain) {
			was += part.retain;
			is += part.retain;
			continue;
		}
		const gone = part.delete ?? 0;
		const added = typeof part.insert === 'string' ? part.insert.length : 0;
		const last = spans.at(-1);
		if (last && last.b === was && last.d === is) {
			last.b += gone;
			last.d += added;
		} else spans.push({ a: was, b: was + gone, c: is, d: is + added });
		was += gone;
		is += added;
	}
	const whole: typeof spans = [];
	for (const span of spans) {
		if (insideEnding(old, span.a) || insideEnding(parsed.endings, span.c)) { span.a--; span.c--; }
		if (insideEnding(old, span.b) || insideEnding(parsed.endings, span.d)) { span.b++; span.d++; }
		const last = whole.at(-1);
		if (last && span.a < last.b) { last.b = span.b; last.d = span.d; } else whole.push(span);
	}
	const changes = whole
		.map(({ a, b, c, d }) => ({ from: shown(old, a), to: shown(old, b), insert: parsed.text.slice(shown(parsed.endings, c), shown(parsed.endings, d)) }))
		.filter(({ from, to, insert }) => state.sliceDoc(from, to) !== insert);
	return { changes, effects: endingsEffect(parsed) };
}

/**
 * Undo brings back a deleted line break as it was stored, and a lone `\r` that the edit made `\r\n` (`apart`): only the
 * one right before the edit can be. Any other edit keeps no copy, since undo history joins typing and keeps every copy.
 */
const undoEndings = invertedEffects.of((tr) => {
	const old = of(tr.startState), next = of(tr.state);
	if (!old.length && !next.length) return [];
	let lost = tr.effects.some((effect) => effect.is(setEndings));
	tr.changes.iterChangedRanges((fromA, toA, fromB) => {
		lost ||= tr.startState.doc.lineAt(fromA).to < toA || endingAt(old, fromA - 1) !== endingAt(next, fromB - 1);
	});
	return lost ? [setEndings.of(old)] : [];
});

/** The extensions that hold a stored text's line breaks with an editor opened on it. */
export const storedTextExtension = (raw: string): Extension => [endingsField.init(() => parseStored(raw).endings), undoEndings];