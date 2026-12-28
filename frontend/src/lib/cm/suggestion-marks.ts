import { Facet, type EditorState, type Extension, type Range } from '@codemirror/state';
import { Decoration, EditorView, WidgetType, type DecorationSet } from '@codemirror/view';
import { commentRanges, type InlineSuggestion } from './comment-marks';
import { suggestionTones } from './suggestion-tones';

const ID_ATTR = 'data-suggestion-id';
const HEX = /^#[0-9a-f]{6}$/i;

const sameTyping = (a: ReadonlyMap<string, string>, b: ReadonlyMap<string, string>) =>
	a.size === b.size && [...a].every(([id, typed]) => b.get(id) === typed);

/** Suggestions an agent lane is still typing, by id, with what it has typed so far (`typed-reveal-state` provides it). */
export const suggestionTyping = Facet.define<ReadonlyMap<string, string>, ReadonlyMap<string, string>>({
	combine: (values) => values.length === 1 ? values[0] : new Map(values.flatMap((value) => [...value])),
	compare: sameTyping,
	compareInput: sameTyping,
});

/**
 * Typed-reveal seam: the text the insert shows. While the suggesting agent's lane types it, that is what
 * has typed so far; otherwise, or when the typed text is not the insert's start, the whole insert.
 */
export function suggestionInsertShown(insert: string, typed?: string): string {
	return typed !== undefined && insert.startsWith(typed) ? typed : insert;
}

/** The suggestion's own colour as style variables: raw for the tint, plus a text tone per theme (4.5:1). */
export function colourStyle(colour: string): string {
	const base = HEX.test(colour) ? colour : 'var(--accent)';
	const tones = suggestionTones(base);
	return `--suggestion-color:${base};--suggestion-tone-light:${tones.light};--suggestion-tone-dark:${tones.dark}`;
}

/**
 * The inserted text. It is not document text: the string sits in an attribute and is drawn by CSS, so it is
 * neither selectable nor copied, and in-page find never matches it.
 */
class SuggestionInsert extends WidgetType {
	constructor(
		private readonly id: string,
		private readonly suggestion: InlineSuggestion,
		private readonly focused: boolean,
		private readonly afterStrike: boolean,
		private readonly shown: string,
	) { super(); }

	eq(other: SuggestionInsert): boolean {
		return this.id === other.id && this.focused === other.focused && this.afterStrike === other.afterStrike
			&& this.shown === other.shown && this.suggestion.color === other.suggestion.color
			&& !!this.suggestion.busy === !!other.suggestion.busy;
	}

	toDOM(): HTMLElement {
		const insert = document.createElement('span');
		insert.className = 'cm-suggestion-insert';
		if (this.focused) insert.classList.add('cm-suggestion-focus');
		if (this.afterStrike) insert.classList.add('cm-suggestion-insert-after');
		insert.setAttribute(ID_ATTR, this.id);
		insert.setAttribute('style', colourStyle(this.suggestion.color));
		insert.setAttribute('data-insert', this.shown);
		insert.contentEditable = 'false';
		// Screen readers read CSS generated content, so the drawn insert would run on from the struck text with no cue.
		// Its card carries the suggestion for assistive tech instead.
		insert.setAttribute('aria-hidden', 'true');
		if (this.suggestion.busy) insert.setAttribute('aria-busy', 'true');
		return insert;
	}

	// Pointer events reach the editor's handlers below, which focus the card.
	ignoreEvent(): boolean { return false; }
}

function marks(state: EditorState): DecorationSet {
	const length = state.doc.length;
	const typing = state.facet(suggestionTyping);
	const out: Range<Decoration>[] = [];
	for (const range of state.field(commentRanges)) {
		const suggestion = range.suggestion;
		if (!suggestion) continue;
		const from = Math.min(range.from, length), to = Math.min(range.to, length);
		const style = colourStyle(suggestion.color);
		const focus = range.focused ? ' cm-suggestion-focus' : '';
		// Overlapped by an earlier open suggestion: its card shows it, and the editor only tints its range while focused.
		if (!suggestion.inline) {
			if (focus && from < to) out.push(Decoration.mark({ class: 'cm-suggestion-focus', attributes: { style } }).range(from, to));
			continue;
		}
		if (from < to) {
			const attributes: Record<string, string> = { style, [ID_ATTR]: range.id };
			if (suggestion.busy) attributes['aria-busy'] = 'true';
			out.push(Decoration.mark({ class: `cm-suggestion-del${focus}`, attributes }).range(from, to));
		}
		if (suggestion.insert) {
			out.push(Decoration.widget({
				widget: new SuggestionInsert(range.id, suggestion, !!range.focused, from < to,
					suggestionInsertShown(suggestion.insert, typing.get(range.id))),
				side: 1,
			}).range(to));
		}
	}
	return Decoration.set(out, true);
}

export interface SuggestionPointer {
	/** The insert was pressed (or tapped): focus its card, opened at the press. */
	focus: (id: string, click: MouseEvent) => void;
	/** The pointer entered a suggestion's strike or insert, or left it (null). */
	hover: (id: string | null) => void;
}

const suggestionOf = (target: EventTarget | null): HTMLElement | null =>
	target instanceof Element ? target.closest<HTMLElement>(`[${ID_ATTR}]`) : null;

const theme = EditorView.baseTheme({
	'.cm-suggestion-del': {
		color: 'var(--suggestion-tone-dark)',
		textDecoration: 'line-through',
		textDecorationThickness: '1px',
	},
	'.cm-suggestion-insert': {
		color: 'var(--suggestion-tone-dark)',
		textDecoration: 'underline',
		textDecorationThickness: '1px',
		textUnderlineOffset: '2px',
		userSelect: 'none',
		cursor: 'default',
		// Break between words; one unbreakable token falls back to anywhere.
		wordBreak: 'normal',
		overflowWrap: 'anywhere',
	},
	// In a table cell `anywhere` also shrinks the column's minimum width, so words break mid-word; `break-word` does not.
	'td .cm-suggestion-insert, th .cm-suggestion-insert': { overflowWrap: 'break-word' },
	'.cm-suggestion-insert::after': { content: 'attr(data-insert)' },
	// Presentation only: never part of the document or a copy.
	'.cm-suggestion-insert-after': { marginLeft: '0.25em' },
	'.cm-suggestion-insert-below': { display: 'block', marginLeft: 0 },
	// Text suggested below a table, inside the table's own block, keeps its line breaks.
	'.cm-suggestion-added .cm-suggestion-insert': { whiteSpace: 'pre-wrap' },
	// Where a suggestion ends its table, the break and the rows below it have no cell borders: accepting takes those rows out of the
	// table. The row above keeps its bottom border, and the text does not move, since the borders keep their width.
	'.cm-md-table .cm-suggestion-split > td': { height: '2.5em' },
	'.cm-md-table .cm-suggestion-split > td, .cm-md-table .cm-suggestion-split ~ tr > td': { borderColor: 'transparent' },
	'.cm-suggestion-focus': {
		backgroundColor: 'color-mix(in srgb, var(--suggestion-color) 12%, transparent)',
		borderRadius: '2px',
	},
	'html[data-theme="light"] & .cm-suggestion-del, html[data-theme="light"] & .cm-suggestion-insert': {
		color: 'var(--suggestion-tone-light)',
	},
	'html[data-theme="light"] & .cm-suggestion-focus': {
		backgroundColor: 'color-mix(in srgb, var(--suggestion-color) 8%, transparent)',
	},
});

/** The inline marks of open suggestions, derived from `commentRanges`, with the pointer behavior that goes with them. */
export function suggestionMarks(pointer: () => SuggestionPointer): Extension[] {
	// A touch has no pointer resting on the text: the mouseover a browser sends after one is its selection starting (a long press), and focusing the suggestion then redraws its marks and drops that selection.
	// The last pointer to arrive decides, so a mouse that moves over the text after a touch (a touch laptop, a tablet with a trackpad) hovers again without a press.
	let touched = false;
	const arrived = (event: PointerEvent) => { touched = event.pointerType === 'touch'; return false; };
	return [
		EditorView.decorations.compute([commentRanges, suggestionTyping], marks),
		theme,
		EditorView.domEventHandlers({
			pointerdown: arrived,
			pointerover: arrived,
			mousedown(event) {
				const insert = suggestionOf(event.target);
				const id = insert?.classList.contains('cm-suggestion-insert') ? insert.getAttribute(ID_ATTR) : null;
				if (!insert || !id) return false;
				// The insert is not document text: pressing it never moves the caret or starts an edit.
				event.preventDefault();
				pointer().focus(id, event);
				return true;
			},
			mouseover(event) {
				const id = suggestionOf(event.target)?.getAttribute(ID_ATTR);
				if (id && !touched) pointer().hover(id);
				return false;
			},
			mouseout(event) {
				const id = suggestionOf(event.target)?.getAttribute(ID_ATTR);
				if (id && suggestionOf(event.relatedTarget)?.getAttribute(ID_ATTR) !== id) pointer().hover(null);
				return false;
			},
		}),
	];
}
