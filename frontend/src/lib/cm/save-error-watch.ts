import { EditorView } from '@codemirror/view';
import { visibleRegion } from './visible-region';
import { releasePlace } from '$lib/documentReadingPlace';
import { saveErrorAboveReviewBar, saveErrorClearance } from './save-error-clearance';

/** The height of the letters on one line of body text, as the caret measures it there: the font's own box, without the line spacing. */
const TEXT_BOX = 1.2;

/** Keeps a document's typing position clear when its save error appears or grows. */
export function watchSaveError(root: HTMLElement, host: () => EditorView | undefined, reviewBarHeight: () => number = () => 0) {
	let notice: HTMLElement | null = null;
	let pressing = false;
	let visible = false;
	let heldEndRoom = 0;
	let lastTop = Infinity;
	let generation = 0;
	let pendingNotice = false;

	function active() {
		const outer = host();
		const element = document.activeElement?.closest<HTMLElement>('.cm-editor');
		const view = element && EditorView.findFromDOM(element);
		if (!outer || !view || !outer.dom.contains(view.dom) || !view.hasFocus || !view.state.selection.main.empty) return null;
		const caret = view.coordsAtPos(view.state.selection.main.head);
		return caret ? { outer, view, caret } : null;
	}

	function remember() {
		const current = active();
		if (!current) { visible = false; return; }
		const band = visibleRegion(current.outer).band;
		const bottom = Math.min(band.bottom, notice?.getBoundingClientRect().top ?? Infinity);
		visible = current.caret.top >= band.top && current.caret.bottom <= bottom;
	}

	function measure(force = false) {
		const outer = host(), message = notice;
		if (!outer || !message || !message.isConnected) return;
		const wasVisible = visible, version = generation;
		outer.requestMeasure({
			read: () => {
				const current = active(), band = visibleRegion(outer).band;
				const box = message.getBoundingClientRect(), scroller = outer.scrollDOM.getBoundingClientRect();
				const caret = current?.caret;
				const barHeight = reviewBarHeight();
				const foot = message.parentElement!.getBoundingClientRect().bottom;
				const barTop = barHeight > 0 ? foot - barHeight : null;
				const above = saveErrorAboveReviewBar(band.top, barTop, box.height, (parseFloat(getComputedStyle(outer.contentDOM).fontSize) || 15) * TEXT_BOX);
				const overBar = barTop !== null && !above;
				const bottom = 12 + (above ? barHeight : 0);
				const top = barTop === null ? box.top : foot - bottom - box.height;
				const geometry = overBar ? { room: 0, move: 0 } : saveErrorClearance({ top: band.top, bottom: scroller.bottom, messageTop: top,
					caretTop: caret?.top ?? band.top, caretBottom: caret?.bottom ?? band.top + outer.defaultLineHeight,
					focused: !!current, empty: !!current, wasVisible, pressing });
				const commentRoom = parseFloat(getComputedStyle(root).getPropertyValue('--document-comment-room')) || 0;
				return { ...geometry, top, bottom, commentRoom, changed: force || top < lastTop - 0.5, version };
			},
			write: (result) => {
				if (notice !== message || result.version !== generation) return;
				pendingNotice = false;
				root.style.setProperty('--save-error-bottom', `${result.bottom}px`);
				root.style.setProperty('--save-error-room', `${result.room}px`);
				heldEndRoom = Math.max(heldEndRoom, result.room + 16, result.commentRoom + 16);
				root.style.setProperty('--save-error-end-room', `${heldEndRoom}px`);
				if (result.changed && result.move > 0 && !pressing) {
					// The reader's place keeper must take the new place, not restore the position from before the notice.
					releasePlace(outer);
					outer.scrollDOM.scrollTop += result.move;
				}
				lastTop = result.top;
			}
		});
	}

	const observer = new ResizeObserver(() => measure());
	observer.observe(root);
	const changed = () => {
		const version = ++generation, outer = host();
		if (!outer) { visible = false; return; }
		// Reading coordinates in an input listener can make CodeMirror redraw before it has read that input.
		outer.requestMeasure({
			key: changed,
			read: () => { if (version === generation && !pendingNotice) remember(); },
			write: () => { if (version === generation && notice) measure(); }
		});
	};
	// Selection notifications can arrive after layout even though they describe the caret before the message.
	const selectionChanged = () => { if (!pendingNotice) changed(); };
	// CodeMirror may scroll to retain its place as the live-status row opens, before our first measure.
	const scrolled = () => { if (!pendingNotice || pressing) changed(); };
	const down = (event: PointerEvent) => { if (event.pointerType === 'touch' || event.pointerType === 'pen') { pressing = true; changed(); } };
	const up = () => { if (pressing) { pressing = false; changed(); } };
	root.addEventListener('pointerdown', down, true);
	window.addEventListener('pointerup', up, true);
	window.addEventListener('pointercancel', up, true);
	root.addEventListener('scroll', scrolled, true);
	root.addEventListener('wheel', changed, true);
	root.addEventListener('input', changed, true);
	root.addEventListener('keyup', changed, true);
	document.addEventListener('selectionchange', selectionChanged);
	remember();

	return {
		remeasure: () => measure(),
		// The status row may already have shifted the caret; retain the last user-driven position only while a message is due.
		prepare(willShow: boolean) {
			pendingNotice = willShow;
			if (willShow && notice) measure();
		},
		setNotice(element: HTMLElement | null) {
			if (notice === element) return;
			if (notice) observer.unobserve(notice);
			notice = element;
			pendingNotice = !!element;
			lastTop = Infinity;
			if (notice) { observer.observe(notice); measure(true); }
		},
		destroy() {
			notice = null;
			generation++;
			observer.disconnect();
			root.removeEventListener('pointerdown', down, true);
			window.removeEventListener('pointerup', up, true);
			window.removeEventListener('pointercancel', up, true);
			root.removeEventListener('scroll', scrolled, true);
			root.removeEventListener('wheel', changed, true);
			root.removeEventListener('input', changed, true);
			root.removeEventListener('keyup', changed, true);
			document.removeEventListener('selectionchange', selectionChanged);
			root.style.removeProperty('--save-error-bottom');
			root.style.removeProperty('--save-error-room');
			root.style.removeProperty('--save-error-end-room');
		}
	};
}
