import { writable } from 'svelte/store';

/** The column the toast stack centres on, in viewport pixels. */
export interface ToastAnchor {
	x: number;
	width: number;
}

interface Surface {
	node: HTMLElement;
	anchor: ToastAnchor | null;
}

/** Narrower than this, a column cannot hold a toast: a drawer or pane has slid it almost off screen. */
const MIN_ANCHOR_WIDTH = 240;

function measureAnchor(node: HTMLElement, visibleWidth: number | null): ToastAnchor | null {
	const rect = node.getBoundingClientRect();
	const left = Math.max(0, rect.left);
	const right = Math.min(window.innerWidth, rect.right, rect.left + (visibleWidth ?? rect.width));
	if (right - left < MIN_ANCHOR_WIDTH) return null;
	return { x: (left + right) / 2, width: right - left };
}

/**
 * Surfaces register the column they own (the main area, and inside a thread the
 * chat column). The innermost one that is mounted and wide enough wins, in
 * whatever order they registered: on a first load the chat column registers
 * before the main area around it. So the chat column takes over from the main
 * area and hands back when it unmounts. Of columns that don't contain each
 * other, the latest wins. With none, the stack centres on the window.
 */
export function createToastAnchorStore() {
	const store = writable<ToastAnchor | null>(null);
	const surfaces: Surface[] = [];

	function publish(): void {
		let winner: Surface | null = null;
		for (const surface of surfaces) {
			if (surface.anchor && !(winner && surface.node.contains(winner.node))) winner = surface;
		}
		store.set(winner?.anchor ?? null);
	}

	/**
	 * `visibleWidth` is how much of the column shows from its left edge when a panel covers the rest; null when none can.
	 * It must be the settled width: the panel can start covering the column without the column's own size ever changing.
	 */
	function register(node: HTMLElement, visibleWidth: number | null = null) {
		const surface: Surface = { node, anchor: null };
		surfaces.push(surface);
		const measure = () => {
			surface.anchor = measureAnchor(node, visibleWidth);
			publish();
		};
		// An ancestor that slides or resizes the column (a drawer or pane) moves
		// it without resizing it, which the observer cannot see; re-measure as
		// each such transition settles.
		const onTransitionEnd = (event: Event) => {
			const target = event.target;
			if (target instanceof Node && (target === node || target.contains(node))) measure();
		};
		const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
		observer?.observe(node);
		window.addEventListener('resize', measure);
		document.addEventListener('transitionend', onTransitionEnd, true);
		document.addEventListener('transitioncancel', onTransitionEnd, true);
		measure();

		return {
			update(next: number | null) {
				visibleWidth = next;
				measure();
			},
			destroy() {
				observer?.disconnect();
				window.removeEventListener('resize', measure);
				document.removeEventListener('transitionend', onTransitionEnd, true);
				document.removeEventListener('transitioncancel', onTransitionEnd, true);
				surfaces.splice(surfaces.indexOf(surface), 1);
				publish();
			},
		};
	}

	return { subscribe: store.subscribe, register };
}

export const toastAnchor = createToastAnchorStore();

export function toastAnchorSurface(node: HTMLElement, visibleWidth: number | null = null) {
	return toastAnchor.register(node, visibleWidth);
}
