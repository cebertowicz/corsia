/**
 * Keeps what lies below `node` still on screen while `node` leaves with an outro above a scrolled reader. A browser with
 * scroll anchoring does this by itself; WebKit has none, so there the scroller gives back the height the node loses, in
 * the frame it loses it. At the top of the scroller nothing is given back: the text closes up under the reader's eye.
 */
export function holdBelowOnLeave(node: HTMLElement) {
	const scroller = node.parentElement;
	if (!scroller || 'overflowAnchor' in scroller.style) return;
	let watch: ResizeObserver | null = null;
	let height = 0;
	/** Height lost and not yet given back: a scroller can round its offset, and the rest is owed to the next frame. */
	let owed = 0;
	const giveBack = (now: number) => {
		owed += height - now;
		height = now;
		const from = scroller.scrollTop;
		if (!owed || from <= 0) { owed = 0; return; }
		scroller.scrollTop = from - owed;
		owed -= from - scroller.scrollTop;
	};
	const leaving = () => {
		height = node.getBoundingClientRect().height;
		watch = new ResizeObserver(() => giveBack(node.getBoundingClientRect().height));
		watch.observe(node, { box: 'border-box' });
	};
	node.addEventListener('outrostart', leaving, { once: true });
	return {
		destroy() {
			node.removeEventListener('outrostart', leaving);
			// Removed without an outro (another document took its place): nothing is being held.
			if (!watch) return;
			watch.disconnect();
			giveBack(0);
		},
	};
}
