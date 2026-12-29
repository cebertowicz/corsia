import { EditorView } from '@codemirror/view';
import { visibleRegion } from './visible-region';
import { releasePlace } from '$lib/documentReadingPlace';
import { saveErrorClearance } from './save-error-clearance';

/** Keeps a document's typing position clear when its save error appears or grows. */
export function watchSaveError(root: HTMLElement, host: () => EditorView | undefined) {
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
				const geometry = saveErrorClearance({ top: band.top, bottom: scroller.bottom, messageTop: box.top,
					caretTop: caret?.top ?? band.top, caretBottom: caret?.bottom ?? band.top + 18,
					focused: !!current, empty: !!current, wasVisible, pressing });
				const commentRoom = parseFloat(getComputedStyle(root).getPropertyValue('--document-comment-room')) || 0;
				return { ...geometry, top: box.top, commentRoom, changed: force || box.top < lastTop - 0.5, version };
			},
			write: (result) => {
				if (notice !== message || result.version !== generation) return;
				pendingNotice = false;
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
	const changed = () => { generation++; remember(); if (notice) measure(); };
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
		// The status row may already have shifted the caret; retain the last user-driven position only while a message is due.
		prepare(willShow: boolean) {
			pendingNotice = willShow;
			if (willShow && notice) measure();
		},
		setNotice(element: HTMLElement | null) {
			if (notice === element) return;
			if (notice) observer.unobserve(notice);
			notice = element;
			if (element) root.classList.add('save-error-held');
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
			root.classList.remove('save-error-held');
			root.style.removeProperty('--save-error-room');
			root.style.removeProperty('--save-error-end-room');
		}
	};
}
