// Markdown editors compensate through their document reading-place keeper.
const SCROLLERS = '[data-reading-scroller], [data-notice-scroll]';
const INSET = '--status-reading-height';

// Older WebKit lacks scrollend. CSSOM View dispatches scroll events in rendering updates; WebKit's
// regular Low Power Mode rate is 30 Hz (~33 ms per update, bug 168837). Four missed updates fit inside
// 150 ms, so use that quiet period to infer settling. An early release preserves the reading position
// through compensation, but writing scrollTop can stop momentum.
export const SCROLL_SETTLE_MS = 150;

type Layout = { height: number; holdOnShrink: boolean; view: string };
type Position = { top: number; remainder: number };

/** Keep the reading line in place as the notice inset changes. An automatic clear can leave the inset until it is scrollable. */
export function preserveNoticeScroll(probe: HTMLElement, layout: Layout) {
	const shell = probe.parentElement;
	if (!shell || typeof ResizeObserver === 'undefined') return;
	let target = layout.height;
	let previousHeight = target;
	let openedWithInset = target;
	let scrollers: HTMLElement[] = [];
	const positions = new Map<HTMLElement, Position>();
	const scrolling = new Set<HTMLElement>();
	let touching: HTMLElement | null = null;
	let lastReader: HTMLElement | null = null;
	let settleTimer: ReturnType<typeof setTimeout> | undefined;
	shell.style.setProperty(INSET, `${target}px`);

	function visibleScrollers() {
		return Array.from(shell!.querySelectorAll<HTMLElement>(SCROLLERS)).filter((node) =>
			node.clientHeight > 0 && /^(auto|scroll)$/.test(getComputedStyle(node).overflowY));
	}

	function isScrolling(scroller: HTMLElement) {
		return touching === scroller || scrolling.has(scroller);
	}

	function moveReadingLine(scroller: HTMLElement, delta: number) {
		if (isScrolling(scroller)) { positions.delete(scroller); return; }
		const top = scroller.scrollTop;
		const limit = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
		const saved = positions.get(scroller);
		// Layout may already have clamped the previous offset at the new bottom.
		const tracked = saved && Math.abs(Math.min(saved.top, limit) - top) <= 1 ? saved : undefined;
		const next = Math.min(limit, Math.max(0, (tracked?.top ?? top) + delta + (tracked?.remainder ?? 0)));
		scroller.scrollTop = next;
		positions.set(scroller, { top: scroller.scrollTop, remainder: next - scroller.scrollTop });
	}

	function finishShift() {
		for (const scroller of scrollers) scroller.removeAttribute('data-notice-shifting');
		scrollers = [];
		positions.clear();
		observer.unobserve(probe);
	}

	const observer = new ResizeObserver(() => {
		const height = probe.getBoundingClientRect().height;
		const delta = height - previousHeight;
		previousHeight = height;
		if (delta) for (const scroller of scrollers) moveReadingLine(scroller, delta);
		if (Math.abs(height - target) <= 0.02) finishShift();
	});

	function shiftTo(height: number, compensate = true) {
		finishShift();
		target = height;
		if (compensate && Math.abs(previousHeight - target) > 0.02) {
			scrollers = visibleScrollers();
			for (const scroller of scrollers) {
				positions.set(scroller, { top: scroller.scrollTop, remainder: 0 });
				scroller.setAttribute('data-notice-shifting', '');
				if (height > previousHeight) scroller.setAttribute('data-notice-room', '');
			}
			observer.observe(probe);
		} else {
			previousHeight = height;
		}
		shell!.style.setProperty(INSET, `${height}px`);
	}

	function canRelease(reader: HTMLElement) {
		return !isScrolling(reader) && reader.scrollTop + 0.5 >= target - layout.height;
	}

	function onScroll(event: Event) {
		const reader = event.target;
		if (!(reader instanceof HTMLElement) || !reader.matches(SCROLLERS)) return;
		const saved = positions.get(reader);
		if (saved && Math.min(saved.top, reader.scrollHeight - reader.clientHeight) === reader.scrollTop) return;
		lastReader = reader;
		scrolling.add(reader);
		if (!('onscrollend' in reader)) {
			clearTimeout(settleTimer);
			settleTimer = setTimeout(() => {
				for (const scroller of scrolling) settle(scroller);
			}, SCROLL_SETTLE_MS);
		}
	}

	function settle(reader: HTMLElement) {
		scrolling.delete(reader);
		if (target > layout.height && canRelease(reader)) shiftTo(layout.height);
	}

	function onScrollEnd(event: Event) {
		const reader = event.target;
		if (reader instanceof HTMLElement && reader.matches(SCROLLERS) && 'onscrollend' in reader) settle(reader);
	}

	function onTouchStart(event: TouchEvent) {
		touching = event.target instanceof Element ? event.target.closest<HTMLElement>(SCROLLERS) : null;
	}

	function onTouchEnd(event: TouchEvent) {
		if (event.touches.length || !touching) return;
		const reader = touching;
		touching = null;
		if (!scrolling.has(reader)) settle(reader);
	}

	function clearRoom(changingSettings = false) {
		const addedInset = Math.max(0, previousHeight - openedWithInset);
		for (const scroller of shell!.querySelectorAll<HTMLElement>('[data-notice-room]')) {
			// Settings replaces the section inside a shared scroller. The desktop list keeps its reading line.
			if (changingSettings && scroller.matches('nav.desktop-nav')) continue;
			if (changingSettings && scroller.matches('.settings-content[data-notice-scroll]') && addedInset) {
				scroller.scrollTop = Math.max(0, scroller.scrollTop - addedInset);
			}
			scroller.removeAttribute('data-notice-room');
		}
		if (!changingSettings) return;
		scrollers = scrollers.filter((scroller) => {
			if (scroller.matches('nav.desktop-nav')) return true;
			scroller.removeAttribute('data-notice-shifting');
			positions.delete(scroller);
			return false;
		});
	}

	const listeners = new AbortController();
	const options = { capture: true, passive: true, signal: listeners.signal };
	shell.addEventListener('scroll', onScroll, options);
	shell.addEventListener('scrollend', onScrollEnd, options);
	shell.addEventListener('touchstart', onTouchStart, options);
	shell.addEventListener('touchend', onTouchEnd, options);
	shell.addEventListener('touchcancel', onTouchEnd, options);

	return {
		update(next: Layout) {
			const viewChanged = next.view !== layout.view;
			const changingSettings = viewChanged && next.view.startsWith('settings:') && layout.view.startsWith('settings:');
			const heightChanged = next.height !== layout.height;
			layout = next;
			if (viewChanged) {
				lastReader = touching = null;
				scrolling.clear();
				clearTimeout(settleTimer);
				clearRoom(changingSettings);
				openedWithInset = layout.height;
				if (!changingSettings || target !== layout.height) shiftTo(layout.height, false);
			} else if (heightChanged) {
				const readers = visibleScrollers();
				const reader = lastReader && readers.includes(lastReader) ? lastReader : readers.find((node) => !canRelease(node)) ?? readers[0];
				if (layout.holdOnShrink && target > layout.height && reader && !canRelease(reader)) {
					shiftTo(previousHeight);
				} else {
					shiftTo(layout.height);
				}
			}
		},
		destroy() {
			finishShift();
			clearRoom();
			listeners.abort();
			clearTimeout(settleTimer);
			shell.style.removeProperty(INSET);
		},
	};
}
