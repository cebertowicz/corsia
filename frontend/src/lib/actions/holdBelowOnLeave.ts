/**
 * Keeps what lies below `node` still on screen while `node` leaves with an outro above a scrolled reader. A browser with
 * scroll anchoring does this by itself; WebKit has none, so there the scroller gives back the height the node loses, in
 * the frame it loses it. At the top of the scroller nothing is given back: the text closes up under the reader's eye.
 * Near the end the browser moves the scroller up by itself, to the shorter page's new end; only the rest is given back.
 */
export function holdBelowOnLeave(node: HTMLElement) {
	const scroller = node.parentElement;
	if (!scroller || 'overflowAnchor' in scroller.style) return;
	let watch: ResizeObserver | null = null;
	let height = 0;
	/** Height lost and not yet given back: a scroller can round its offset, and the rest is owed to the next frame. */
	let owed = 0;
	/** Where the scroller stood after the last frame. */
	let stood = 0;
	const giveBack = (now: number) => {
		owed += height - now;
		height = now;
		const from = scroller.scrollTop;
		const atEnd = from >= scroller.scrollHeight - scroller.clientHeight - 1;
		// Its whole pixels can be up to one more than was lost; that much is carried, so it never adds up.
		if (atEnd && from < stood) owed = Math.max(-1, owed - (stood - from));
		if (from <= 0) owed = 0;
		else if (owed > 0) {
			scroller.scrollTop = from - owed;
			owed -= from - scroller.scrollTop;
		}
		stood = scroller.scrollTop;
	};
	const leaving = () => {
		height = node.getBoundingClientRect().height;
		stood = scroller.scrollTop;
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
