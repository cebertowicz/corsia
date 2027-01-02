import { focusableElements, focusStillOurs } from '$lib/actions/focusTrap';
import { isEditableTarget } from '$lib/editableTarget';

/**
 * Moves focus to the sheet's next control, or the one before, going round at the ends and entering from outside.
 * Every step is made here, not only the ends: left to itself, WebKit's Tab stops at text fields and skips buttons.
 * False when nothing in the sheet takes focus, as while it loads.
 */
function stepThrough(sheet: HTMLElement, backwards: boolean): boolean {
	const stops = focusableElements(sheet);
	if (backwards) stops.reverse();
	const at = stops.findIndex((stop) => stop === document.activeElement);
	for (const stop of [...stops.slice(at + 1), ...stops.slice(0, at + 1)]) {
		stop.focus();
		if (document.activeElement === stop) return true;
	}
	return false;
}

/**
 * A press while a dialog is open is not the sheet's, wherever it lands. One that is closing is inert: it stays on the
 * page while it fades, but presses already go through it. Keys stay the dialog's until it has gone (`answer` below).
 */
const dialogTakesPresses = () => [...document.querySelectorAll<HTMLElement>('.modal-layer [aria-modal="true"]')].some((dialog) => !dialog.inert);

/**
 * How a sheet open above a composer is left and walked: a press outside it or Escape closes it, and Tab goes round its
 * controls. One place for all four sheets, so none answers the keyboard differently.
 *
 * The keys are read on the document because opening a sheet moves no focus. A key opens it from its chip; a press leaves
 * focus where it was, which can be the page itself or a field beside the chat. Escape hands focus to the chip, unless it
 * is still where the person had it.
 */
export function watchOpenSheet(composer: () => HTMLElement | undefined, close: () => void): () => void {
	/** What held focus when the sheet opened. Its Escape and Tab are the sheet's until text is typed there again. */
	let openedFrom = document.activeElement;
	const isOurs = (target: EventTarget | null) =>
		target === document.body || (target instanceof Node && !!composer()?.contains(target));
	const onPointerDown = (event: PointerEvent) => {
		const target = event.target;
		if (!(target instanceof Element) || dialogTakesPresses()) return;
		// Another composer's chip is outside: opening its sheet closes this one, so one sheet at a time answers the keys.
		if (composer()?.contains(target) && target.closest('.action-sheet, [data-sheet-trigger]')) return;
		close();
	};
	const answer = (event: KeyboardEvent) => {
		if (event.key !== 'Escape' && event.key !== 'Tab') return;
		if (event.defaultPrevented || event.isComposing) return;
		const root = composer();
		const sheet = root?.querySelector<HTMLElement>('.action-sheet');
		if (!root || !sheet) return;
		// A dialog opened from the sheet is the layer on top.
		if (document.querySelector('.modal-layer')) return;
		if (event.key === 'Tab') {
			if (stepThrough(sheet, event.shiftKey)) event.preventDefault();
			return;
		}
		event.preventDefault();
		const trigger = root.querySelector<HTMLElement>('[data-sheet-trigger].open');
		const handBack = focusStillOurs(sheet, document.activeElement);
		close();
		if (handBack) trigger?.focus();
	};
	const onKeyDown = (event: KeyboardEvent) => {
		if (isOurs(event.target)) answer(event);
	};
	// Read before the control itself: the sheet is the newer layer, so its Escape must not also cancel a comment being written.
	const onKeyDownFirst = (event: KeyboardEvent) => {
		if (event.target !== openedFrom || isOurs(event.target)) return;
		if (['Shift', 'Alt', 'Control', 'Meta'].includes(event.key)) return;
		if (event.key !== 'Escape' && event.key !== 'Tab') {
			if (isEditableTarget(event.target)) openedFrom = null;
			return;
		}
		answer(event);
		if (event.defaultPrevented) event.stopPropagation();
	};
	document.addEventListener('pointerdown', onPointerDown, true);
	document.addEventListener('keydown', onKeyDownFirst, true);
	document.addEventListener('keydown', onKeyDown);
	return () => {
		document.removeEventListener('pointerdown', onPointerDown, true);
		document.removeEventListener('keydown', onKeyDownFirst, true);
		document.removeEventListener('keydown', onKeyDown);
	};
}
