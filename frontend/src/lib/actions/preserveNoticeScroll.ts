// Markdown editors compensate through their document reading-place keeper.
const SCROLLERS = '[data-reading-scroller], [data-notice-scroll]';

type ReadingPosition = {
	/** The last position written here and the portion still available to reverse. */
	top: number;
	advance: number;
	remainder: number;
};

/** Keep the visible reading line still as the shell's animated top inset changes. */
export function preserveNoticeScroll(probe: HTMLElement, target: number) {
	const shell = probe.parentElement;
	if (!shell || typeof ResizeObserver === 'undefined') return;
	const positions = new Map<HTMLElement, ReadingPosition>();
	let scrollers: HTMLElement[] = [];
	let previousHeight = probe.getBoundingClientRect().height;

	const onScroll = (event: Event) => {
		const scroller = event.target;
		if (!(scroller instanceof HTMLElement)) return;
		const saved = positions.get(scroller);
		if (!saved) return;
		const limit = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
		if (Math.abs(scroller.scrollTop - Math.min(saved.top, limit)) > 1) positions.delete(scroller);
	};
	shell.addEventListener('scroll', onScroll, true);

	function moveReadingLine(scroller: HTMLElement, delta: number) {
		const top = scroller.scrollTop;
		const limit = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
		const saved = positions.get(scroller);
		// The browser may already have clamped the offset at the new bottom during a collapse.
		const expected = saved ? Math.min(saved.top, limit) : top;
		const tracked = saved && Math.abs(expected - top) <= 1 ? saved : undefined;
		const advance = tracked?.advance ?? 0;
		const shift = delta > 0 ? delta : Math.max(delta, -advance);
		if (delta < 0 && advance === 0) {
			positions.delete(scroller);
			return;
		}
		const from = tracked?.top ?? top;
		const next = Math.min(limit, Math.max(0, from + shift + (tracked?.remainder ?? 0)));
		scroller.scrollTop = next;
		positions.set(scroller, {
			top: scroller.scrollTop,
			advance: Math.max(0, advance + scroller.scrollTop - from),
			remainder: next - scroller.scrollTop,
		});
	}

	const raiseOrLower = () => {
		const height = probe.getBoundingClientRect().height;
		const delta = height - previousHeight;
		previousHeight = height;
		if (delta) for (const scroller of scrollers) moveReadingLine(scroller, delta);
		if (Math.abs(height - target) <= 0.02) {
			for (const scroller of scrollers) scroller.removeAttribute('data-notice-shifting');
			scrollers = [];
			observer.unobserve(probe);
			if (target === 0) positions.clear();
		}
	};
	const observer = new ResizeObserver(raiseOrLower);

	return {
		update(next: number) {
			if (target === next) return;
			target = next;
			for (const scroller of scrollers) scroller.removeAttribute('data-notice-shifting');
			scrollers = Array.from(shell.querySelectorAll<HTMLElement>(SCROLLERS)).filter((node) =>
				node.clientHeight > 0 && /^(auto|scroll)$/.test(getComputedStyle(node).overflowY));
			for (const scroller of positions.keys()) if (!scrollers.includes(scroller)) positions.delete(scroller);
			// Temporarily give this action sole ownership of the inset adjustment. Native anchoring resumes at rest.
			for (const scroller of scrollers) scroller.setAttribute('data-notice-shifting', '');
			observer.observe(probe);
		},
		destroy() {
			observer.disconnect();
			shell.removeEventListener('scroll', onScroll, true);
			for (const scroller of scrollers) scroller.removeAttribute('data-notice-shifting');
		},
	};
}
