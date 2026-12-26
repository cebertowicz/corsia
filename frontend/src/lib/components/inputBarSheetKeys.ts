import { focusableElements, focusStillOurs } from '$lib/actions/focusTrap';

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
 * How a sheet open above a composer is left and walked: a press outside it or Escape closes it, and Tab goes round its
 * controls. One place for all four sheets, so none answers the keyboard differently.
 *
 * The keys are read on the document because opening a sheet moves no focus: it stays on the chip, or on the page itself
 * where a click does not focus a button (WebKit). Escape hands focus to the chip, unless the person has moved it.
 */
export function watchOpenSheet(composer: () => HTMLElement | undefined, close: () => void): () => void {
	const onPointerDown = (event: PointerEvent) => {
		const target = event.target;
		if (!(target instanceof Element)) return;
		if (target.closest('.action-sheet') || target.closest('[data-sheet-trigger]')) return;
		close();
	};
	const onKeyDown = (event: KeyboardEvent) => {
		if (event.key !== 'Escape' && event.key !== 'Tab') return;
		if (event.defaultPrevented || event.isComposing) return;
		const root = composer();
		const sheet = root?.querySelector<HTMLElement>('.action-sheet');
		if (!root || !sheet) return;
		// A dialog opened from the sheet is the layer on top, and keys pressed elsewhere on the page are not the sheet's.
		if (document.querySelector('.modal-layer')) return;
		if (event.target !== document.body && !(event.target instanceof Node && root.contains(event.target))) return;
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
	document.addEventListener('pointerdown', onPointerDown, true);
	document.addEventListener('keydown', onKeyDown);
	return () => {
		document.removeEventListener('pointerdown', onPointerDown, true);
		document.removeEventListener('keydown', onKeyDown);
	};
}
