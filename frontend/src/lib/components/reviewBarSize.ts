/** Runs `update` now and whenever `el` resizes (and the window, with `withWindow`). Returns the stop function. */
export function watchSize(el: HTMLElement | undefined, update: () => void, withWindow = false): () => void {
	update();
	if (!el) return () => {};
	const sizes = typeof ResizeObserver === 'function' ? new ResizeObserver(update) : null;
	sizes?.observe(el);
	if (withWindow) window.addEventListener('resize', update);
	return () => {
		sizes?.disconnect();
		if (withWindow) window.removeEventListener('resize', update);
	};
}

/** Whether a line's text is cut (clamped or ellipsised) in its box. */
export const isCut = (el: HTMLElement): boolean => el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1;
