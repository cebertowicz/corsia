/**
 * Makes a scroller a named Tab stop while it holds more than it shows, so its text can be read with the arrow, Page and
 * End keys. One that fits gets no stop. For a scroller sized by its content up to a cap: any change in whether it
 * overflows also changes its own height, which is all this watches.
 */
export function keyboardScroll(node: HTMLElement, label: string) {
	let name = label;
	const sync = () => {
		if (node.scrollHeight > node.clientHeight + 1) {
			node.tabIndex = 0;
			node.setAttribute('role', 'region');
			node.setAttribute('aria-label', name);
		} else if (document.activeElement !== node) {
			// Taking the stop away while it holds focus would drop the person out of the drawer; blur runs this again.
			for (const attribute of ['tabindex', 'role', 'aria-label']) node.removeAttribute(attribute);
		}
	};
	node.addEventListener('blur', sync);
	const resize = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(sync);
	resize?.observe(node);
	sync();
	return {
		update(next: string) { name = next; sync(); },
		destroy() { node.removeEventListener('blur', sync); resize?.disconnect(); },
	};
}
