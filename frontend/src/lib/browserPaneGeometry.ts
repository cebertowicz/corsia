import { clampPoint } from './browserPane';

// Where the page sits in the canvas: drawing and input share it, so a click lands where it is drawn.
export function panePlacement(canvas: HTMLCanvasElement, width: number, height: number) {
	const bounds = canvas.getBoundingClientRect();
	const scale = Math.min(bounds.width / width, bounds.height / height);
	return { bounds, scale, left: (bounds.width - width * scale) / 2, top: (bounds.height - height * scale) / 2 };
}

export function paneCoordinates(event: PointerEvent | WheelEvent, canvas: HTMLCanvasElement, width: number, height: number, clamp = false) {
	const { bounds, scale, left, top } = panePlacement(canvas, width, height);
	const point = { x: (event.clientX - bounds.left - left) / scale, y: (event.clientY - bounds.top - top) / scale };
	return clamp ? clampPoint(point, width, height) : point.x >= 0 && point.y >= 0 && point.x <= width && point.y <= height ? point : null;
}

/** The size, pixel density and theme the pane asks the page to take, or null while the canvas has no size. */
export function paneAppearance(canvas: HTMLCanvasElement, scheme: string) {
	const bounds = canvas.getBoundingClientRect();
	if (bounds.width < 1 || bounds.height < 1) return null;
	const touch = window.matchMedia?.('(pointer: coarse)').matches === true;
	return { type: 'appearance', width: Math.round(bounds.width), height: Math.round(bounds.height), scale: devicePixelRatio, scheme, ...(touch ? { touch: true } : {}) };
}

const keyboardCovers = (viewport: VisualViewport | null | undefined): viewport is VisualViewport => !!viewport && window.innerHeight - viewport.height > 160;
// The room left between a raised field and the keyboard's top edge, in CSS pixels.
const FIELD_GAP = 8;

/**
 * How far the pane's page must rise so a field, at its unraised place, sits above an open on-screen keyboard: iOS draws
 * the keyboard over the window without resizing it, so nothing else moves the field. Never raises the field's top past
 * the visible top (the pane's own top edge or the visible area's, whichever is lower), nor so far that the canvas's bottom
 * edge (`canvasBottom`, unraised) rises above the keyboard's top and leaves an empty band; 0 while no keyboard is open.
 */
export function keyboardLift(field: { top: number; bottom: number }, paneTop: number, viewport = window.visualViewport, canvasBottom = Infinity) {
	if (!keyboardCovers(viewport)) return 0;
	const keyboardTop = viewport.offsetTop + viewport.height;
	const lift = Math.max(0, Math.min(field.bottom + FIELD_GAP - keyboardTop, field.top - Math.max(paneTop, viewport.offsetTop)));
	return canvasBottom > keyboardTop ? Math.min(lift, canvasBottom - keyboardTop) : lift;
}

/** Reports whether an on-screen keyboard covers the bottom of the window, now and on each viewport resize; returns the stop. */
export function watchKeyboard(onchange: (open: boolean) => void) {
	const viewport = window.visualViewport;
	const update = () => onchange(keyboardCovers(viewport));
	update();
	viewport?.addEventListener('resize', update);
	return () => viewport?.removeEventListener('resize', update);
}
