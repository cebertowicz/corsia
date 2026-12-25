/** At or under this window width a table always stacks: the phone layout. */
const PHONE_WINDOW_PX = 600;

/**
 * Puts the class `stacked` on a table in a phone-sized window, and in a wider one while the table is wider than its parent.
 * The table's needed width depends on its columns and figures, so it is measured as a table each time and never assumed.
 */
export function stackWhenTooWide(table: HTMLTableElement) {
	const room = table.parentElement;
	if (!room) return {};
	let frame = 0;
	const fit = () => {
		table.classList.remove('stacked');
		// Both widths are rounded to whole pixels, so one pixel over is not an overflow.
		table.classList.toggle('stacked', window.innerWidth <= PHONE_WINDOW_PX || table.offsetWidth > room.clientWidth + 1);
	};
	// Stacking changes the parent's height, so a resize is answered in the next frame, outside the observer's own pass.
	const resize = typeof ResizeObserver === 'function' ? new ResizeObserver(() => {
		cancelAnimationFrame(frame);
		frame = requestAnimationFrame(fit);
	}) : null;
	resize?.observe(room);
	// New figures can need more or less room at the same width.
	const content = new MutationObserver(fit);
	content.observe(table, { childList: true, characterData: true, subtree: true });
	fit();
	return { destroy() { cancelAnimationFrame(frame); resize?.disconnect(); content.disconnect(); } };
}
