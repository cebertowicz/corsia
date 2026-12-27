const SCROLLERS = '[data-reading-scroller], [data-notice-scroll]';
const INSET = '--status-reading-height';
const ROOM = 'data-notice-room';
const SHIFTING = 'data-notice-shifting';
// A pane beside the chat or list. The notice isn't over it, so it takes no room and nothing in it moves.
const CLEAR = '[data-notice-clear]';
// A floating card is placed by what lies under it: moving that moves the card and what is being typed in it. Only a
// document with the whole view moves under a card. Beside the chat or list it takes no room, and chat text keeps its place.
const CARD = '[data-popover]';
// A view with its own controls under the header. The notice would cover them for as long as the card is in use, so the
// page doesn't wait there.
const CONTROLS = '[data-notice-controls]';

// The view is at rest once no scroll event has come for this long. scrollend can't say so: browsers send none when
// they move the offset themselves (content above the reader or at the end changes height) or when a scrolling box
// leaves the page. Scroll events come once per rendering update; WebKit's Low Power Mode rate is 30 Hz (~33 ms, bug
// 168837), so 150 ms spans four missed updates. A page too busy to draw can miss more, so the wait ends in the next
// frame: scroll events come first in a frame, and one there starts the wait again. An inset changed inside a frame also
// lets the document editor lay its own reading place in that frame, before a later scroll event reads it.
export const SCROLL_SETTLE_MS = 150;

type Layout = { height: number; holdOnShrink: boolean; atOnce?: boolean; view: string };

/** Change the inset and offsets together, between gestures and never under a card the person is using. */
export function preserveNoticeScroll(shell: HTMLElement, wanted: Layout) {
	let applied = wanted.height;
	// A valued mark identifies content that can be replaced inside a surviving scroller.
	const marks = new Map<HTMLElement, { name: string; initialInset: number }>();
	const touched = new Set<EventTarget>();
	let lifts = new AbortController();
	let press: AbortController | undefined;
	let lastReader: HTMLElement | null = null;
	let stopWaiting: (() => void) | undefined;
	let card: AbortController | undefined;

	function apply(viewChanged = false) {
		if (!viewChanged && applied === wanted.height) return;
		const waits = !viewChanged && !wanted.atOnce;
		if (waits && (touched.size || press || stopWaiting)) return;
		if (waits && inCard()) return waitForCard();
		const scrollers = Array.from(shell.querySelectorAll<HTMLElement>(SCROLLERS)).filter(node => !node.closest(CLEAR));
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
		// On the shell the mark also stops Reduce Motion's near-zero transitions, which would keep the old heights until the
		// next frame and cut the new offsets short.
		for (const node of [shell, ...offsets.keys()]) node.setAttribute(SHIFTING, '');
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
		// The document editor corrects its own offset, so nothing above may have laid the page out under the mark yet.
		void shell.offsetHeight;
		shell.removeAttribute(SHIFTING);
	}

	function onScroll(event: Event) {
		const mark = event.target instanceof Element && event.target.closest<HTMLElement>(SCROLLERS);
		if (!mark || mark.closest(CLEAR)) return;
		lastReader = mark;
		waitForQuiet();
	}

	function waitForQuiet() {
		stopWaiting?.();
		const timer = setTimeout(() => {
			const frame = requestAnimationFrame(() => {
				stopWaiting = undefined;
				apply();
			});
			stopWaiting = () => cancelAnimationFrame(frame);
		}, SCROLL_SETTLE_MS);
		stopWaiting = () => clearTimeout(timer);
	}

	const inCard = () => !shell.querySelector(`${CLEAR}, ${CONTROLS}`) && !!document.activeElement?.closest(CARD);

	/** Try again once focus is out of the card. An element removed with the focus in it may send no focus event, so the page is watched too. */
	function waitForCard() {
		if (card) return;
		card = new AbortController();
		const { signal } = card;
		const check = () => {
			if (inCard()) return;
			card?.abort();
			card = undefined;
			waitForQuiet();
		};
		const removals = new MutationObserver(check);
		removals.observe(document.body, { childList: true, subtree: true });
		signal.addEventListener('abort', () => removals.disconnect());
		document.addEventListener('focusin', check, { signal });
		document.addEventListener('focusout', check, { signal });
	}

	function onTouchStart(event: TouchEvent) {
		const target = event.target;
		if (!(target instanceof Element)) return;
		touched.add(target);
		// Listen on the element itself: if it leaves the page under the finger, its touchend no longer reaches the shell.
		target.addEventListener('touchend', onTouchEnd, { passive: true, signal: lifts.signal });
		target.addEventListener('touchcancel', onTouchEnd, { passive: true, signal: lifts.signal });
	}

	function onTouchEnd(event: Event) {
		if ((event as TouchEvent).targetTouches.length || !event.currentTarget) return;
		touched.delete(event.currentTarget);
		if (touched.size) return;
		forgetTouches();
		waitForQuiet();
	}

	function forgetTouches() {
		lifts.abort();
		lifts = new AbortController();
		touched.clear();
	}

	// A held scrollbar thumb sends no scroll events while it rests, and moving the offset under it makes the text jump. Any
	// other press counts too: one that closes a card moves focus first, and its target must still be there on release.
	function onMouseDown() {
		press?.abort();
		press = new AbortController();
		const until = { capture: true, passive: true, signal: press.signal };
		window.addEventListener('mouseup', onMouseUp, until);
		// A release the page never saw shows up as movement with no button down.
		window.addEventListener('mousemove', onMouseUp, until);
	}

	function onMouseUp(event: MouseEvent) {
		if (event.buttons) return;
		press?.abort();
		press = undefined;
		waitForQuiet();
	}

	function resetMovement() {
		stopWaiting?.();
		stopWaiting = undefined;
		press?.abort();
		press = undefined;
		card?.abort();
		card = undefined;
		forgetTouches();
		lastReader = null;
	}

	apply(true);
	const listeners = new AbortController();
	const options = { capture: true, passive: true, signal: listeners.signal };
	shell.addEventListener('scroll', onScroll, options);
	shell.addEventListener('touchstart', onTouchStart, options);
	shell.addEventListener('mousedown', onMouseDown, options);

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
