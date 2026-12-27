/**
 * Makes a scroller a named Tab stop while it holds more than it shows, so its text can be read with the arrow, Page and
 * End keys. One that fits gets no stop. Checked as Tab is pressed, before it moves focus, so it holds however the content
 * or the scroller came to change size.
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
	const onTab = (event: KeyboardEvent) => { if (event.key === 'Tab') sync(); };
	node.addEventListener('blur', sync);
	// On the window, in capture: ahead of a focus trap's own Tab handling, and also when the focused control has just been removed.
	window.addEventListener('keydown', onTab, true);
	sync();
	return {
		update(next: string) { name = next; sync(); },
		destroy() { node.removeEventListener('blur', sync); window.removeEventListener('keydown', onTab, true); },
	};
}
