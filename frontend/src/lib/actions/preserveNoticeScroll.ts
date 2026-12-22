const SCROLLERS = '[data-reading-scroller], [data-notice-scroll]';
const INSET = '--status-reading-height';
const ROOM = 'data-notice-room';
const SHIFTING = 'data-notice-shifting';

// Older WebKit lacks scrollend. CSSOM View dispatches scroll events in rendering updates; WebKit's
// regular Low Power Mode rate is 30 Hz (~33 ms per update, bug 168837). Four missed updates fit inside
// 150 ms, so use that quiet period to infer settling. An early release preserves the reading position
// through compensation, but writing scrollTop can stop momentum.
export const SCROLL_SETTLE_MS = 150;

type Layout = { height: number; holdOnShrink: boolean; view: string };

/** Change the inset and offsets together, between gestures. */
export function preserveNoticeScroll(shell: HTMLElement, wanted: Layout) {
	let applied = wanted.height;
	// A valued mark identifies content that can be replaced inside a surviving scroller.
	const marks = new Map<HTMLElement, { name: string; initialInset: number }>();
	const scrolling = new Set<HTMLElement>();
	let touching = false;
	let lastReader: HTMLElement | null = null;
	let settleTimer: ReturnType<typeof setTimeout> | undefined;

	function apply(viewChanged = false) {
		// A scroller removed mid-scroll never delivers its scrollend here.
		for (const reader of scrolling) if (!shell.contains(reader)) scrolling.delete(reader);
		if (!viewChanged && (touching || scrolling.size || applied === wanted.height)) return;
		const scrollers = Array.from(shell.querySelectorAll<HTMLElement>(SCROLLERS));
		const readers = scrollers.filter(node => node.clientHeight > 0 && /^(auto|scroll)$/.test(getComputedStyle(node).overflowY));
		const delta = wanted.height - applied;
		if (!viewChanged && wanted.holdOnShrink && delta < 0) {
			const checking = lastReader && readers.includes(lastReader) ? [lastReader] : readers;
			if (checking.some(reader => reader.scrollTop + 0.5 < -delta)) return;
		}

		const offsets = new Map<HTMLElement, number>();
		for (const reader of readers) {
			const name = reader.getAttribute('data-notice-scroll');
			const mark = marks.get(reader);
			if (!viewChanged || (name && name === mark?.name)) {
				if (delta > 0) reader.setAttribute(ROOM, '');
				offsets.set(reader, reader.scrollTop + delta);
			} else if (name && mark) {
				offsets.set(reader, reader.scrollTop - Math.max(0, applied - mark.initialInset));
			}
		}
		for (const reader of offsets.keys()) reader.setAttribute(SHIFTING, '');
		for (const reader of scrollers) {
			const name = reader.getAttribute('data-notice-scroll');
			const survives = name && marks.get(reader)?.name === name;
			if (!wanted.height || (viewChanged && !survives)) reader.removeAttribute(ROOM);
			if (name && !survives) marks.set(reader, { name, initialInset: wanted.height });
		}
		for (const reader of marks.keys()) if (!shell.contains(reader)) marks.delete(reader);
		applied = wanted.height;
		shell.style.setProperty(INSET, `${applied}px`);
		for (const [reader, top] of offsets) {
			reader.scrollTop = top;
			reader.removeAttribute(SHIFTING);
		}
	}

	function settle(reader: HTMLElement) {
		scrolling.delete(reader);
		apply();
	}

	function onScroll(event: Event) {
		const reader = event.target;
		if (!(reader instanceof HTMLElement)) return;
		const mark = reader.closest<HTMLElement>(SCROLLERS);
		if (!mark) return;
		lastReader = mark;
		scrolling.add(reader);
		if ('onscrollend' in reader) return;
		clearTimeout(settleTimer);
		settleTimer = setTimeout(() => {
			for (const scroller of scrolling) if (!('onscrollend' in scroller)) scrolling.delete(scroller);
			apply();
		}, SCROLL_SETTLE_MS);
	}

	function onScrollEnd(event: Event) {
		const reader = event.target;
		if (reader instanceof HTMLElement && 'onscrollend' in reader && scrolling.has(reader)) settle(reader);
	}

	function onTouchStart(event: TouchEvent) {
		if (event.target instanceof Element && event.target.closest(SCROLLERS)) touching = true;
	}

	function onTouchEnd(event: TouchEvent) {
		if (event.touches.length || !touching) return;
		touching = false;
		apply();
	}

	function resetMovement() {
		clearTimeout(settleTimer);
		scrolling.clear();
		touching = false;
		lastReader = null;
	}

	apply(true);
	const listeners = new AbortController();
	const options = { capture: true, passive: true, signal: listeners.signal };
	shell.addEventListener('scroll', onScroll, options);
	shell.addEventListener('scrollend', onScrollEnd, options);
	shell.addEventListener('touchstart', onTouchStart, options);
	shell.addEventListener('touchend', onTouchEnd, options);
	shell.addEventListener('touchcancel', onTouchEnd, options);

	return {
		update(next: Layout) {
			const viewChanged = wanted.view !== next.view;
			wanted = next;
			if (viewChanged) resetMovement();
			apply(viewChanged);
		},
		destroy() {
			listeners.abort();
			resetMovement();
			for (const reader of shell.querySelectorAll(`[${ROOM}]`)) reader.removeAttribute(ROOM);
			shell.style.removeProperty(INSET);
		},
	};
}
