<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import type * as Y from 'yjs';
	import { liveDocumentBinding } from '$lib/cm/live-document-binding';
	import { EditorView, keymap } from '@codemirror/view';
	import { Compartment, type ChangeDesc } from '@codemirror/state';
	import { history, historyKeymap, defaultKeymap, indentWithTab } from '@codemirror/commands';
	import { markdown } from '@codemirror/lang-markdown';
	import { GFM } from '@lezer/markdown';
	import { docEditorLook } from '$lib/cm/theme';
	import { markdownLivePreview } from '$lib/cm/markdown-live';
	import { imageContext, imageOpener, refreshMarkdownImages, type OpenImageRequest } from '$lib/cm/markdown-image';
	import { linkOpener } from '$lib/cm/markdown-link';
	import { token } from '$lib/stores/auth';
	import { focusedDocComment } from '$lib/stores/docCommentFocus';
	import { get } from 'svelte/store';
	import { markdownTasks } from '$lib/cm/markdown-tasks';
	import { CaretRule, releasesPress } from '$lib/cm/caret-rule';
	import { endingsEffect, parseStored, spanToShown, storedChanges, storedText, storedTextExtension, toShown, toStored } from '$lib/cm/stored-text';
	import { caretAtPress, commentMarks, createSheetCoverage, highlightAtPress, highlightsAtPress, pickHighlight, openCommentIds, paintSignature, setCommentRanges, type CommentRange } from '$lib/cm/comment-marks';
	import { pendingCommentMark, setPendingComment } from '$lib/cm/pending-comment-mark';
	import { type CommentSelection } from '$lib/stores/commentSelection';
	import type { CardMode } from '$lib/docCommentSurfaceState.svelte';
	import { ANCHOR_MOVED } from '$lib/components/ui/Popover.svelte';
	import { commentRail } from '$lib/cm/comment-rail';
	import { imagePins } from '$lib/cm/image-pins';
	import { commentNewSigns } from '$lib/cm/comment-new-signs';
	import { widgetComments } from '$lib/cm/widget-comments';
	import { footOffer, passageOffer, selectionOffer, type SelectionOffer } from '$lib/cm/selection-offer';
	import { cardQuoteLabel } from '$lib/cm/widget-cells';
	import { suggestionMarks } from '$lib/cm/suggestion-marks';
	import { suggestionHistory, suggestionHistoryEffect, type SuggestionHistoryEntry } from '$lib/cm/suggestionHistory';
	import { acceptSuggestion as recordAcceptance, replaceExternalDocument } from '$lib/cm/suggestionAcceptance';
	import { suggestionHistoryKeys } from '$lib/cm/suggestionHistoryKeys';
	import { presenceMarks, setPresenceRanges, type PresenceRange } from '$lib/cm/presence-marks';
	import { createTypedReveal, revealTypedUnder, settleTypedReveals } from '$lib/cm/typed-reveal';
	import { jumpToComment, type JumpTarget } from '$lib/cm/comment-jump';
	import { attachPreviewFeed, type PreviewFrameSource } from '$lib/stores/livePreviewFeed';
	import { captureDocumentPlace, holdPlace, keepPlaceWhenEditorMoves, reportDocumentPlaceOnScroll, type TextDocumentPlace } from '$lib/documentReadingPlace';

	import { commentComposerAnchor } from '$lib/cm/comment-composer-anchor';
	import { documentInputPolicy, dispatchReadingTransactions, clearDocumentInput } from '$lib/cm/document-reading';

	let {
		value = $bindable(''),
		liveText = null,
		typingAllowed = false,
		previews = null,
		readOnly = false,
		reading = false,
		imageBase = null,
		onOpenImage,
		onOpenLink,
		onSave,
		onSelect,
		onAnchorFocus,
		onCaretAway,
		cardMode = 'margin',
		onTyping,
		onSuggestionHover,
		onEdit,
		onLayout,
		highlights = [],
		presence = [],
		pendingComment = null,
		scrollTo = null,
		tabInstanceId = null,
		onDocumentPlace,
		onSuggestionHistory, onSuggestionHistoryRecovery,
	}: {
		value?: string;
		liveText?: Y.Text | null;
		typingAllowed?: boolean;
		/** Where an agent's edits arrive while it is still writing them; they type out before they are saved. */
		previews?: PreviewFrameSource | null;
		readOnly?: boolean;
		reading?: boolean;
		/** Where this document lives, so its markdown images resolve against it; none means they stay links. */
		imageBase?: { path: string; projectId: string | null; imageCacheKey?: string } | null;
		/** Opens a drawn image larger in the canvas; without it an image is only selected. */
		onOpenImage?: (request: OpenImageRequest) => void;
		/** Follows a link written in this document, given its target as written; without it a link is only styled. */
		onOpenLink?: (href: string) => void;
		onSave?: () => void;
		onSelect?: (sel: SelectionOffer | null) => void;
		/** `click` is the press that opened it, when a pointer did; the card then opens at that point. */
		onAnchorFocus?: (id: string, anchor: () => DOMRect | null, viaSuggestion?: boolean, click?: MouseEvent) => void;
		/** A caret came to rest in text no comment covers: whatever card was picked lets go. */
		onCaretAway?: () => void;
		/** How a card opened from the text shows now. Over the text (a popover or the phone sheet) only a click on a highlight opens one, never the caret arriving by keys. */
		cardMode?: CardMode;
		/** The person typed or deleted in the text. */
		onTyping?: () => void;
		onSuggestionHover?: (id: string | null) => void;
		/** `open`: the comments whose text was just typed over, before this edit (`openCommentIds`). */
		onEdit?: (changes: ChangeDesc, open: ReadonlySet<string>) => void;
		onLayout?: (mapPos?: (pos: number) => number) => void;
		highlights?: CommentRange[];
		presence?: PresenceRange[];
		pendingComment?: CommentSelection | null;
		scrollTo?: JumpTarget | null;
		/** The mounted tab identity keeps a delayed scroll sample from landing on the next tab. */
		tabInstanceId?: string | null;
		onDocumentPlace?: (instanceId: string, place: TextDocumentPlace) => void;
		onSuggestionHistory?: (entry: SuggestionHistoryEntry, before: string, after: string) => Promise<boolean>; onSuggestionHistoryRecovery?: () => void;
	} = $props();

	// Read at each remote update, so a dropped connection stops typing without a reconfigure.
	let typingOk = false;
	const typedReveal = createTypedReveal({ canType: () => typingOk });
	let host = $state<HTMLDivElement>();
	let view = $state<EditorView>();
	const roComp = new Compartment(), documentComp = new Compartment(), historyComp = new Compartment();
	let activeText: Y.Text | null = null;
	let binding: ReturnType<typeof liveDocumentBinding> | undefined;
	const localHistory = [historyComp.of(history()), suggestionHistory, suggestionHistoryKeys((entry, before, after) => onSuggestionHistory?.(entry, before, after) ?? Promise.resolve(false), () => onSuggestionHistoryRecovery?.()), keymap.of(historyKeymap)];
	let syncing = false;
	let curHighlights: CommentRange[] = [];

	const composerAnchor = (v: EditorView, from: number, to: number) => commentComposerAnchor(v, from, to, () => pendingComment);

	/** Clear document input at an explicit mode boundary, preserving independent comment focus. */
	export function clearInputSelection() { if (view) clearDocumentInput(view); }
	/** A kept draft's passage offered as a selection of it would be, or the view's foot for one with no place (`to` = `from`); the box marks it, so the input selection goes. */
	export function offerFor(from: number, to: number): SelectionOffer | null { if (!view) return null; ({ from, to } = spanToShown(view.state, { from, to })); const offer = to > from ? passageOffer(view, from, to, composerAnchor) : footOffer(view); clearDocumentInput(view); return offer && offerOut(view, offer); }
	/** The editor's offer, in the stored text's positions and characters. */
	const offerOut = (v: EditorView, offer: SelectionOffer): SelectionOffer => ({
		...offer,
		from: toStored(v.state, offer.from),
		to: toStored(v.state, offer.to),
		text: offer.text === v.state.sliceDoc(offer.from, offer.to) ? storedText(v.state, offer.from, offer.to) : offer.text,
	});

	let moved = false;
	/** Tell open cards their text may have moved. The layout is read once CodeMirror has finished updating. */
	function announceMoved() {
		if (moved) return;
		moved = true;
		requestAnimationFrame(() => { moved = false; window.dispatchEvent(new Event(ANCHOR_MOVED)); });
	}

	/**
	 * Where a comment's text is drawn now. The card reads it again whenever the canvas scrolls or the text moves, so it
	 * stays with its anchor. Null while the text is not drawn: the card hides until it is, and closes if the comment is gone.
	 */
	function liveAnchor(id: string): () => DOMRect | null {
		return () => {
			const range = curHighlights.find((h) => h.id === id);
			return range && view ? rowsOf(view, range.from, range.to, range.suggestion ? id : null) : null;
		};
	}

	import { rowsOf } from '$lib/cm/comment-anchor-geometry';
	import { cellTextRows, textlessCellKey } from '$lib/cm/widget-cell-comment';
	import { openCellState } from '$lib/cm/widget-cell-state';
	import { cellEditorExtensions } from '$lib/cm/widget-cell-setup';

	/** A card's label for a comment on a table's text or its quote from code, read from this editor's own syntax tree; undefined while the editor is not up. */
	export function widgetLabel(from: number | undefined, to: number | undefined, quote: string): string | null | undefined {
		return view ? cardQuoteLabel(view.state, from === undefined ? from : toShown(view.state, from), to === undefined ? to : toShown(view.state, to), quote.replace(/\r\n?/g, '\n')) : undefined;
	}

	/**
	 * Whether the text at `from` (a draft's, or an opened thread's) needs revealing now the sheet that overlays this editor came up
	 * (always) or moved (only when it covered text the reader had in view); a reader's own scroll away from it is never undone.
	 */
	const sheetCoverage = createSheetCoverage();
	export function coveredBySheet(from: number, opening: boolean): boolean { return sheetCoverage(view, view ? toShown(view.state, from) : from, opening); }

	/** The document a label is read from: a new one with every edit, so a cached label knows when its table may have changed. */
	export function widgetLabelStamp(): unknown { return view?.state.doc; }

	/** This editor's view while it is up, for a caller that adds its own extension slot (an email draft's header). */
	export function editorView(): EditorView | undefined { return view; }

	/** Record a server acceptance as one isolated local history step. */
	export function acceptSuggestion(text: string, eventId: string, ids: string[]): boolean {
		return !!view && !activeText && recordAcceptance(view, text, eventId, ids);
	}

	/** A click on a mark drawn inside a table or diagram: one comment opens as a click on its text does, several as their margin marker does. */
	function focusWidgetComments(ids: string[], opener: HTMLElement, click?: MouseEvent, fromText = false) {
		const open = ids.length > 1 ? curHighlights.find((h) => h.id === ids[0])?.onMarkerFocus : undefined;
		if (open) open(ids, opener, undefined, click, fromText); else onAnchorFocus?.(ids[0], liveAnchor(ids[0]), opener.dataset.suggestionId !== undefined || undefined, click);
	}

	/** Which highlight the reader is in: a press decides until a key or a later press moves the caret (`caret-rule.ts`). */
	const caretRule = new CaretRule();

	/** `pressed` is what the press landed on, read when it landed (a press only, never a caret report): the innermost highlight and the threads stacked on that text. */
	function handleSelection(v: EditorView, click?: MouseEvent, typed?: boolean, pressed?: { hit: CommentRange | undefined; stacked: CommentRange[] }) {
		const r = v.state.selection.main;
		const offer = selectionOffer(v, composerAnchor);
		if (r.empty && !offer) {
			const read = caretRule.read(!!click, !!typed, () => click ? (pressed ? pressed.hit : highlightAtPress(v, click, curHighlights)) : pickHighlight(curHighlights.filter((h) => !h.point && r.from >= h.from && r.from <= h.to), cardMode !== 'sheet'));
			if (!read) return;
			onSelect?.(null);
			const { hit, arrived } = read;
			// Where a card would cover the text (sheet, popover), only a tap or click opens it; keys and typing are editing. A tap or click opens a suggestion's card in every mode; a caret that keys moved into a suggestion opens none on the phone (`pickHighlight`).
			const opens = cardMode === 'margin' ? arrived || !!click : !!click;
			if (hit && opens && click) caretAtPress(v, click, hit.id, curHighlights);
			// The caret is read after it has been placed: `r` is the one from before, which can be a position far outside the drawn rows, with no box.
			const caret = v.state.selection.main.from;
			const stacked = hit && !hit.suggestion && click ? (pressed ? pressed.stacked : highlightsAtPress(v, click, curHighlights)).filter((h) => !h.suggestion) : [];
			if (hit && opens && stacked.length > 1 && v.coordsAtPos(caret)) focusWidgetComments(stacked.map((h) => h.id), (click!.target as Element | null)?.closest<HTMLElement>('.cm-comment-anchor') ?? v.dom, click, true);  // two or more threads on the pressed text open as a list, as their margin marker does; a press whose innermost highlight is a suggestion opens that suggestion, as on dev
			else if (hit && opens && v.coordsAtPos(caret)) {
				onAnchorFocus?.(hit.id, liveAnchor(hit.id), hit.suggestion ? true : undefined, click);
			} else if (!hit) onCaretAway?.();
		} else {
			caretRule.range();
			onSelect?.(offer && offerOut(v, offer));
		}
	}

	onMount(() => {
		activeText = liveText;
		binding = activeText ? liveDocumentBinding(activeText) : undefined;
		// The save key is the document's in prose and in an open table cell alike; a cell's edit is in the document as it is typed.
		const saveKey = keymap.of([{ key: 'Mod-s', preventDefault: true, run: () => { onSave?.(); return true; } }]);
		const raw = activeText?.toString() ?? value;
		const v = new EditorView({
			doc: parseStored(raw).text,
			parent: host!,
			dispatchTransactions: dispatchReadingTransactions,
			extensions: [
				storedTextExtension(raw),
				documentComp.of(binding?.extensions ?? localHistory),
				saveKey,
				cellEditorExtensions.of(saveKey),
				keymap.of([indentWithTab, ...defaultKeymap]),
				markdown({ extensions: GFM }),
				docEditorLook,
				markdownLivePreview,
				imageContext.of(() => imageBase && { docPath: imageBase.path, projectId: imageBase.projectId, token: get(token) ?? '', imageCacheKey: imageBase.imageCacheKey }),
				...(onOpenImage ? [imageOpener.of((request) => onOpenImage?.(request))] : []),
				...(onOpenLink ? [linkOpener.of((href) => onOpenLink?.(href))] : []),
				markdownTasks,
				commentMarks,
				pendingCommentMark,
				suggestionMarks(() => ({ focus: (id, click) => onAnchorFocus?.(id, liveAnchor(id), true, click), hover: (id) => onSuggestionHover?.(id) })),
				commentRail,
				widgetComments({ onSelect: (sel) => onSelect?.(sel && view ? offerOut(view, sel) : sel), onFocus: focusWidgetComments }),
				imagePins({ onFocus: focusWidgetComments }),
				commentNewSigns,
				presenceMarks,
				typedReveal,
				EditorView.lineWrapping,
				EditorView.contentAttributes.of({ spellcheck: 'true' }),
				roComp.of(documentInputPolicy(readOnly, reading)),
				EditorView.domEventHandlers({
					mousedown(press, v) {
						caretRule.pressStarted();
						onSelect?.(null);
						// What the press landed on is read now, where the reader pressed: the frame that reads the press can come after the list reloads and the text moves, and the press does not follow it.
						const pressed = { hit: highlightAtPress(v, press, curHighlights), stacked: highlightsAtPress(v, press, curHighlights) };
						// The press is read a frame after mouseup, once the editor has placed the caret; a key that moves it first supersedes the press.
						const up = () => { caretRule.pressUp(press); requestAnimationFrame(() => { if (caretRule.settled(press)) handleSelection(v, press, undefined, pressed); }); };
						window.addEventListener('mouseup', up, { once: true });
						return false;
					}
				}),
				// The caret a press placed can be reported after mouseup as a plain 'select' (CodeMirror labels any report 50 ms past the pointer so, as a phone tap's can be): only a key, or a change that is not the press, drops it (`caret-rule.ts`).
				EditorView.domEventObservers({ keydown() { caretRule.released(); } }),
				EditorView.updateListener.of((u) => {
					if (u.docChanged) {
						value = storedText(u.state);
						if (!syncing && !u.transactions.some(t => t.effects.some(effect => effect.is(suggestionHistoryEffect)))) onEdit?.(storedChanges(u), openCommentIds(u.startState));
						if (u.transactions.some((t) => t.isUserEvent('input') || t.isUserEvent('delete'))) onTyping?.();
					}
					if (u.docChanged || u.geometryChanged || u.viewportChanged) announceMoved();
					if (u.docChanged || u.geometryChanged || u.viewportChanged) {
						// Open cards are told their text may have moved, with a reader of their held places after this edit.
						const changes = u.docChanged ? storedChanges(u) : null;
						onLayout?.(changes ? (p) => changes.mapPos(p) : undefined);
					}
					if (u.transactions.some(releasesPress)) caretRule.released();
					// The editor's selection is the one writer of its Comment offer, an open empty cell's whole-cell offer included: an empty cell opening or emptied raises it, its first character takes it away.
					// The cell closing leaves the offer up, so a press on it (which closes the cell) still lands on it.
					const offerMoved = u.selectionSet || (!!u.state.field(openCellState, false) && textlessCellKey(u.startState) !== textlessCellKey(u.state));
					if (offerMoved && !caretRule.holding() && !u.transactions.some((t) => t.isUserEvent('select.pointer') || t.isUserEvent('select.doc-comment'))) {
						handleSelection(u.view, undefined, u.docChanged);
					}
				})
			]
		});
		view = v;
		const stopKeepingPlace = keepPlaceWhenEditorMoves(v);
		onLayout?.();
		return () => { stopKeepingPlace(); v.destroy(); binding?.destroy(); };
	});

	$effect(() => {
		const source = previews;
		if (view && source) return attachPreviewFeed(view, source);
	});

	// A scroll can fire while a tab switch replaces this editor's content. The scheduled sample retains the source
	// tab key and is discarded if that key changed, so an incoming tab's 0 never overwrites the place it left.
	$effect(() => {
		const current = view;
		const instanceId = tabInstanceId;
		if (!current || !instanceId) return;
		return reportDocumentPlaceOnScroll(current, (place) => { if (tabInstanceId === instanceId) onDocumentPlace?.(instanceId, place); });
	});

	$effect(() => {
		const text = liveText;
		if (!view || text === activeText) return;
		const previous = binding;
		binding = text ? liveDocumentBinding(text) : undefined;
		activeText = text;
		// A different live text (a reset or replacement) cannot be trusted to still hold what was typing.
		if (previous) settleTypedReveals(view);
		const next = parseStored(text?.toString() ?? value);
		syncing = true;
		try {
			// The sync plugin captures its Y.Text at construction. Recreate plugin
			// values for a different store without dispatching its snapshot as edits.
			view.setState(view.state.update({
				effects: [documentComp.reconfigure(binding?.extensions ?? localHistory), endingsEffect(next)],
				changes: { from: 0, to: view.state.doc.length, insert: next.text },
			}).state);
			// Another document is open in this editor: its place is wherever it opened.
			holdPlace(view, captureDocumentPlace(view));
		} finally { syncing = false; previous?.destroy(); }
	});

	$effect(() => {
		const next = value;
		if (liveText) return;
		const current = view && storedText(view.state);
		if (view && current !== undefined && next !== current) {
			// Only the span that differs is replaced, so a comment mark on text this change leaves alone keeps its place (a whole-document
			// replace maps every mark to the end of the document and its comment reads as 'Text changed').
			syncing = true;
			try { replaceExternalDocument(view, next, historyComp); }
			finally { syncing = false; }
		}
	});

	$effect(() => {
		const policy = documentInputPolicy(readOnly, reading);
		view?.dispatch({ effects: roComp.reconfigure(policy) });
	});

	$effect(() => {
		imageBase?.imageCacheKey;
		view?.dispatch({ effects: refreshMarkdownImages.of() });
	});

	$effect(() => {
		// A drop or reconnect decides whether a new arrival types, not whether the ones already typing finish.
		typingOk = typingAllowed;
	});

	let lastPainted = '';
	$effect(() => {
		// A marker's card anchors to the rows of the comment's text, read again as the canvas scrolls.
		const ranges = highlights.map((h) => ({
			...(view ? spanToShown(view.state, h) : h),
			onMarkerFocus: h.onMarkerFocus && ((ids: string[], opener: HTMLElement, _anchor?: () => DOMRect | null, click?: MouseEvent, fromText?: boolean) => h.onMarkerFocus!(ids, opener, () => {
				const focused = get(focusedDocComment);
				const id = focused && ids.includes(focused) ? focused : ids.find((candidate) => curHighlights.some((highlight) => highlight.id === candidate));
				return id ? liveAnchor(id)() : null;
			}, click, fromText)),
		}));
		const sig = paintSignature(ranges);
		if (sig === lastPainted) return;
		lastPainted = sig;
		curHighlights = ranges;
		view?.dispatch({ effects: setCommentRanges.of(ranges) });
		if (view) revealTypedUnder(view, ranges);
	});

	$effect(() => { view?.dispatch({ effects: setPendingComment.of(pendingComment) }); });

	let lastPresencePainted = '';
	$effect(() => {
		const ranges = presence.map((range) => ({
			...range,
			span: view ? { ...spanToShown(view.state, range.span) } : { ...range.span },
			highlightSpan: range.highlightSpan ? { ...(view ? spanToShown(view.state, range.highlightSpan) : range.highlightSpan) } : null,
		}));
		const sig = ranges.map((range) => [
			range.threadId, range.name, range.color, range.span.from, range.span.to,
			range.highlightSpan?.from ?? '', range.highlightSpan?.to ?? '', range.highlightKind ?? '',
		].join(':')).join('|');
		if (sig === lastPresencePainted) return;
		lastPresencePainted = sig;
		// A pending comment anchor never sits on text an agent is still typing; an edit highlight leaves typing alone.
		if (view) revealTypedUnder(view, ranges.flatMap((range) => range.highlightKind === 'comment' && range.highlightSpan ? [range.highlightSpan] : []));
		view?.dispatch({ effects: setPresenceRanges.of(ranges) });
	});

	$effect(() => {
		const target = scrollTo, editor = view;
		if (!editor || !target) return;
		// Only a new target moves the reader. The jump reads other state (the visible band asks whether a sheet is over the
		// text); tracked, a sheet closing would replay the jump and pull focus back to the text from the sheet's opener.
		untrack(() => jumpToComment(editor, spanToShown(editor.state, target), host));
	});
</script>

<div class="md-editor" bind:this={host} tabindex="-1" role="region" aria-label="Document text"></div>

<style>
	.md-editor { height: 100%; width: 100%; text-align: left; }
	.md-editor :global(.cm-editor) { height: 100%; }
</style>
