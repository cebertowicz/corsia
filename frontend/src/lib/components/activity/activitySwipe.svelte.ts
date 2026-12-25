const SWIPE_DISMISS = 0.5;

/** A phone's swipe: a row follows the finger left, and a full swipe dismisses it at once. */
export function createSwipe(onDismiss: (key: string) => void) {
	let swipe = $state<{ key: string; startX: number; startY: number; dx: number; pointer: number } | null>(null);
	return {
		start(event: PointerEvent, key: string) {
			if (event.pointerType !== 'touch') return;
			swipe = { key, startX: event.clientX, startY: event.clientY, dx: 0, pointer: event.pointerId };
		},
		move(event: PointerEvent) {
			if (!swipe || event.pointerId !== swipe.pointer) return;
			const dx = Math.min(0, event.clientX - swipe.startX);
			// A mostly vertical move is the list scrolling, not a swipe.
			if (swipe.dx === 0 && Math.abs(event.clientY - swipe.startY) > Math.abs(dx)) { swipe = null; return; }
			swipe = { ...swipe, dx };
		},
		end(event: PointerEvent) {
			if (!swipe || event.pointerId !== swipe.pointer) return;
			const width = (event.currentTarget as HTMLElement).offsetWidth || 1;
			const { key, dx } = swipe;
			swipe = null;
			if (-dx / width >= SWIPE_DISMISS) onDismiss(key);
		},
		cancel() { swipe = null; },
		styleOf: (key: string) => (swipe?.key === key && swipe.dx < 0 ? `transform: translateX(${swipe.dx}px)` : undefined),
	};
}
